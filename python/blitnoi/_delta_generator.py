# Copyright (c) Streamlit Inc. (2018-2022) Snowflake Inc. (2022-2026)
# Copyright (c) 2026 meeDIA
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Parts adapted from Streamlit 1.66's `streamlit.delta_generator` for Blitnoï.
"""Where commands put their elements: Streamlit's DeltaGenerator.

As in Streamlit, each element goes to the place a cursor names: its delta
path is the root container (0 for the main area), the indices of the blocks
that hold it, then its own index. `st.foo` writes to the innermost container
entered with `with`, and `container.foo` to that container. Commands are
methods of DeltaGenerator; `blitnoi.foo` is `foo` bound to the main area.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING, Any, Literal, cast

from blitnoi import (
    _agent_spec,
    _blitnoi,
    _button_group,
    _caching,
    _chat,
    _commands,
    _container_end,
    _data,
    _data_editor,
    _deck_gl_charts,
    _display,
    _echarts_chart,
    _extra_elements,
    _extra_widgets,
    _files,
    _form,
    _form_rules,
    _graphviz_chart,
    _help,
    _layouts,
    _media,
    _media_inputs,
    _navigation,
    _plotly_chart,
    _skeleton_slot,
    _status,
    _time_widgets,
    _vega_charts,
    _widgets,
)
from blitnoi._state import (
    RunContext,
    current,
    current_fragment_id,
    refuse_in_background_task,
)
from blitnoi.errors import (
    StreamlitAPIException,
    StreamlitInvalidLayoutContextError,
    StreamlitValueError,
)

if TYPE_CHECKING:
    from blitnoi import _overloads

# The values Streamlit's `util.repr_` leaves out; 0 among them, as equal
# to False.
_REPR_DEFAULTS: list[Any] = [None, "", False, [], set(), {}]


class _Shown:
    """A value that `repr` shows as the text Streamlit's repr writes."""

    __slots__ = ("text",)

    def __init__(self, text: str) -> None:
        self.text = text

    def __repr__(self) -> str:
        return self.text


def _repr(name: str, fields: Iterable[tuple[str, Any]]) -> str:
    """Streamlit's `util.repr_`: the class, and the fields that are not
    defaults, in the order Streamlit sets them."""
    shown = ", ".join(
        f"{field}={value!r}" for field, value in fields if value not in _REPR_DEFAULTS
    )
    return f"{name}({shown})"


def _sparse_list(elements: dict[int, Any]) -> _Shown:
    """Streamlit's `SparseList` of transient elements. Streamlit shows each
    as its protobuf text, which Blitnoï, without protobuf, does not write."""
    items = ", ".join(f"{index}: {elements[index]}" for index in sorted(elements))
    return _Shown(f"SparseList({{{items}}})")


# Root containers, as in RootContainer.proto.
MAIN = 0
SIDEBAR = 1
EVENT = 2
BOTTOM = 3


class RunningCursor:
    """The next free place in a container, which moves as elements arrive."""

    __slots__ = (
        "index",
        "parent_path",
        "root_container",
        "transient_elements",
        "transient_index",
    )

    def __init__(self, root_container: int, parent_path: tuple[int, ...] = ()) -> None:
        self.root_container = root_container
        self.parent_path = parent_path
        self.index = 0
        # Transient elements, such as spinners, at the current place.
        self.transient_index: int | None = None
        self.transient_elements: dict[int, Any] = {}

    @property
    def delta_path(self) -> list[int]:
        return [self.root_container, *self.parent_path, self.index]

    def lock_element(self) -> LockedCursor:
        """Takes the current place for an element, and moves on."""
        locked = LockedCursor(self.root_container, self.parent_path, self.index)
        self.index += 1
        self.transient_index = None
        self.transient_elements = {}
        return locked

    def open_block(self) -> RunningCursor:
        """Takes the current place for a block, and moves on."""
        block = RunningCursor(self.root_container, (*self.parent_path, self.index))
        self.index += 1
        self.transient_index = None
        self.transient_elements = {}
        return block

    def reset(self) -> None:
        """Goes back to the start of the container."""
        self.index = 0
        self.transient_index = None
        self.transient_elements = {}

    def copy(self) -> RunningCursor:
        cloned = RunningCursor(self.root_container, self.parent_path)
        cloned.index = self.index
        cloned.transient_index = self.transient_index
        if self.transient_elements:
            cloned.transient_elements = dict(self.transient_elements)
        return cloned

    def __repr__(self) -> str:
        return _repr(
            "RunningCursor",
            [
                ("_transient_index", self.transient_index),
                ("_transient_elements", _sparse_list(self.transient_elements)),
                ("_root_container", self.root_container),
                ("_parent_path", self.parent_path),
                ("_index", self.index),
            ],
        )


