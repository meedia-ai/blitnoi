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
# Parts adapted from Streamlit 1.66's `streamlit.elements.layouts` for Blitnoï.
"""Layout containers, with the signatures and rules of Streamlit 1.66:
`st.container`, `st.columns`, `st.expander`, `st.tabs` and `st.popover`.

Each returns the DeltaGenerator of its block, or blocks, which commands then
write into, directly or within `with`. With `on_change`, an expander, tabs or
a popover is also a widget: the browser reports which is open, and callbacks
run when that changes.
"""

from __future__ import annotations

import logging
import numbers
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from blitnoi import _agent_spec, _blitnoi, _docs
from blitnoi._caching import check_cache_replay_rules
from blitnoi._commands import (
    _GAP_SIZES,
    _button_size,
    _check_height,
    _check_width,
    _check_wrap,
    _gap,
    _help_text,
    _icon,
    _validate_uint32_max,
)
from blitnoi._state import element_id, session_state, user_key
from blitnoi._widgets import _register
from blitnoi.errors import (
    StreamlitAPIException,
    StreamlitIncompatibleParametersError,
    StreamlitInvalidColumnSpecError,
    StreamlitInvalidFormCallbackError,
    StreamlitInvalidParameterTypeError,
    StreamlitMissingRequiredParameterError,
    StreamlitValueError,
    StreamlitValueOutOfRangeError,
)

if TYPE_CHECKING:
    from blitnoi._delta_generator import CardContainer, DeltaGenerator, GridContainer

# Block.FlexContainer numbers.
_VERTICAL, _HORIZONTAL = 1, 2
_JUSTIFY = {"start": 1, "end": 2, "center": 3, "space_between": 4}
_ALIGN = {"start": 1, "end": 2, "center": 3}
_STRETCH = 4
_FLEX_TERMS = {
    "left": "start",
    "center": "center",
    "right": "end",
    "top": "start",
    "bottom": "end",
    "distribute": "space_between",
}
_HORIZONTAL_ALIGNMENTS = ("left", "center", "right", "distribute")
_VERTICAL_ALIGNMENTS = ("top", "center", "bottom", "distribute")
# Block.Column.VerticalAlignment numbers.
_COLUMN_ALIGNMENTS = {"top": 0, "center": 1, "bottom": 2}
_LOGGER = logging.getLogger(__name__)
# Block.Expandable.Type numbers.
_EXPANDABLE_TYPES = {"default": 0, "compact": 1, "step": 2}
_BUTTON_TYPES = ("primary", "secondary", "tertiary")


def container(
    self: DeltaGenerator,
    *,
    border: bool | None = None,
    key: str | int | None = None,
    width: int | str = "stretch",
    height: int | str = "content",
    horizontal: bool = False,
    wrap: bool = True,
    horizontal_alignment: str = "left",
    vertical_alignment: str = "top",
    gap: str | int | None = "small",
    autoscroll: bool | None = None,
) -> DeltaGenerator:
    key = None if key is None else str(key)
    gap_size, pixel_gap = _gap(gap)
    if horizontal_alignment not in _HORIZONTAL_ALIGNMENTS:
        raise StreamlitValueError(
            "horizontal_alignment",
            [f"'{alignment}'" for alignment in _HORIZONTAL_ALIGNMENTS],
            detail=f"Got {horizontal_alignment!r}.",
        )
    if vertical_alignment not in _VERTICAL_ALIGNMENTS:
        raise StreamlitValueError(
            "vertical_alignment",
            [f"'{alignment}'" for alignment in _VERTICAL_ALIGNMENTS],
            detail=f"Got {vertical_alignment!r}.",
        )
    if wrap is False and not horizontal:
        raise StreamlitIncompatibleParametersError(
            "wrap=False",
            "horizontal=False",
            explanation=(
                "A vertical container has no horizontal row of elements to "
                "keep in a single, scrolling row. Set `horizontal=True` to "
                "use `wrap=False`, or remove the `wrap` argument."
            ),
        )
    # The main axis follows the direction; alignments along it justify.
    if horizontal:
        direction, justify, align = (
            _HORIZONTAL,
            horizontal_alignment,
            vertical_alignment,
        )
    else:
        direction, justify, align = _VERTICAL, vertical_alignment, horizontal_alignment
        wrap = False
    _check_width(width, allow_content=True)
    # A container with a fixed height or a border shows even when empty.
    allow_empty = isinstance(height, int) or bool(border)
    if border is None:
        border = isinstance(height, int)
    _check_height(height, allow_content=True)
    # Streamlit only uses the ID to give the container its key as a CSS class.
    block_id = (
        element_id("container", user_key=key, key_as_main_identity=False)
        if key
        else None
    )
    return self._block(
        _blitnoi.flex_container(
            direction=direction,
            wrap=wrap,
            border=border,
            gap_size=gap_size,
            pixel_gap=pixel_gap,
            scale=0.0,
            justify=_JUSTIFY.get(_FLEX_TERMS[justify], 0),
            align=_ALIGN.get(_FLEX_TERMS[align], 0),
            allow_empty=allow_empty,
            width=width,
            height=height,
            id=block_id,
            autoscroll=autoscroll,
        ),
        "flex_container",
        # `border` and `horizontal` are styling a non-visual client cannot use
        # (Streamlit 1.67).
        agent_props=(
            _agent_spec.block("container", key=key) if _agent_spec.ACTIVE else None
        ),
    )


