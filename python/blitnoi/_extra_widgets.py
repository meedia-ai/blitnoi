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
# Parts adapted from Streamlit 1.66's `streamlit.elements.lib.policies` and
# `streamlit.elements.widgets.pagination` for Blitnoï.
"""More widgets, with the signatures and rules of Streamlit 1.66:
`st.link_button`, `st.menu_button`, `st.feedback` and `st.pagination`."""

from __future__ import annotations

import logging
import numbers
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any, cast

from blitnoi import _agent_spec, _blitnoi, _docs, _form_rules
from blitnoi._commands import _button_size, _check_width, _help_text, _icon
from blitnoi._dataframe_util import to_list
from blitnoi._state import current, element_id, session_state, user_key
from blitnoi._widgets import (
    FORM_DOCS_INFO,
    _callback,
    _check_comparable,
    _normalize_shortcut,
    _query_param_key,
    _register,
    save_for_app_testing,
)
from blitnoi.errors import (
    StreamlitAPIException,
    StreamlitInvalidLayoutContextError,
    StreamlitInvalidParameterTypeError,
    StreamlitMissingRequiredParameterError,
    StreamlitValueAssignmentNotAllowedError,
    StreamlitValueError,
    StreamlitValueOutOfRangeError,
)

if TYPE_CHECKING:
    from blitnoi._delta_generator import DeltaGenerator

_LOGGER = logging.getLogger(__name__)
_BUTTON_TYPES = ("primary", "secondary", "tertiary")
# Feedback.FeedbackType numbers, and how many options each has.
_FEEDBACK_TYPES = {"thumbs": (0, 2), "faces": (1, 5), "stars": (2, 5)}


def _check_policies(
    dg: DeltaGenerator,
    key: str | None,
    callback: Any,
    *,
    writes_allowed: bool = True,
    param_name: str = "on_change",
    modes: bool = False,
) -> Callable[..., Any] | None:
    """Streamlit's checks of a widget: its callback, its key, and the key's
    value for widgets that `st.session_state` cannot set. With `modes`, the
    callback may also be "rerun" or "ignore", which give no callback."""
    callback, _ = _callback(dg, callback, param_name=param_name, modes=modes)
    if key is not None:
        user_key(key)
        if (
            not writes_allowed
            and current() is not None
            and session_state().is_set_this_run(key)
        ):
            raise StreamlitValueAssignmentNotAllowedError(key)
    return cast("Callable[..., Any] | None", callback)


def checked_label(label: Any) -> str:
    """The label as text, which Streamlit warns about when it is empty."""
    text = "" if label is None else str(label)
    if not text:
        _LOGGER.warning(
            "`label` got an empty value. This is discouraged for accessibility "
            "reasons and may be disallowed in the future by raising an exception. "
            "Please provide a non-empty label and hide it with label_visibility "
            "if needed.",
            stack_info=True,
        )
    return text


def _icon_position(icon_position: Any) -> str:
    if icon_position is None:
        return "left"
    if icon_position not in ("left", "right"):
        raise StreamlitValueError("icon_position", ["'left'", "'right'"])
    return cast("str", icon_position)


# st.link_button