class LockedCursor:
    """The place of one element: what is sent there replaces it."""

    __slots__ = (
        "index",
        "parent_path",
        "root_container",
        "transient_elements",
        "transient_index",
    )

    def __init__(
        self, root_container: int, parent_path: tuple[int, ...], index: int
    ) -> None:
        self.root_container = root_container
        self.parent_path = parent_path
        self.index = index
        self.transient_index: int | None = None
        self.transient_elements: dict[int, Any] = {}

    @property
    def delta_path(self) -> list[int]:
        return [self.root_container, *self.parent_path, self.index]

    def lock_element(self) -> LockedCursor:
        return self

    def copy(self) -> LockedCursor:
        cloned = LockedCursor(self.root_container, self.parent_path, self.index)
        cloned.transient_index = self.transient_index
        if self.transient_elements:
            cloned.transient_elements = dict(self.transient_elements)
        return cloned

    def __repr__(self) -> str:
        return _repr(
            "LockedCursor",
            [
                ("_transient_index", self.transient_index),
                ("_transient_elements", _sparse_list(self.transient_elements)),
                ("_root_container", self.root_container),
                ("_index", self.index),
                ("_parent_path", self.parent_path),
            ],
        )

    def open_block(self) -> RunningCursor:
        return RunningCursor(self.root_container, (*self.parent_path, self.index))