def columns(
    self: DeltaGenerator,
    spec: int | Sequence[float],
    *,
    gap: str | int | None = "small",
    vertical_alignment: str = "top",
    border: bool = False,
    divider: bool = False,
    width: int | str = "stretch",
    wrap: bool = True,
) -> list[DeltaGenerator]:
    weights: Any
    if isinstance(spec, int):
        weights = (1,) * spec  # Nothing for zero or less, which is refused.
    elif isinstance(spec, numbers.Integral):
        weights = (1,) * int(spec)
    else:
        weights = spec
    try:
        invalid_spec = len(weights) == 0 or any(weight <= 0 for weight in weights)
    except TypeError as error:
        raise StreamlitInvalidParameterTypeError(
            "spec", type(spec).__name__, ["int", "sequence of numbers"]
        ) from error
    if invalid_spec:
        raise StreamlitInvalidColumnSpecError
    _check_wrap(wrap)
    _check_bool_arg("divider", divider)
    if vertical_alignment not in _COLUMN_ALIGNMENTS:
        raise StreamlitValueError(
            "vertical_alignment",
            [f"'{alignment}'" for alignment in _COLUMN_ALIGNMENTS],
            detail=f"Got {vertical_alignment!r}.",
        )
    gap_size, pixel_gap = _gap(gap)
    _check_width(width, allow_content=False)

    # A row that stretches its columns, then the columns, each taking its
    # share of the row's width.
    row = self._block(
        _blitnoi.flex_container(
            direction=_HORIZONTAL,
            wrap=wrap,
            border=False,
            gap_size=gap_size,
            pixel_gap=pixel_gap,
            scale=1.0,
            justify=0,
            align=_STRETCH,
            allow_empty=False,
            width=width,
            height=None,
            id=None,
            autoscroll=None,
        ),
        "flex_container",
        agent_props=(_agent_spec.block("columns") if _agent_spec.ACTIVE else None),
    )
    total_weight = sum(weights)
    return [
        row._block(
            _blitnoi.column(
                weight=weight / total_weight,
                gap_size=gap_size,
                pixel_gap=pixel_gap,
                vertical_alignment=_COLUMN_ALIGNMENTS[vertical_alignment],
                show_border=border,
                show_divider=divider,
            ),
            "column",
            agent_props=(_agent_spec.block("column") if _agent_spec.ACTIVE else None),
        )
        for weight in weights
    ]


# The column counts `st.grid` accepts.
_GRID_COLUMNS_MIN = 1
_GRID_COLUMNS_MAX = 24
# Block.GridContainer.VerticalAlignment numbers.
_GRID_ALIGNMENTS = {"top": 0, "center": 1, "bottom": 2}


def _is_int(value: object) -> bool:
    """A real int, not a bool."""
    return isinstance(value, numbers.Integral) and not isinstance(value, bool)


def _check_bool_arg(parameter: str, value: object, *, allow_none: bool = False) -> None:
    if allow_none and value is None:
        return
    if not isinstance(value, bool):
        raise StreamlitInvalidParameterTypeError(
            parameter,
            type(value).__name__,
            ["bool", "None"] if allow_none else ["bool"],
        )