@_docs.extends(_docs.callback("on_click"))
def link_button(
    self: DeltaGenerator,
    label: str,
    url: str,
    *,
    key: str | int | None = None,
    on_click: str | Callable[..., Any] = "ignore",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    help: str | None = None,  # noqa: A002
    type: str = "secondary",  # noqa: A002
    icon: str | None = None,
    icon_position: str = "left",
    disabled: bool = False,
    use_container_width: bool | None = None,
    width: int | str = "content",
    shortcut: str | None = None,
    wrap: bool | None = None,
    size: str | None = None,
) -> Any:
    if type not in _BUTTON_TYPES:
        raise StreamlitValueError("type", [f"'{name}'" for name in _BUTTON_TYPES])
    icon_position = _icon_position(icon_position)
    if use_container_width is not None:
        width = "stretch" if use_container_width else "content"
    key = None if key is None else str(key)
    label = "" if label is None else str(label)
    callback, ignore_rerun = _callback(
        self, on_click, modes=True, param_name="on_click"
    )
    normalized_shortcut = None if shortcut is None else _normalize_shortcut(shortcut)
    size_number = _button_size(size)
    # Only a link button that reruns the app, or has a key, is a widget.
    is_widget = not ignore_rerun or key is not None
    widget_id = ""
    if is_widget:
        callback = _check_policies(self, key, callback, writes_allowed=False)
    if is_widget or normalized_shortcut is not None:
        widget_id = element_id(
            "link_button",
            user_key=key,
            dg=self,
            key_as_main_identity=is_widget,
            label=label,
            icon=icon,
            url=url,
            help=help,
            type=type,
            width=width,
            size=size,
            icon_position=icon_position,
            shortcut=normalized_shortcut,
        )
    clicked = None
    if not ignore_rerun:
        clicked, _ = _register(
            widget_id,
            key,
            lambda ui: ui or False,
            "trigger_value",
            callback,
            args,
            kwargs,
            disabled,
            bool,
        )
    _check_width(width, allow_content=True)
    output = self._enqueue(
        _blitnoi.link_button(
            widget_id,
            label,
            url=url,
            help="" if help is None else _help_text(help),
            button_type=type,
            disabled=disabled,
            icon="" if icon is None else _icon(icon),
            icon_position=1 if icon_position == "right" else 0,
            shortcut=normalized_shortcut or "",
            ignore_rerun=ignore_rerun,
            wrap=wrap,
            width=width,
            size=size_number,
        ),
        agent_props=(
            _agent_spec.element(
                "link_button",
                # With `on_click`, a click also reaches the server, as a rerun or
                # the callback, which a client can fire without opening the URL.
                key=widget_id or key,
                action="trigger" if not ignore_rerun else None,
                label=label,
                url=url,
                help=_help_text(help) or None,
                icon=icon,
                type=type,
                disabled=disabled,
                on_click="ignore" if ignore_rerun else "rerun",
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    return output if ignore_rerun else clicked


# st.menu_button


@_docs.extends(_docs.callback("on_click"))
def menu_button(
    self: DeltaGenerator,
    label: str,
    options: Any,
    *,
    key: str | int | None = None,
    help: str | None = None,  # noqa: A002
    on_click: Callable[..., Any] | None = None,
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    type: str = "secondary",  # noqa: A002
    icon: str | None = None,
    disabled: bool = False,
    width: int | str = "content",
    format_func: Callable[[Any], str] = str,
    wrap: bool | None = None,
    size: str | None = None,
) -> Any:
    key = None if key is None else str(key)
    label = "" if label is None else str(label)
    callback = _check_policies(
        self, key, on_click, writes_allowed=False, param_name="on_click"
    )
    if current() is not None and self._current_form_id():
        raise StreamlitInvalidLayoutContextError(
            f"`st.menu_button()` can't be used in an `st.form()`.{FORM_DOCS_INFO}"
        )
    if type not in _BUTTON_TYPES:
        raise StreamlitValueError("type", [f"'{name}'" for name in _BUTTON_TYPES])
    _check_width(width, allow_content=True)
    size_number = _button_size(size)
    opt = to_list(options)
    if len(opt) == 0:
        raise StreamlitMissingRequiredParameterError(
            "options", detail="Provide at least one option."
        )
    _check_comparable(opt)
    formatted_options = [format_func(option) for option in opt]
    positions = {text: index for index, text in enumerate(formatted_options)}
    if len(formatted_options) != len(positions):
        raise StreamlitAPIException(
            "The `format_func` produced duplicate labels for the menu button "
            "options. Each formatted option label must be unique.",
            error_id="menu-button-duplicate-format-labels",
        )
    widget_id = element_id(
        "menu_button",
        user_key=key,
        dg=self,
        key_as_main_identity=True,
        label=label,
        options=formatted_options,
        help=help,
        type=type,
        icon=icon,
        width=width,
        size=size,
    )

    def deserialize(ui: str | None) -> Any:
        if ui is None:
            return None
        index = positions.get(ui)
        return opt[index] if index is not None else None

    def serialize(value: Any) -> str | None:
        if value is None:
            return None
        try:
            return format_func(value)
        except Exception:  # noqa: BLE001
            return str(value)

    chosen, _ = _register(
        widget_id,
        key,
        deserialize,
        "string_trigger_value",
        callback,
        args,
        kwargs,
        disabled,
        serialize,
    )
    # Menus reset after each run: AppTest needs their value, and their
    # options for `click_index()`.
    save_for_app_testing(
        widget_id, {"format_func": format_func, "value": chosen, "options": opt}
    )
    self._enqueue(
        _blitnoi.menu_button(
            widget_id,
            label,
            options=formatted_options,
            help="" if help is None else _help_text(help),
            button_type=type,
            disabled=disabled,
            icon="" if icon is None else _icon(icon),
            wrap=wrap,
            width=width,
            size=size_number,
        ),
        agent_props=(
            _agent_spec.element(
                "menu_button",
                key=widget_id,
                # A payload-bearing trigger: the fired option is its value.
                action="trigger",
                value_schema=_agent_spec.STRING,
                label=label,
                options=list(formatted_options) if _agent_spec.is_recording() else None,
                help=_help_text(help) or None,
                icon=icon,
                type=type,
                disabled=disabled,
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    return chosen


# st.feedback


@_docs.extends(_docs.callback("on_change"))
def feedback(
    self: DeltaGenerator,
    options: str = "thumbs",
    *,
    key: str | int | None = None,
    default: int | None = None,
    disabled: bool = False,
    on_change: Callable[..., Any] | str | None = "rerun",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    width: int | str = "content",
    bind: str | None = None,
    persist_state: str | None = None,
    required: bool | str = False,
    validator: Callable[..., Any] | None = None,
    focus: bool = False,
) -> int | None:
    if options not in _FEEDBACK_TYPES:
        raise StreamlitValueError("options", ["'thumbs'", "'faces'", "'stars'"])
    feedback_type, count = _FEEDBACK_TYPES[options]
    if default is not None and not 0 <= default < count:
        raise StreamlitValueOutOfRangeError("default", default, 0, count - 1)
    key = None if key is None else str(key)
    _check_width(width, allow_content=True)
    callback = _check_policies(self, key, on_change, modes=True)
    widget_id = element_id(
        "feedback",
        user_key=key,
        dg=self,
        key_as_main_identity=frozenset({"options"}),
        options=options,
        default=default,
        width=width,
    )

    def deserialize(ui: str | None) -> int | None:
        if ui is None:
            return default
        if ui == "":
            return None
        value = int(ui)
        # An index that names no option, from the URL or a stored state,
        # is the default, as on Streamlit 1.67.
        return value if 0 <= value < count else default

    required_message, rule = _form_rules.rules_of(self, required, validator)
    value, changed = _register(
        widget_id,
        key,
        deserialize,
        "string_value",
        callback,
        args,
        kwargs,
        disabled,
        lambda value: "" if value is None else str(value),
        bind=bind,
        persist_state=persist_state,
        clearable=True,
        form_id=self._current_form_id(),
        required=required_message,
        validator=rule,
        # The widget has no label of its own.
        label="",
    )
    save_for_app_testing(widget_id, None)
    # A value set through the session state that names no option is reset to
    # the default, there too.
    if value is not None and (
        isinstance(value, bool)
        or not isinstance(value, numbers.Integral)
        or not 0 <= int(value) < count
    ):
        value = default
        changed = True
        if key is not None:
            session_state().reset_state_value(key, value)
    self._enqueue(
        _form_rules.marked(
            _blitnoi.feedback(
                widget_id,
                feedback_type=feedback_type,
                default=default,
                disabled=disabled,
                form_id=self._current_form_id(),
                value=value if changed else None,
                set_value=changed,
                width=width,
                ignore_rerun=on_change == "ignore",
                query_param_key=_query_param_key(bind, key),
            ),
            widget_id,
            required_message,
            focus=focus,
        ),
        agent_props=(
            _agent_spec.element(
                "feedback",
                key=widget_id,
                action="value",
                # Choosing the current option again clears it.
                clearable=True,
                # The index of the chosen option. `options` names the set.
                value_schema=_agent_spec.INTEGER,
                choices=list(range(count)),
                options=options,
                disabled=disabled,
                on_change="ignore" if on_change == "ignore" else "rerun",
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    _form_rules.error_after(self, widget_id)
    return cast("int | None", value)


# st.pagination


@_docs.extends(_docs.callback("on_change"))
def pagination(
    self: DeltaGenerator,
    num_pages: int,
    *,
    default: int = 1,
    max_visible_pages: int | None = 7,
    width: int | str = "content",
    key: str | int | None = None,
    on_change: Callable[..., Any] | str | None = "rerun",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    disabled: bool = False,
    bind: str | None = None,
    persist_state: str | None = None,
) -> int:
    key = None if key is None else str(key)
    if not isinstance(num_pages, int) or isinstance(num_pages, bool) or num_pages < 1:
        raise StreamlitAPIException(
            f"`num_pages` must be an integer of at least 1. Got {num_pages}.",
            error_id="pagination-invalid-num-pages",
        )
    if isinstance(default, bool) or not isinstance(default, int):
        raise StreamlitInvalidParameterTypeError(
            "default", type(default).__name__, ["int"]
        )
    if not 1 <= default <= num_pages:
        raise StreamlitValueOutOfRangeError("default", default, 1, num_pages)
    if max_visible_pages is not None and (
        not isinstance(max_visible_pages, int)
        or isinstance(max_visible_pages, bool)
        or max_visible_pages < 0
    ):
        raise StreamlitAPIException(
            "`max_visible_pages` must be a non-negative integer or None. Got "
            f"{max_visible_pages}.",
            error_id="pagination-invalid-max-visible-pages",
        )
    callback = _check_policies(self, key, on_change, modes=True)
    widget_id = element_id(
        "pagination",
        user_key=key,
        dg=self,
        key_as_main_identity=True,
        num_pages=num_pages,
        default=default,
        max_visible_pages=max_visible_pages,
        width=width,
    )

    def deserialize(ui: int | None) -> int:
        if ui is None or ui < 1 or ui > num_pages:
            return default
        return ui

    value, changed = _register(
        widget_id,
        key,
        deserialize,
        "int_value",
        callback,
        args,
        kwargs,
        disabled,
        lambda v: v,
        bind=bind,
        persist_state=persist_state,
        clearable=False,
    )
    save_for_app_testing(widget_id, None)
    page = value
    # A page set through st.session_state that does not exist gives way to
    # the default one.
    if not (
        isinstance(page, int) and not isinstance(page, bool) and 1 <= page <= num_pages
    ):
        page = default
        if key is not None:
            session_state().reset_state_value(key, page)
    set_value = changed or page != value
    _check_width(width, allow_content=True)
    self._enqueue(
        _blitnoi.pagination(
            widget_id,
            num_pages=num_pages,
            default=default,
            max_visible_pages=max_visible_pages,
            disabled=disabled,
            form_id=self._current_form_id(),
            value=page if set_value else 0,
            set_value=set_value,
            width=width,
            query_param_key=_query_param_key(bind, key),
            ignore_rerun=on_change == "ignore",
        ),
        agent_props=(
            _agent_spec.element(
                "pagination",
                key=widget_id,
                action="value",
                value_schema=_agent_spec.INTEGER,
                num_pages=num_pages,
                disabled=disabled,
                on_change="ignore" if on_change == "ignore" else "rerun",
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    return page