class DeltaGenerator:
    """Inserts elements in the app: in the main area, or in a container."""

    def __init__(
        self,
        root_container: int = MAIN,
        cursor: RunningCursor | LockedCursor | None = None,
        parent: DeltaGenerator | None = None,
        block_type: str | None = None,
    ) -> None:
        self._root_container = root_container
        # None for a root container, whose cursor belongs to the run.
        self._provided_cursor = cursor
        self._parent = parent
        self._block_type = block_type
        # The form of the elements this DeltaGenerator inserts; None to ask
        # the containers it is in.
        self._form_id: str | None = None
        # The fragment whose run made this container, None for the script.
        self._creating_fragment_id: str | None = None

    def __repr__(self) -> str:
        """As Streamlit's: what the container is, where it writes, in which
        container and form, with its class's own fields."""
        return _repr(type(self).__name__, self._repr_fields())

    def _repr_fields(self) -> list[tuple[str, Any]]:
        form = self._form_id
        return [
            ("_root_container", self._root_container),
            ("_provided_cursor", self._provided_cursor),
            ("_parent", self._parent),
            ("_block_type", self._block_type),
            ("_creating_fragment_id", self._creating_fragment_id),
            (
                "_form_data",
                None if form is None else _Shown(f"FormData(form_id={form!r})"),
            ),
        ]

    def __enter__(self) -> None:
        context = current()
        if context is not None:
            context.dg_stack.append(self)

    def __exit__(self, typ: object, exc: object, tb: object) -> Literal[False]:
        context = current()
        if context is not None and context.dg_stack:
            context.dg_stack.pop()
        return False

    @property
    def _id(self) -> str:
        return str(id(self))

    def _get_delta_path_str(self) -> str:
        """Where the next element goes, as Streamlit writes it ("[0, 2]"),
        which identifies the element's media files."""
        dg = self._active_dg
        return str(dg._cursor.delta_path) if dg._cursor is not None else "[]"

    @property
    def dg(self) -> DeltaGenerator:
        """The associated DeltaGenerator."""
        return self

    @property
    def _main_dg(self) -> DeltaGenerator:
        return self._parent._main_dg if self._parent is not None else self

    @property
    def _is_top_level(self) -> bool:
        return self._provided_cursor is None

    @property
    def _block_delta_path(self) -> list[int]:
        """Where `_block()` put the block this DeltaGenerator writes into,
        which is deeper than its parent's cursor when a fragment's wrapper
        holds it; empty outside a run."""
        cursor = self._cursor
        if cursor is None:
            return []
        return [self._root_container, *cursor.parent_path]

    @property
    def _ancestors(self) -> Iterator[DeltaGenerator]:
        dg: DeltaGenerator | None = self
        while dg is not None:
            yield dg
            dg = dg._parent

    @property
    def _active_dg(self) -> DeltaGenerator:
        """Where `self.foo` writes: for the main area, the innermost `with` container."""
        if self is self._main_dg:
            context = current()
            if context is not None and context.dg_stack:
                return cast("DeltaGenerator", context.dg_stack[-1])
        return self

    @property
    def _cursor(self) -> RunningCursor | LockedCursor | None:
        """None outside a script run, where commands show nothing."""
        if self._provided_cursor is not None:
            return self._provided_cursor
        context = current()
        if context is None:
            return None
        cursor = context.cursors.get(self._root_container)
        if cursor is None:
            cursor = context.cursors[self._root_container] = RunningCursor(
                self._root_container
            )
        return cursor

    def _current_form_id(self) -> str:
        """The ID of the form this DeltaGenerator writes to, or "" outside forms."""
        return self._form_id_in(current())

    def _form_id_in(self, context: RunContext | None) -> str:
        if context is None:
            return ""
        if self._form_id is not None:
            return self._form_id
        if self._parent is None:
            for dg in reversed(context.dg_stack):
                if dg._form_id is not None:
                    return cast("str", dg._form_id)
        elif self._parent._form_id is not None:
            return self._parent._form_id
        return ""

    def _place(
        self, context: RunContext | None, *, is_element: bool
    ) -> tuple[DeltaGenerator, RunningCursor | LockedCursor] | None:
        """Where `self.foo` writes: the DeltaGenerator and its cursor; None
        outside a script run, where commands show nothing.

        The same as `_outside_wrapper(self._active_dg)` and its `_cursor`,
        reading the run's context once: every element comes through here,
        which is where a background task is turned away (6687 FR-9).
        """
        refuse_in_background_task()
        # A parallel fragment stops at its next element once another one
        # ended the run with `st.stop()` or `st.rerun()`, as in Streamlit.
        if (
            context is not None
            and context.is_parallel_worker
            and context.parallel is not None
            and context.parallel.should_stop()
        ):
            raise _blitnoi.StopScript("another parallel fragment ended the run")
        # In an on_end function, the session has no page to write to
        # (docs/specs/speci_issue_7688.md, FR-3).
        if context is not None and context.session_ending is not None:
            return None
        dg = self
        # For the main area, the innermost `with` container.
        if self._parent is None and context is not None and context.dg_stack:
            dg = context.dg_stack[-1]
        cursor = dg._provided_cursor
        if cursor is None:
            if context is None:
                return None
            root_container = dg._root_container
            cursor = context.cursors.get(root_container)
            if cursor is None:
                cursor = context.cursors[root_container] = RunningCursor(root_container)
        if context is not None and (context.fragment_id or context.is_parallel_worker):
            dg = _outside_wrapper(dg, is_element=is_element)
            cursor = dg._cursor
            if cursor is None:
                return None
        return dg, cursor

    def _enqueue(
        self,
        delta: _blitnoi.Delta,
        *,
        agent_props: str | None = None,
        hold: bool = False,
    ) -> DeltaGenerator:
        """Sends an element; returns the DeltaGenerator that replaces it.

        `agent_props` is the command's description for the agent API, from
        `_agent_spec.element`: None for every session the agent API did not
        create, which is the normal case (Streamlit 1.67). With `hold`, the
        element takes its place in a run but waits to be sent, last in the
        run's `held_skeletons` (see _skeleton_slot)."""
        context = current()
        place = self._place(context, is_element=True)
        if place is None:
            return self._active_dg
        dg, cursor = place
        if context is not None and context.held_skeletons:
            _skeleton_slot.flush(context, cursor.delta_path)
        # A cached function's elements are kept, to show them again on hits.
        recorded = delta.copy() if _caching.recording() else None
        fragment_id = (context.fragment_id or "") if context is not None else ""
        script_hash = context.script_hash if context is not None else None
        if hold and context is not None:
            _skeleton_slot.hold(
                context, delta, cursor.delta_path, fragment_id, script_hash, agent_props
            )
        elif agent_props is None:
            _blitnoi.enqueue(delta, cursor.delta_path, fragment_id, script_hash)
        else:
            _blitnoi.enqueue(
                delta, cursor.delta_path, fragment_id, script_hash, agent_props
            )
        if context is not None:
            _container_end.note(
                context, cursor.root_container, cursor.parent_path, cursor.index
            )
        output = DeltaGenerator(dg._root_container, cursor.lock_element(), dg)
        output._form_id = dg._form_id_in(context)
        if recorded is not None:
            _caching.save_element(
                recorded, self._id, dg._id, output._id, agent_props=agent_props
            )
        return output

    def _block(
        self,
        delta: _blitnoi.Delta,
        block_type: str,
        container_class: type[DeltaGenerator] | None = None,
        *,
        agent_props: str | None = None,
    ) -> DeltaGenerator:
        """Sends a block; returns the DeltaGenerator that writes into it.

        `agent_props` is the container command's description for the agent
        API, as for `_enqueue`."""
        context = current()
        place = self._place(context, is_element=False)
        if place is None:
            return self._active_dg
        dg, cursor = place
        if context is not None and context.held_skeletons:
            _skeleton_slot.flush(context, cursor.delta_path)
        # Columns or a container right in a form that shows the summary of a
        # refused submission: a place for it, should the submit button be in
        # the block (docs/specs/speci_issue_7165.md, FR-14).
        slot = (
            None if context is None else _form_rules.summary_slot(dg, cursor, context)
        )
        delta_path = cursor.delta_path
        if slot is not None and context is not None:
            context.form_summary_slots[tuple(delta_path)] = slot
        if context is not None:
            _container_end.note(
                context, cursor.root_container, cursor.parent_path, cursor.index
            )
        # Expanders, tabs and popovers get a class that tells whether they are open.
        container = container_class or _CONTAINER_CLASSES.get(
            block_type, DeltaGenerator
        )
        block = container(dg._root_container, cursor.open_block(), dg, block_type)
        block._form_id = dg._form_id_in(context)
        fragment_id = (context.fragment_id or "") if context is not None else ""
        block._creating_fragment_id = fragment_id or None
        recorded = delta.copy() if _caching.recording() else None
        script_hash = context.script_hash if context is not None else None
        if agent_props is None:
            _blitnoi.enqueue(delta, delta_path, fragment_id, script_hash)
        else:
            _blitnoi.enqueue(delta, delta_path, fragment_id, script_hash, agent_props)
        if recorded is not None:
            _caching.save_block(
                recorded,
                block_type,
                self._id,
                dg._id,
                block._id,
                agent_props=agent_props,
            )
        return block

    def _transient(self, element: _blitnoi.Delta) -> Any:
        """Functions that show `element` as a transient where the next element
        goes, and that clear it, with the place they send to; None outside a
        run."""
        cursor = self._active_dg._cursor
        if cursor is None:
            return None
        index = 0 if cursor.transient_index is None else cursor.transient_index + 1
        cursor.transient_index = index
        # The transients at this place, which each message sends together.
        elements = cursor.transient_elements
        lock = threading.Lock()

        def create() -> _blitnoi.Delta:
            with lock:
                elements[index] = element
                return _blitnoi.transient([elements[i] for i in sorted(elements)])

        def clear() -> _blitnoi.Delta:
            with lock:
                elements.pop(index, None)
                return _blitnoi.transient([elements[i] for i in sorted(elements)])

        return create, clear, cursor.delta_path

    # Commands, as in Streamlit's DeltaGenerator mixins.
    title = _commands.title
    header = _commands.header
    subheader = _commands.subheader
    markdown = _commands.markdown
    caption = _commands.caption
    text = _commands.text
    code = _commands.code
    exception = _commands.exception
    write = _commands.write
    button = _widgets.button
    checkbox = _widgets.checkbox
    toggle = _widgets.toggle
    color_picker = _widgets.color_picker
    form = _form.form
    form_submit_button = _form.form_submit_button
    container = _layouts.container
    grid = _layouts.grid
    card = _layouts.card
    expander = _layouts.expander
    tabs = _layouts.tabs
    popover = _layouts.popover
    error = _display.error
    warning = _display.warning
    info = _display.info
    success = _display.success
    metric = _display.metric
    json = _display.json
    progress = _status.progress
    toast = _status.toast
    status = _status.status
    empty = _status.empty
    latex = _commands.latex
    divider = _commands.divider
    badge = _commands.badge
    chat_message = _chat.chat_message
    graphviz_chart = _graphviz_chart.graphviz_chart
    map = _deck_gl_charts.map
    page_link = _navigation.page_link
    menu_button = _extra_widgets.menu_button
    pagination = _extra_widgets.pagination
    audio_input = _media_inputs.audio_input
    camera_input = _media_inputs.camera_input
    spinner = _display.spinner
    line_chart = _vega_charts.line_chart
    area_chart = _vega_charts.area_chart
    bar_chart = _vega_charts.bar_chart
    scatter_chart = _vega_charts.scatter_chart
    image = _media.image
    pyplot = _media.pyplot
    audio = _media.audio
    video = _media.video
    download_button = _files.download_button
    table = _data.table
    write_stream = _commands.write_stream
    _markdown = _commands._markdown
    help = _help.help
    balloons = _extra_elements.balloons
    snow = _extra_elements.snow
    html = _extra_elements.html
    iframe = _extra_elements.iframe
    pdf = _extra_elements.pdf
    space = _extra_elements.space
    skeleton = _extra_elements.skeleton
    mermaid_chart = _extra_elements.mermaid_chart

    # Those whose arguments tell what they return: for the type checkers, with
    # an overload for each case (scripts/generate-overloads.py).
    if TYPE_CHECKING:
        slider = _overloads.slider
        text_input = _overloads.text_input
        text_area = _overloads.text_area
        number_input = _overloads.number_input
        selectbox = _overloads.selectbox
        radio = _overloads.radio
        multiselect = _overloads.multiselect
        select_slider = _overloads.select_slider
        time_input = _overloads.time_input
        date_input = _overloads.date_input
        datetime_input = _overloads.datetime_input
        pills = _overloads.pills
        segmented_control = _overloads.segmented_control
        feedback = _overloads.feedback
        link_button = _overloads.link_button
        chat_input = _overloads.chat_input
        file_uploader = _overloads.file_uploader
        data_editor = _overloads.data_editor
        dataframe = _overloads.dataframe
        altair_chart = _overloads.altair_chart
        vega_lite_chart = _overloads.vega_lite_chart
        plotly_chart = _overloads.plotly_chart
        echarts_chart = _overloads.echarts_chart
        pydeck_chart = _overloads.pydeck_chart
        columns = _overloads.columns
    else:
        slider = _widgets.slider
        text_input = _widgets.text_input
        text_area = _widgets.text_area
        number_input = _widgets.number_input
        selectbox = _widgets.selectbox
        radio = _widgets.radio
        multiselect = _widgets.multiselect
        select_slider = _widgets.select_slider
        time_input = _time_widgets.time_input
        date_input = _time_widgets.date_input
        datetime_input = _time_widgets.datetime_input
        pills = _button_group.pills
        segmented_control = _button_group.segmented_control
        feedback = _extra_widgets.feedback
        link_button = _extra_widgets.link_button
        chat_input = _chat.chat_input
        file_uploader = _files.file_uploader
        data_editor = _data_editor.data_editor
        dataframe = _data.dataframe
        altair_chart = _vega_charts.altair_chart
        vega_lite_chart = _vega_charts.vega_lite_chart
        plotly_chart = _plotly_chart.plotly_chart
        echarts_chart = _echarts_chart.echarts_chart
        pydeck_chart = _deck_gl_charts.pydeck_chart
        columns = _layouts.columns

    def _bidi_component(self, *args: Any, **kwargs: Any) -> Any:
        """Mounts a component of `components.v2`."""
        from blitnoi.components.v2.bidi_component.main import (  # noqa: PLC0415
            bidi_component,
        )

        return bidi_component(self, *args, **kwargs)