def card(
    self: DeltaGenerator,
    label: str,
    *,
    icon: str | None = None,
    caption: str | None = None,
    help: str | None = None,
    key: str | int | None = None,
    border: bool | None = None,
    elevated: bool = False,
    width: int | str = "stretch",
    height: int | str = "stretch",
) -> CardContainer:
    """Streamlit 1.69's `st.card`: a titled panel. What it returns is its
    body; `header_extras` is the slot beside the title."""
    from blitnoi._delta_generator import CardContainer  # noqa: PLC0415 (cycle)

    if label is None:
        raise StreamlitMissingRequiredParameterError("label")
    label = str(label)
    if not label.strip():
        _LOGGER.warning(
            "`label` got an empty value. This is discouraged for accessibility "
            "reasons, because the label is the card's accessible name. Please "
            "provide a non-empty label, or use `st.container(border=True)` for "
            "an untitled group.",
            stack_info=True,
        )
    validated_icon = _icon(icon)
    if validated_icon == "spinner":
        raise StreamlitAPIException(
            'The value "spinner" is not a valid `icon` for `st.card`. '
            "Pass an emoji or a Material icon instead.",
            error_id="card-icon-spinner-not-supported",
        )
    _check_bool_arg("border", border, allow_none=True)
    _check_bool_arg("elevated", elevated)
    _check_width(width, allow_content=True)
    _check_height(height, allow_content=True)
    # Blank texts count as none.
    caption_text = "" if caption is None else str(caption)
    if not caption_text.strip():
        caption_text = ""
    help_text = _help_text(help)
    if not help_text.strip():
        help_text = ""
    key = None if key is None else str(key)
    block = self._block(
        _blitnoi.card(
            label=label,
            icon=validated_icon,
            caption=caption_text,
            help=help_text,
            # An elevated card has its shadow for an outline.
            border=(not elevated) if border is None else border,
            elevated=elevated,
            width=width,
            height=height,
            id=(
                element_id("card", user_key=key, key_as_main_identity=False)
                if key
                else None
            ),
        ),
        "card",
        agent_props=(
            _agent_spec.block(
                "card",
                label=label,
                icon=validated_icon or None,
                caption=caption_text or None,
                help=help_text or None,
                key=key or None,
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    # The body is always the card's first child, the header's slot its second:
    # the frontend and the agent API know them by their places.
    slot = (
        _agent_spec.block("container", transparent=True) if _agent_spec.ACTIVE else None
    )
    body = block._block(
        _blitnoi.flex_container(
            direction=_VERTICAL,
            wrap=False,
            border=False,
            gap_size=_gap("small")[0],
            pixel_gap=None,
            scale=0.0,
            justify=_JUSTIFY["start"],
            align=_ALIGN["start"],
            allow_empty=False,
            width="stretch",
            height="stretch",
            id=None,
            autoscroll=None,
        ),
        "flex_container",
        CardContainer,
        agent_props=slot,
    )
    # The slot scrolls rather than wraps, from its start: what overflows an
    # end-justified row cannot be scrolled to.
    header_extras = block._block(
        _blitnoi.flex_container(
            direction=_HORIZONTAL,
            wrap=False,
            border=False,
            gap_size=_gap("xsmall")[0],
            pixel_gap=None,
            scale=0.0,
            justify=_JUSTIFY["start"],
            align=_ALIGN["center"],
            allow_empty=False,
            width="content",
            height="content",
            id=None,
            autoscroll=None,
        ),
        "flex_container",
        agent_props=slot,
    )
    if not isinstance(body, CardContainer):
        # Outside a run, as `st.grid`: a card that shows nothing.
        body = CardContainer(self._root_container, None, self, "flex_container")
    body._header_extras = header_extras
    return body


def _auto_or_positive(parameter: str, value: Any, keyword: str) -> int | None:
    """`value` as a positive int fitting a uint32, or None for `keyword`."""
    if isinstance(value, str) and value == keyword:
        return None
    if isinstance(value, str):
        raise StreamlitValueError(
            parameter, [f'"{keyword}"', "a positive integer"], detail=f"Got {value!r}."
        )
    if not _is_int(value):
        raise StreamlitInvalidParameterTypeError(
            parameter, type(value).__name__, ["int", f'"{keyword}"']
        )
    if value < 1:
        raise StreamlitValueError(
            parameter, [f'"{keyword}"', "a positive integer"], detail=f"Got {value!r}."
        )
    _validate_uint32_max(parameter, value)
    return int(value)


def grid(
    self: DeltaGenerator,
    columns: str | int = "auto",
    *,
    min_column_width: str | int = "auto",
    wrap: bool = True,
    gap: Any = "small",
    vertical_alignment: str = "top",
    border: bool = False,
    row_height: str | int = "content",
    width: int | str = "stretch",
    height: int | str = "content",
    key: str | int | None = None,
    dense: bool = False,
) -> GridContainer:
    """Streamlit 1.67's `st.grid`: a grid that places its cells in order,
    each element written into it, or each `grid.cell()`, being one."""
    from blitnoi._delta_generator import GridContainer  # noqa: PLC0415 (cycle)

    if not isinstance(wrap, bool):
        raise StreamlitValueError("wrap", ["True", "False"])
    _check_bool_arg("border", border)
    _check_bool_arg("dense", dense)
    declared: str | int
    if isinstance(columns, str) and columns == "auto":
        declared = "auto"
    elif isinstance(columns, str):
        raise StreamlitValueError(
            "columns", ['"auto"', "an integer from 1 to 24"], detail=f"Got {columns!r}."
        )
    elif not _is_int(columns):
        raise StreamlitInvalidParameterTypeError(
            "columns", type(columns).__name__, ["int", '"auto"']
        )
    elif not _GRID_COLUMNS_MIN <= columns <= _GRID_COLUMNS_MAX:
        raise StreamlitValueOutOfRangeError(
            "columns", columns, _GRID_COLUMNS_MIN, _GRID_COLUMNS_MAX
        )
    else:
        declared = int(columns)
    if declared == "auto" and wrap is False:
        raise StreamlitIncompatibleParametersError(
            'columns="auto"',
            "wrap=False",
            explanation=(
                "`wrap=False` requires an explicit column count. "
                "Pass an integer, such as `st.grid(3, wrap=False)`."
            ),
        )
    min_column_width_px = _auto_or_positive(
        "min_column_width", min_column_width, "auto"
    )
    if isinstance(gap, (tuple, list)):
        if len(gap) != 2:
            raise StreamlitValueError(
                "gap",
                ["a gap size", "a 2-tuple or 2-list of (row_gap, column_gap)"],
                detail=f"Got a sequence with {len(gap)} elements.",
            )
        row_gap, column_gap = gap
        row_detail: str | None = f"Got {row_gap!r} for the row gap in `gap`."
        column_detail: str | None = f"Got {column_gap!r} for the column gap in `gap`."
    else:
        row_gap = column_gap = gap
        row_detail = column_detail = None
    if vertical_alignment not in _GRID_ALIGNMENTS:
        raise StreamlitValueError(
            "vertical_alignment",
            [f"'{alignment}'" for alignment in _GRID_ALIGNMENTS],
            detail=f"Got {vertical_alignment!r}.",
        )
    row_height_px = _auto_or_positive("row_height", row_height, "content")
    _check_width(width, allow_content=False)
    _check_height(height, allow_content=True)
    row_gap_size, row_pixel_gap = _gap(row_gap, detail=row_detail)
    column_gap_size, column_pixel_gap = _gap(column_gap, detail=column_detail)
    key = None if key is None else str(key)
    block_id = (
        element_id("grid", user_key=key, key_as_main_identity=False) if key else None
    )
    block = self._block(
        _blitnoi.grid_container(
            columns=declared if isinstance(declared, int) else None,
            min_column_width_px=min_column_width_px,
            row_gap_size=row_gap_size,
            row_pixel_gap=row_pixel_gap,
            column_gap_size=column_gap_size,
            column_pixel_gap=column_pixel_gap,
            vertical_alignment=_GRID_ALIGNMENTS[vertical_alignment],
            border=border,
            wrap=wrap,
            dense=dense,
            row_height=row_height_px,
            width=width,
            height=height,
            id=block_id,
        ),
        "grid_container",
        GridContainer,
        # Cells stay in source order, which a non-visual client reads.
        agent_props=(
            _agent_spec.block("grid", key=key) if _agent_spec.ACTIVE else None
        ),
    )
    if not isinstance(block, GridContainer):
        # Outside a run, as Streamlit: a grid that shows nothing.
        block = GridContainer(self._root_container, None, self, "grid_container")
    block._declared_columns = declared
    return block


def grid_cell(
    self: GridContainer, *, column_span: int | str = 1, row_span: int = 1
) -> DeltaGenerator:
    """`GridContainer.cell`: the grid's next cell, over `column_span`
    columns ("all" for the whole row) and `row_span` rows."""
    span: int | str
    if isinstance(column_span, str) and column_span == "all":
        span = "all"
    elif isinstance(column_span, str):
        raise StreamlitValueError(
            "column_span",
            ['"all"', "a positive integer"],
            detail=f"Got {column_span!r}.",
        )
    elif not _is_int(column_span):
        raise StreamlitInvalidParameterTypeError(
            "column_span", type(column_span).__name__, ["int", '"all"']
        )
    elif column_span < 1:
        raise StreamlitValueError(
            "column_span",
            ['"all"', "a positive integer"],
            detail=f"Got {column_span!r}.",
        )
    else:
        _validate_uint32_max("column_span", column_span)
        declared = self._declared_columns
        if declared != "auto" and column_span > int(declared):
            raise StreamlitValueOutOfRangeError("column_span", column_span, 1, declared)
        span = int(column_span)
    if not _is_int(row_span):
        raise StreamlitInvalidParameterTypeError(
            "row_span", type(row_span).__name__, ["int"]
        )
    if row_span < 1:
        raise StreamlitValueError(
            "row_span", ["a positive integer"], detail=f"Got {row_span!r}."
        )
    _validate_uint32_max("row_span", row_span)
    return self._block(
        _blitnoi.flex_container(
            direction=_VERTICAL,
            wrap=False,
            border=False,
            gap_size=_GAP_SIZES["small"],
            pixel_gap=None,
            scale=0.0,
            justify=_JUSTIFY["start"],
            align=_ALIGN["start"],
            allow_empty=True,
            width=None,
            height=None,
            id=None,
            autoscroll=None,
            # Unset fields are a span of one.
            grid_cell=(
                span if isinstance(span, int) and span > 1 else 0,
                row_span if row_span > 1 else 0,
                span == "all",
            ),
        ),
        "flex_container",
        agent_props=(_agent_spec.block("cell") if _agent_spec.ACTIVE else None),
    )


@_docs.extends(_docs.callback("on_change"))
def expander(
    self: DeltaGenerator,
    label: str,
    expanded: bool = False,
    *,
    key: str | int | None = None,
    icon: str | None = None,
    type: str = "default",
    width: int | str = "stretch",
    on_change: str | Callable[..., Any] = "ignore",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    bind: str | None = None,
) -> DeltaGenerator:
    if label is None:
        raise StreamlitMissingRequiredParameterError("label")
    _check_on_change(on_change)
    if type not in _EXPANDABLE_TYPES:
        raise StreamlitValueError("type", [repr(name) for name in _EXPANDABLE_TYPES])
    # Checked here: an invalid value would leave the expander stateless, and
    # `_register` would never see it.
    _check_bind(bind)
    key = None if key is None else str(key)
    stateful = on_change != "ignore" or bind == "query-params"
    default_expanded = expanded
    widget_id = None
    block_id = None
    if stateful:
        expanded, widget_id = _openable_widget(
            self, "expander", key, on_change, args, kwargs,
            lambda ui: ui if ui is not None else default_expanded, "bool_value",
            False,
            {"label": label, "expanded": expanded, "icon": icon, "width": width,
             "type": type},
            bind=bind,
        )  # fmt: skip
        block_id = widget_id
    elif key is not None:
        block_id = element_id(
            "expander", user_key=key, dg=self, key_as_main_identity=False, type=type
        )
    _check_width(width, allow_content=False)
    block = self._block(
        _blitnoi.expandable(
            label=label,
            expanded=expanded,
            icon=_icon(icon),
            id=widget_id,
            expandable_type=_EXPANDABLE_TYPES[type],
            block_id=block_id,
            width=width,
            # The browser omits the default from the URL.
            query_param_key=key if bind == "query-params" else None,
            default_expanded=default_expanded if bind == "query-params" else None,
        ),
        "expandable",
        # Addressable only when stateful: otherwise being open is
        # browser-local state (Streamlit 1.67).
        agent_props=(
            _agent_spec.block(
                "expander",
                key=widget_id or key,
                action="value" if stateful else None,
                value_schema=_agent_spec.BOOLEAN if stateful else None,
                label=label,
                expanded=None if stateful else default_expanded,
                icon=icon,
                type=type,
                on_change=_reported_on_change(on_change, stateful=stateful),
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    if stateful and hasattr(block, "_open"):
        block._open = expanded  # ty: ignore[invalid-assignment]
    return block


@_docs.extends(_docs.callback("on_change"))
def tabs(
    self: DeltaGenerator,
    tabs: Sequence[str],
    *,
    width: int | str = "stretch",
    height: int | str = "content",
    default: str | None = None,
    key: str | int | None = None,
    on_change: str | Callable[..., Any] = "ignore",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    bind: str | None = None,
) -> Sequence[DeltaGenerator]:
    if not tabs:
        raise StreamlitMissingRequiredParameterError(
            "tabs", detail="Provide at least one tab label."
        )
    if default and default not in tabs:
        raise StreamlitValueError(
            "default",
            ["a tab label from `tabs`"],
            detail=f"`{default}` is not in the list of tabs.",
        )
    for tab in tabs:
        if not isinstance(tab, str):
            raise StreamlitInvalidParameterTypeError(
                "tabs", type(tab).__name__, ["a string for each tab label"]
            )
    _check_on_change(on_change)
    _check_bind(bind)
    if bind == "query-params":
        # The URL names the open tab by its label.
        if any(not label for label in tabs):
            raise StreamlitValueError(
                "tabs",
                ["non-empty labels"],
                detail="Tab labels must be non-empty when bind='query-params'.",
            )
        if len(set(tabs)) != len(tabs):
            raise StreamlitValueError(
                "tabs",
                ["unique labels"],
                detail="Tab labels must be unique when bind='query-params'.",
            )
    key = None if key is None else str(key)
    default_index = tabs.index(default) if default else 0
    default_label = tabs[default_index]
    stateful = on_change != "ignore" or bind == "query-params"
    widget_id = None
    block_id = None
    current_label = default_label
    if stateful:
        current_label, widget_id = _openable_widget(
            self, "tabs", key, on_change, args, kwargs,
            lambda ui: ui if ui is not None else default_label, "string_value",
            False,
            {"tabs": tuple(tabs), "width": width, "height": height, "default": default},
            bind=bind,
            formatted_options=list(tabs),
        )  # fmt: skip
        if current_label not in tabs:
            current_label = default_label
            if key is not None:
                # The stored label is gone: the state and `.open` agree on
                # the default again, and a bound URL forgets it.
                session_state().reset_state_value(key, default_label)
                if bind == "query-params":
                    session_state().query_params.remove_param(key)
        block_id = widget_id
    elif key is not None:
        block_id = element_id("tabs", user_key=key, dg=self, key_as_main_identity=False)
    _check_width(width, allow_content=False)
    _check_height(height, allow_content=True)
    try:
        current_index = tabs.index(current_label)
    except ValueError:
        current_index = default_index
    tab_container = self._block(
        _blitnoi.tab_container(
            default_tab_index=current_index,
            id=widget_id,
            block_id=block_id,
            # A fixed height stays reserved even when the open tab is empty.
            allow_empty=isinstance(height, int),
            width=width,
            height=height,
            # The default label, not the current one, which the index gives:
            # the browser omits it from the URL.
            query_param_key=key if bind == "query-params" else None,
            default_tab_label=default_label if bind == "query-params" else None,
        ),
        "tab_container",
        # A request selects a tab by its label, when the tabs are a widget
        # (Streamlit 1.67).
        agent_props=(
            _agent_spec.block(
                "tabs",
                key=widget_id or key,
                action="value" if stateful else None,
                value_schema=_agent_spec.STRING if stateful else None,
                choices=list(tabs) if stateful else None,
                tabs=list(tabs),
                on_change=_reported_on_change(on_change, stateful=stateful),
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    tab_dgs = []
    for index, label in enumerate(tabs):
        tab_dg = tab_container._block(
            _blitnoi.tab(label=label),
            "tab",
            agent_props=(
                _agent_spec.block(
                    "tab",
                    label=label,
                    open=None if stateful else index == current_index,
                )
                if _agent_spec.ACTIVE
                else None
            ),
        )
        if stateful and hasattr(tab_dg, "_open"):
            tab_dg._open = label == current_label  # ty: ignore[invalid-assignment]
        tab_dgs.append(tab_dg)
    return tuple(tab_dgs)


@_docs.extends(_docs.callback("on_change"))
def popover(
    self: DeltaGenerator,
    label: str,
    *,
    type: str = "secondary",
    help: str | None = None,
    icon: str | None = None,
    disabled: bool = False,
    use_container_width: bool | None = None,
    width: int | str = "content",
    wrap: bool | None = None,
    size: str | None = None,
    key: str | int | None = None,
    on_change: str | Callable[..., Any] = "ignore",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
) -> DeltaGenerator:
    if label is None:
        raise StreamlitMissingRequiredParameterError("label")
    if use_container_width is not None:
        width = "stretch" if use_container_width else "content"
    if type not in _BUTTON_TYPES:
        raise StreamlitValueError("type", [f"'{name}'" for name in _BUTTON_TYPES])
    size_number = _button_size(size)
    _check_on_change(on_change)
    key = None if key is None else str(key)
    stateful = on_change != "ignore"
    is_open = False
    widget_id = None
    block_id = None
    if stateful:
        # `size` stays out of the ID: the popover stays open when it changes.
        is_open, widget_id = _openable_widget(
            self, "popover", key, on_change, args, kwargs,
            lambda ui: ui if ui is not None else False, "bool_value", disabled,
            {"label": label, "type": type, "help": help, "icon": icon,
             "disabled": disabled, "width": width},
        )  # fmt: skip
        block_id = widget_id
    elif key is not None:
        block_id = element_id(
            "popover", user_key=key, dg=self, key_as_main_identity=False
        )
    _check_width(width, allow_content=True)
    block = self._block(
        _blitnoi.popover(
            label=label,
            help=str(help) if help else "",
            disabled=disabled,
            icon=_icon(icon),
            popover_type=type,
            open=is_open,
            id=widget_id,
            wrap=wrap,
            block_id=block_id,
            width=width,
            size=size_number,
        ),
        "popover",
        agent_props=(
            _agent_spec.block(
                "popover",
                key=widget_id or key,
                action="value" if stateful else None,
                value_schema=_agent_spec.BOOLEAN if stateful else None,
                label=label,
                type=type,
                help=str(help) if help else None,
                icon=icon,
                disabled=disabled,
                open=None if stateful else is_open,
                on_change=_reported_on_change(on_change, stateful=stateful),
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    if stateful and hasattr(block, "_open"):
        block._open = is_open  # ty: ignore[invalid-assignment]
    return block


def _reported_on_change(on_change: Any, *, stateful: bool) -> str | None:
    """The `on_change` mode the agent API reports, None for a container that
    is no widget; a callback reruns, which is all a client sees."""
    if not stateful:
        return None
    return "ignore" if on_change == "ignore" else "rerun"


def _check_on_change(on_change: Any) -> None:
    if not callable(on_change) and on_change not in {"ignore", "rerun"}:
        raise StreamlitValueError(
            "on_change", ["'rerun'", "'ignore'", "a callback function"]
        )


def _check_bind(bind: Any) -> None:
    if bind is not None and bind != "query-params":
        raise StreamlitValueError("bind", ["'query-params'", "None"])


def _openable_widget(
    dg: DeltaGenerator,
    element_type: str,
    key: str | None,
    on_change: Any,
    args: Sequence[Any] | None,
    kwargs: dict[str, Any] | None,
    deserializer: Callable[[Any], Any],
    value_type: str,
    disabled: bool,
    identity: dict[str, Any],
    *,
    bind: str | None = None,
    formatted_options: list[str] | None = None,
) -> tuple[Any, str]:
    """Registers a container that reports its state like a widget; returns
    that state and the container's widget ID, which `identity` determines, in
    Streamlit's order. With `bind`, the state follows the URL."""
    check_cache_replay_rules()
    callback = on_change if callable(on_change) else None
    if key is not None:
        user_key(key)  # Rejects empty and reserved keys.
    if callback is not None and dg._current_form_id():
        raise StreamlitInvalidFormCallbackError
    widget_id = element_id(
        element_type, user_key=key, dg=dg, key_as_main_identity=False, **identity
    )
    state, _ = _register(
        widget_id,
        key,
        deserializer,
        value_type,
        callback,
        args if callback else None,
        kwargs if callback else None,
        disabled,
        lambda value: value,
        bind=bind,
        clearable=False,
        formatted_options=formatted_options,
    )
    return state, widget_id