# Streamlit's commands are methods of its mixins, which Python's errors name,
# as in "ImageMixin.image() got an unexpected keyword argument"; Blitnoï's
# commands are named alike, with the functions their decorators wrap, which
# raise those errors.
_MIXINS = {
    "AlertMixin": ("error", "info", "success", "warning"),
    "ArrowMixin": ("dataframe",),
    "AudioInputMixin": ("audio_input",),
    "BalloonsMixin": ("balloons",),
    "ButtonGroupMixin": ("pills", "segmented_control"),
    "ButtonMixin": ("button", "download_button", "link_button", "page_link"),
    "CardMixin": ("card",),
    "CameraInputMixin": ("camera_input",),
    "ChatMixin": ("chat_input", "chat_message"),
    "CheckboxMixin": ("checkbox", "toggle"),
    "CodeMixin": ("code",),
    "ColorPickerMixin": ("color_picker",),
    "DataEditorMixin": ("data_editor",),
    "EmptyMixin": ("empty",),
    "ExceptionMixin": ("exception",),
    "FeedbackMixin": ("feedback",),
    "FileUploaderMixin": ("file_uploader",),
    "FormMixin": ("form", "form_submit_button"),
    "EChartsMixin": ("echarts_chart",),
    "GraphvizMixin": ("graphviz_chart",),
    "HeadingMixin": ("header", "subheader", "title"),
    "HelpMixin": ("help",),
    "HtmlMixin": ("html",),
    "IframeMixin": ("iframe",),
    "ImageMixin": ("image",),
    "JsonMixin": ("json",),
    "LayoutsMixin": (
        "columns",
        "container",
        "expander",
        "grid",
        "popover",
        "status",
        "tabs",
    ),
    "MapMixin": ("map",),
    "MarkdownMixin": ("badge", "caption", "divider", "latex", "markdown"),
    "MediaMixin": ("audio", "video"),
    "MenuButtonMixin": ("menu_button",),
    "MermaidChartMixin": ("mermaid_chart",),
    "MetricMixin": ("metric",),
    "MultiSelectMixin": ("multiselect",),
    "NumberInputMixin": ("number_input",),
    "PaginationMixin": ("pagination",),
    "PdfMixin": ("pdf",),
    "PlotlyMixin": ("plotly_chart",),
    "ProgressMixin": ("progress",),
    "PydeckMixin": ("pydeck_chart",),
    "PyplotMixin": ("pyplot",),
    "RadioMixin": ("radio",),
    "SelectSliderMixin": ("select_slider",),
    "SelectboxMixin": ("selectbox",),
    "SkeletonMixin": ("skeleton",),
    "SliderMixin": ("slider",),
    "SnowMixin": ("snow",),
    "SpaceMixin": ("space",),
    "SpinnerMixin": ("spinner",),
    "TableMixin": ("table",),
    "TextMixin": ("text",),
    "TextWidgetsMixin": ("text_area", "text_input"),
    "TimeWidgetsMixin": ("date_input", "datetime_input", "time_input"),
    "ToastMixin": ("toast",),
    "VegaChartsMixin": (
        "altair_chart",
        "area_chart",
        "bar_chart",
        "line_chart",
        "scatter_chart",
        "vega_lite_chart",
    ),
    "WriteMixin": ("write", "write_stream"),
}


def _name_after_mixins() -> None:
    for mixin, names in _MIXINS.items():
        for name in names:
            function = getattr(DeltaGenerator, name)
            while function is not None:
                function.__qualname__ = f"{mixin}.{name}"
                function = getattr(function, "__wrapped__", None)


_name_after_mixins()
del _name_after_mixins


class OutsideContainerWrapper:
    """Streamlit's wrapper between a container made outside a fragment and
    the fragment's writes into it: a transparent block of the container,
    which the fragment's runs send again and fill from its start."""

    __slots__ = (
        "agent_props",
        "block",
        "creating_fragment_id",
        "creation_delta_path",
        "delta_generator",
    )

    def __init__(
        self,
        delta_generator: DeltaGenerator,
        creation_delta_path: list[int],
        block: _blitnoi.Delta,
        creating_fragment_id: str | None,
        *,
        agent_props: str | None = None,
    ) -> None:
        self.delta_generator = delta_generator
        self.creation_delta_path = creation_delta_path
        self.block = block
        # The fragment whose run made the container, None for the script.
        self.creating_fragment_id = creating_fragment_id
        # Its description for the agent API, which its runs send again.
        self.agent_props = agent_props


def _is_inside_fragment_path(
    cursor_path: tuple[int, ...], fragment_path: tuple[int, ...]
) -> bool:
    return (
        len(cursor_path) >= len(fragment_path)
        and cursor_path[: len(fragment_path)] == fragment_path
    )


def _outside_wrapper(dg: DeltaGenerator, *, is_element: bool) -> DeltaGenerator:
    """Where a write of the running fragment into `dg` goes: as in Streamlit,
    into a wrapper of its own when `dg` is a container made outside it."""
    context = current()
    if context is None:
        return dg
    if is_element and context.is_parallel_worker:
        fragment_path = context.fragment_delta_path
        cursor_path = tuple(dg._cursor.delta_path) if dg._cursor is not None else ()
        if fragment_path and not _is_inside_fragment_path(cursor_path, fragment_path):
            raise StreamlitInvalidLayoutContextError(
                "Writing to a container created outside a parallel "
                "fragment, including `st.sidebar` and `st.bottom`, is "
                "not supported on a full app run or a later fragment "
                "rerun.\n\n"
                "To fix this, move the element inside the fragment body."
            )
    if context.fragment_id and _needs_outside_wrapper(dg, context):
        return _get_or_create_outside_wrapper(dg, context)
    return dg


def _needs_outside_wrapper(dg: DeltaGenerator, context: RunContext) -> bool:
    """Whether the running fragment writes into a container made outside it,
    and not already into one of its wrappers."""
    fragment_path = context.fragment_delta_path
    if context.is_parallel_worker or not context.fragment_id or not fragment_path:
        return False
    # The script and fragments all write to the sidebar and the bottom.
    if dg._is_top_level:
        return dg._root_container in {SIDEBAR, BOTTOM}
    cursor_path = tuple(dg._cursor.delta_path) if dg._cursor is not None else ()
    if _is_inside_fragment_path(cursor_path, fragment_path):
        return False
    wrapper_ids = {
        wrapper.delta_generator._id
        for wrapper in context.fragment_storage.outside_wrappers_for(
            context.fragment_id
        )
    }
    return all(ancestor._id not in wrapper_ids for ancestor in dg._ancestors)


def _get_or_create_outside_wrapper(
    dg: DeltaGenerator, context: RunContext
) -> DeltaGenerator:
    """The fragment's wrapper in `dg`, made on its first write there; a
    fragment running alone cannot make one in a container the script made."""
    storage = context.fragment_storage
    fragment_id = context.fragment_id
    cached = storage.get_outside_wrapper(fragment_id, dg._id)
    if cached is not None:
        return cast("DeltaGenerator", cached.delta_generator)
    if (
        context.fragment_ids_this_run
        and dg._creating_fragment_id not in context.fragment_ids_this_run
    ):
        raise StreamlitInvalidLayoutContextError(
            "A fragment tried to write to a container created outside it, but "
            "the fragment did not write to that container during the last full "
            "app run, so Streamlit could not reserve a stable position for it.\n\n"
            "If this fragment uses `parallel=True`, writing to containers "
            "created outside it is not supported, including `st.sidebar` and "
            "`st.bottom`. Move the element inside the fragment body.\n\n"
            "Otherwise, inside the fragment function, write to the container "
            "on every full app run (e.g. `outside_container.empty()` or "
            "`with outside_container: st.empty()`), then fill it during "
            "fragment reruns."
        )
    parent_cursor = dg._cursor
    if parent_cursor is None:
        raise RuntimeError(
            "A container written to from a fragment has no cursor. This should "
            "never happen."
        )
    creation_delta_path = parent_cursor.delta_path
    parent_path = (*parent_cursor.parent_path, parent_cursor.index)
    # Like the container's cursor: st.empty() holds one element.
    cursor: RunningCursor | LockedCursor = (
        LockedCursor(dg._root_container, parent_path, 0)
        if isinstance(parent_cursor, LockedCursor)
        else RunningCursor(dg._root_container, parent_path)
    )
    wrapper = DeltaGenerator(dg._root_container, cursor, dg, "transparent")
    block = _blitnoi.transparent_block()
    # An internal wrapper with no public counterpart: its children belong to
    # the container the author actually wrote to (Streamlit 1.67).
    agent_props = (
        _agent_spec.block("container", transparent=True) if _agent_spec.ACTIVE else None
    )
    _blitnoi.enqueue(
        block.copy(),
        creation_delta_path,
        fragment_id or "",
        context.script_hash,
        agent_props,
    )
    # The container's cursor moves once, when the wrapper is made.
    _container_end.note(
        context, parent_cursor.root_container, parent_cursor.parent_path,
        parent_cursor.index,
    )  # fmt: skip
    parent_cursor.lock_element()
    storage.register_outside_wrapper(
        fragment_id,
        dg._id,
        OutsideContainerWrapper(
            wrapper,
            creation_delta_path,
            block,
            dg._creating_fragment_id,
            agent_props=agent_props,
        ),
    )
    return wrapper


class _OpenableContainer(DeltaGenerator):
    """A container the user opens and closes: an expander, a tab or a popover."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._open: bool | None = None

    @property
    def open(self) -> bool | None:
        """Whether it is open, for a container created with `on_change`, which
        reports its state like a widget; None otherwise."""
        return self._open

    @open.setter  # noqa: A003 (Streamlit's name)
    def open(self, value: bool | None) -> None:
        self._open = value

    def _repr_fields(self) -> list[tuple[str, Any]]:
        return [*super()._repr_fields(), ("_open", self._open)]

    def __enter__(self) -> Any:
        # Unlike other containers, `with ... as` gives the container itself.
        super().__enter__()
        return self


class ExpanderContainer(_OpenableContainer):
    """What `st.expander` returns."""


class TabContainer(_OpenableContainer):
    """What `st.tabs` returns, for each tab."""


class PopoverContainer(_OpenableContainer):
    """What `st.popover` returns."""


class DialogContainer(DeltaGenerator):
    """What `st.dialog` writes into: a block it opens by sending it again."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        # Set once the block is sent: where it is, and how to send it again.
        self._delta_path: list[int] | None = None
        self._make_block: Any = None
        # Its description for the agent API, by whether it is open.
        self._describe: Any = None

    def _update(self, should_open: bool) -> None:
        if self._delta_path is None or self._make_block is None:  # pragma: no cover
            raise RuntimeError(
                "Dialog not correctly initialized. This should never happen."
            )
        context = current()
        if should_open and context is not None:
            if context.has_dialog_opened:
                raise StreamlitInvalidLayoutContextError(
                    "Only one dialog is allowed to be opened at the same time. "
                    "Please make sure to not call a dialog-decorated function more "
                    "than once in a script run."
                )
            context.has_dialog_opened = True
        _blitnoi.enqueue(
            # pylint: disable-next=not-callable
            self._make_block(should_open),
            self._delta_path,
            current_fragment_id(),
            context.script_hash if context else None,
            # pylint: disable-next=not-callable
            None if self._describe is None else self._describe(should_open),
        )

    def open(self) -> None:
        self._update(True)

    def close(self) -> None:
        self._update(False)

    def __enter__(self) -> Any:
        super().__enter__()
        return self


class StatusContainer(DeltaGenerator):
    """What `st.status` returns: an expander with a state, which `update`
    sends again at its place."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        # Set once the block is sent: where it is, and what it shows.
        self._delta_path: list[int] | None = None
        self._fields: dict[str, Any] | None = None
        self._current_state: str | None = None
        # Whether it was last sent expanded, which its description states.
        self._current_expanded: bool | None = None
        # The expandable type it was made with, as Streamlit 1.67 keeps it.
        self._type: str | None = None

    def update(
        self,
        *,
        label: str | None = None,
        expanded: bool | None = None,
        state: str | None = None,
    ) -> None:
        if self._fields is None or self._delta_path is None:  # pragma: no cover
            raise RuntimeError(
                "StatusContainer is not correctly initialized. This should never happen."
            )
        # Unless given, `expanded` goes: the browser keeps what the user chose.
        fields = {**self._fields, "expanded": expanded}
        if label is not None:
            fields["label"] = label
        if state is not None:
            if state not in _status.STATE_ICONS:
                raise StreamlitValueError(
                    "state", [repr(name) for name in _status.STATE_ICONS]
                )
            fields["state"] = state
            self._current_state = state
        if expanded is not None:
            self._current_expanded = expanded
        self._fields = fields
        context = current()
        # The message replaces the one sent at its place, so it carries a
        # description too, as in Streamlit 1.67.
        agent_props = (
            _agent_spec.block(
                "status",
                label=fields["label"],
                expanded=self._current_expanded,
                state=self._current_state,
                type=self._type,
            )
            if _agent_spec.ACTIVE
            else None
        )
        _blitnoi.enqueue(
            _status.status_block(fields),
            self._delta_path,
            current_fragment_id(),
            context.script_hash if context is not None else None,
            agent_props,
        )

    def _repr_fields(self) -> list[tuple[str, Any]]:
        block = (
            None if self._fields is None else _Shown(_status.block_text(self._fields))
        )
        return [
            *super()._repr_fields(),
            ("_current_proto", block),
            ("_current_state", self._current_state),
            ("_type", self._type),
            ("_delta_path", self._delta_path),
        ]

    def __enter__(self) -> Any:
        super().__enter__()
        return self

    def __exit__(self, typ: object, exc: object, tb: object) -> Literal[False]:
        if self._current_state == "running":
            _status.pause()
            self.update(state="error" if typ is not None else "complete")
        return super().__exit__(typ, exc, tb)


class GridContainer(DeltaGenerator):
    """What `st.grid` returns: `cell()` gives its next cell."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # The column count `st.grid` declared, which bounds `cell`'s span.
        self._declared_columns: int | str = "auto"

    cell = _layouts.grid_cell

    def _repr_fields(self) -> list[tuple[str, Any]]:
        return [*super()._repr_fields(), ("_declared_columns", self._declared_columns)]

    def __enter__(self) -> Any:
        super().__enter__()
        return self


class CardContainer(DeltaGenerator):
    """What `st.card` returns: the card's body, with the slot of its header."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._header_extras: DeltaGenerator | None = None

    @property
    def header_extras(self) -> DeltaGenerator:
        """The right-aligned header slot for compact controls and other extras.

        Returns the same container every time. An empty slot takes no space.
        Button-like widgets written here default to ``size="small"`` when
        ``size`` is left unset.
        """
        if self._header_extras is None:
            raise StreamlitAPIException(
                "This card's header_extras slot is not available.",
                error_id="card-header-extras-unavailable",
            )
        return self._header_extras

    def _repr_fields(self) -> list[tuple[str, Any]]:
        return [*super()._repr_fields(), ("_header_extras", self._header_extras)]

    def __enter__(self) -> Any:
        super().__enter__()
        return self


_CONTAINER_CLASSES: dict[str, type[DeltaGenerator]] = {
    "grid_container": GridContainer,
    "expandable": ExpanderContainer,
    "tab": TabContainer,
    "popover": PopoverContainer,
    "dialog": DialogContainer,
}

main_dg = DeltaGenerator()
# The sidebar is a root container of its own; `with st.sidebar` makes it the
# main area's active container.
sidebar_dg = DeltaGenerator(SIDEBAR, parent=main_dg)
# Where dialogs go.
event_dg = DeltaGenerator(EVENT, parent=main_dg)
# Where a chat input of the main area goes.
bottom_dg = DeltaGenerator(BOTTOM, parent=main_dg)
