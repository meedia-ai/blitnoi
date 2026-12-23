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
# Parts adapted from Streamlit 1.66's `streamlit.elements.widgets.slider`,
# `streamlit.elements.widgets.button` and
# `streamlit.elements.widgets.number_input` for Blitnoï.
"""Widget commands, with the signatures and rules of Streamlit 1.66.

Each command computes the widget's ID as Streamlit does, registers the widget
with the session state, which resolves its value, and builds its protobuf
through the native module; the DeltaGenerator it is called on places it.
Values travel between the browser and the script in Streamlit's wire formats:
the session state keeps what the browser sends, and the deserializers below
turn it into what the command returns. Errors are Streamlit's, message for
message.
"""

from __future__ import annotations

import logging
import math
import numbers
import re
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from enum import Enum, EnumMeta
from typing import TYPE_CHECKING, Any, cast

from blitnoi import _agent_spec, _blitnoi, _config, _docs, _focus, _form_rules, _i18n
from blitnoi._caching import check_cache_replay_rules, time_to_seconds
from blitnoi._commands import (
    _button_size,
    _check_height,
    _check_width,
    _help_text,
    _icon,
    _invalid_value,
)
from blitnoi._dataframe_util import to_list
from blitnoi._state import (
    TESTING_KEY,
    WidgetMetadata,
    current,
    current_fragment_id,
    element_id,
    session_state,
    user_key,
)
from blitnoi.errors import (
    StreamlitAPIException,
    StreamlitDefaultNotInOptionsError,
    StreamlitIncompatibleParametersError,
    StreamlitInvalidFormCallbackError,
    StreamlitInvalidLayoutContextError,
    StreamlitInvalidMinMaxError,
    StreamlitInvalidNumberFormatError,
    StreamlitInvalidParameterTypeError,
    StreamlitJSNumberBoundsError,
    StreamlitMissingRequiredParameterError,
    StreamlitMixedNumericTypesError,
    StreamlitSelectionCountExceedsMaxError,
    StreamlitValueAboveMaxError,
    StreamlitValueAssignmentNotAllowedError,
    StreamlitValueBelowMinError,
    StreamlitValueError,
    StreamlitValueOutOfRangeError,
)

if TYPE_CHECKING:
    from blitnoi._delta_generator import DeltaGenerator

_LOGGER = logging.getLogger(__name__)
_LABEL_VISIBILITIES = {"visible": 0, "hidden": 1, "collapsed": 2}
_ON_CHANGE_MODES = ("rerun", "ignore")
_FILTER_MODES = {"fuzzy": 0, "contains": 1, "prefix": 2, None: 3}
# What each text_input type implies, unless given: the proto type, icon,
# placeholder, (regex, message) validation rule and autocomplete. The regexes
# are Streamlit's, which the browser applies.
_TEXT_INPUT_TYPES = {
    "default": (0, None, None, None, ""),
    "password": (1, None, None, None, "new-password"),
    "email": (
        2,
        ":material/mail:",
        "you@example.com",
        (r"^[^\s@]+@[^\s@]+\.[^\s@]+$", "Enter a valid email address."),
        "email",
    ),
    "url": (
        3,
        ":material/link:",
        "https://example.com",
        (r"^([Hh][Tt][Tt][Pp][Ss]?://)?[^\s/.]+\.[^\s]+$", "Enter a valid URL."),
        "url",
    ),
    "phone": (4, ":material/call:", "+1 234 567 8900", None, "tel"),
    "search": (5, ":material/search:", "Search", None, "off"),
}
_HEX_COLOR = re.compile(r"^#(?:[0-9a-fA-F]{3}){1,2}$")
# Float options this close are the same option, as in Streamlit.
_FLOAT_EQUALITY_EPSILON = 0.000000000005
_TEXT_AREA_HEIGHT = 122
_TEXT_AREA_HEIGHT_COLLAPSED = 94
# Bounds the frontend can represent, used when a number_input has none.
_MAX_SAFE_INTEGER = 2**53 - 1
_MAX_FLOAT = 1.7976931348623157e308

# Slider data types, as numbered in Slider.proto.
_INT, _FLOAT, _DATETIME, _DATE, _TIME = range(5)
_TIMELIKE = (_DATETIME, _DATE, _TIME)
# What the session state holds no value for, where None is one.
_NO_VALUE: Any = object()
_SLIDER_TYPES = (numbers.Integral, numbers.Real, datetime, date, time)
_UTC_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
# Dates and times travel as microseconds since the epoch, which the browser
# holds exactly up to _MAX_SAFE_INTEGER: these are the first and last days
# usable at any time of day.
_SAFE_TIMELIKE_SPAN = timedelta(microseconds=_MAX_SAFE_INTEGER)
_MIN_SAFE_DAY = (datetime(1970, 1, 1) - _SAFE_TIMELIKE_SPAN).date() + timedelta(days=1)
_MAX_SAFE_DAY = (datetime(1970, 1, 1) + _SAFE_TIMELIKE_SPAN).date() - timedelta(days=1)

# Button shortcuts, normalized as Streamlit does for the browser.
_SHORTCUT_MODIFIERS = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "cmd": "cmd",
    "command": "cmd",
    "meta": "cmd",
    "alt": "alt",
    "option": "alt",
    "shift": "shift",
    "mod": "ctrl",
}
_SHORTCUT_MODIFIER_ORDER = ("ctrl", "cmd", "alt", "shift")
_SHORTCUT_KEYS = {
    "enter": "enter",
    "return": "enter",
    "space": "space",
    "spacebar": "space",
    "tab": "tab",
    "escape": "escape",
    "esc": "escape",
    "backspace": "backspace",
    "delete": "delete",
    "del": "delete",
    "home": "home",
    "end": "end",
    "pageup": "pageup",
    "pagedown": "pagedown",
    "left": "left",
    "arrowleft": "left",
    "right": "right",
    "arrowright": "right",
    "up": "up",
    "arrowup": "up",
    "down": "down",
    "arrowdown": "down",
}
# The frontend keeps C and R for its own shortcuts.
_RESERVED_SHORTCUT_KEYS = {"c", "r"}
_BROWSER_SHORTCUTS = frozenset({
    "ctrl+t", "cmd+t", "ctrl+w", "cmd+w", "ctrl+n", "cmd+n", "ctrl+shift+t",
    "cmd+shift+t", "ctrl+shift+n", "cmd+shift+n", "ctrl+shift+w", "cmd+shift+w",
    "ctrl+tab", "ctrl+shift+tab", "cmd+tab", "cmd+shift+tab", "ctrl+pageup",
    "ctrl+pagedown", "cmd+pageup", "cmd+pagedown", "ctrl+l", "cmd+l", "alt+f4",
    "f11",
})  # fmt: skip
_warned_shortcuts: set[str] = set()


FORM_DOCS_INFO = """

For more information, refer to the
[documentation for forms](https://docs.streamlit.io/develop/api-reference/execution-flow/st.form).
"""


@_docs.extends(_docs.callback("on_click"))
def button(
    self: DeltaGenerator,
    label: str,
    key: str | int | None = None,
    help: str | None = None,
    on_click: Callable[..., Any] | None = None,
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    *,
    type: str = "secondary",
    icon: str | None = None,
    icon_position: str = "left",
    disabled: bool = False,
    use_container_width: bool | None = None,
    width: int | str = "content",
    shortcut: str | None = None,
    wrap: bool | None = None,
    size: str | None = None,
    focus: bool = False,
) -> bool:
    if use_container_width is not None:
        width = "stretch" if use_container_width else "content"
    _check_button_type(type, icon_position)
    return _button(
        self, label, key, help, False, on_click, args, kwargs,
        type=type, icon=icon, icon_position=icon_position, disabled=disabled,
        width=width, shortcut=shortcut, wrap=wrap, size=size, focus=focus,
    )  # fmt: skip


def _check_button_type(type: str, icon_position: str) -> None:
    if type not in ("primary", "secondary", "tertiary"):
        raise _invalid_value("type", ["'primary'", "'secondary'", "'tertiary'"])
    if icon_position not in ("left", "right"):
        raise _invalid_value("icon_position", ["'left'", "'right'"])


def _button(
    self: DeltaGenerator,
    label: str,
    key: str | int | None,
    help: str | None,
    is_form_submitter: bool,
    on_click: Callable[..., Any] | None,
    args: Sequence[Any] | None,
    kwargs: dict[str, Any] | None,
    *,
    type: str,
    icon: str | None,
    icon_position: str,
    disabled: bool,
    width: int | str,
    shortcut: str | None,
    wrap: bool | None,
    size: str | None = None,
    skip_validation: bool = False,
    focus: bool = False,
) -> bool:
    """A button, or the submit button of a form."""
    key = user_key(key)
    label = "" if label is None else str(label)
    # In a form, only submit buttons can have a callback.
    callback, _ = _callback(
        self, on_click, param_name="on_click", allowed_in_form=is_form_submitter
    )
    normalized_shortcut = None if shortcut is None else _normalize_shortcut(shortcut)
    size_number = _button_size(size)
    if key is not None and session_state().is_set_this_run(key):
        raise StreamlitValueAssignmentNotAllowedError(key)

    # Only submit buttons have a form ID.
    form_id = self._current_form_id() if is_form_submitter else ""
    widget_id = element_id(
        "form_submit_button" if is_form_submitter else "button",
        user_key=key,
        dg=self,
        key_as_main_identity=True,
        label=label,
        icon=icon,
        help=help,
        is_form_submitter=is_form_submitter,
        type=type,
        width=width,
        size=size,
        icon_position=icon_position,
        shortcut=normalized_shortcut,
    )
    if current() is not None:
        in_form = bool(self._current_form_id())
        if in_form and not is_form_submitter:
            raise StreamlitInvalidLayoutContextError(
                "`st.button()` can't be used in an `st.form()`. Use "
                "`st.form_submit_button()` instead to submit the form."
                f"{FORM_DOCS_INFO}"
            )
        if not in_form and is_form_submitter:
            raise StreamlitInvalidLayoutContextError(
                "`st.form_submit_button()` must be used inside an `st.form()`."
                f"{FORM_DOCS_INFO}"
            )
    clicked, _ = _register(
        widget_id,
        key,
        lambda ui: ui or False,
        "trigger_value",
        callback,
        args,
        kwargs,
        disabled,
        form_id=form_id,
        label=label,
        skip_validation=skip_validation,
    )
    save_for_app_testing(widget_id, clicked)
    _check_width(width, allow_content=True)
    delta = _blitnoi.button(
        widget_id,
        label,
        help=_help_text(help),
        is_form_submitter=is_form_submitter,
        form_id=form_id,
        button_type=type,
        disabled=disabled,
        icon=_icon(icon),
        icon_position=0 if icon_position == "left" else 1,
        shortcut=normalized_shortcut or "",
        wrap=wrap,
        width=width,
        size=size_number,
        skip_validation=bool(skip_validation),
    )
    self._enqueue(
        _focus.mark(delta, focus),
        agent_props=(
            _agent_spec.element(
                # st.button and st.form_submit_button share this proto.
                "form_submit_button" if is_form_submitter else "button",
                key=widget_id,
                action="trigger",
                label=label,
                help=_help_text(help) or None,
                icon=icon,
                type=type,
                disabled=disabled,
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    return cast("bool", clicked)


def _normalize_shortcut(shortcut: Any) -> str:
    """The shortcut as the browser expects it, such as "ctrl+shift+k"."""
    if not isinstance(shortcut, str):
        raise StreamlitInvalidParameterTypeError(
            "shortcut", type(shortcut).__name__, ["str"]
        )
    tokens = [token.strip() for token in shortcut.split("+") if token.strip()]
    if not tokens:
        raise StreamlitAPIException(
            "The `shortcut` must contain at least one key or modifier."
        )
    modifiers: list[str] = []
    key: str | None = None
    for token in tokens:
        lower = token.lower()
        if lower in _SHORTCUT_MODIFIERS:
            if _SHORTCUT_MODIFIERS[lower] not in modifiers:
                modifiers.append(_SHORTCUT_MODIFIERS[lower])
            continue
        if key is not None:
            raise StreamlitAPIException(
                "The `shortcut` may only specify a single non-modifier key."
            )
        if lower in _SHORTCUT_KEYS:
            key = _SHORTCUT_KEYS[lower]
        elif (len(lower) == 1 and lower.isalnum()) or (
            lower.startswith("f") and lower[1:].isdigit()
        ):
            key = lower
        else:
            raise StreamlitAPIException(
                "shortcut must include a single character or one of the supported "
                "keys (e.g. Enter, Space, Tab, Escape)."
            )
        if key in _RESERVED_SHORTCUT_KEYS:
            raise StreamlitAPIException(
                "The `shortcut` cannot use the keys 'C' or 'R', with or without "
                "modifiers."
            )
    if key is None:
        raise StreamlitAPIException(
            "The `shortcut` must include a non-modifier key such as 'K' or 'Ctrl+K'."
        )
    normalized = "+".join(
        [m for m in _SHORTCUT_MODIFIER_ORDER if m in modifiers] + [key]
    )
    if normalized in _BROWSER_SHORTCUTS and normalized not in _warned_shortcuts:
        _warned_shortcuts.add(normalized)
        _LOGGER.warning(
            "The shortcut %s is typically reserved by the browser or operating "
            "system and may never reach Streamlit. Consider choosing a "
            "different combination.",
            shortcut,
        )
    return normalized


@_docs.extends(_docs.callback("on_change"))
def checkbox(
    self: DeltaGenerator,
    label: str,
    value: bool = False,
    key: str | int | None = None,
    help: str | None = None,
    on_change: Callable[..., Any] | str | None = "rerun",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    *,
    disabled: bool = False,
    label_visibility: str = "visible",
    width: int | str = "content",
    wrap: bool | None = None,
    bind: str | None = None,
    persist_state: str | None = None,
    required: bool | str = False,
    validator: Callable[..., Any] | None = None,
    focus: bool = False,
) -> bool:
    return _checkbox(
        self, "checkbox", label, value, key, help, on_change, args, kwargs,
        disabled, label_visibility, width, wrap, bind, persist_state,
        required, validator, focus,
    )  # fmt: skip


@_docs.extends(_docs.callback("on_change"))
def toggle(
    self: DeltaGenerator,
    label: str,
    value: bool = False,
    key: str | int | None = None,
    help: str | None = None,
    on_change: Callable[..., Any] | str | None = "rerun",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    *,
    disabled: bool = False,
    label_visibility: str = "visible",
    width: int | str = "content",
    wrap: bool | None = None,
    bind: str | None = None,
    persist_state: str | None = None,
    required: bool | str = False,
    validator: Callable[..., Any] | None = None,
    focus: bool = False,
) -> bool:
    return _checkbox(
        self, "toggle", label, value, key, help, on_change, args, kwargs,
        disabled, label_visibility, width, wrap, bind, persist_state,
        required, validator, focus,
    )  # fmt: skip


def _checkbox(
    self: DeltaGenerator,
    element_type: str,
    label: str,
    value: bool,
    key: str | int | None,
    help: str | None,
    on_change: Callable[..., Any] | str | None,
    args: Sequence[Any] | None,
    kwargs: dict[str, Any] | None,
    disabled: bool,
    label_visibility: str,
    width: int | str,
    wrap: bool | None,
    bind: str | None = None,
    persist_state: str | None = None,
    required: bool | str = False,
    validator: Callable[..., Any] | None = None,
    focus: bool = False,
) -> bool:
    key = user_key(key)
    visibility = _label_visibility(label_visibility)
    callback, ignore_rerun = _callback(self, on_change, modes=True)
    required_message, rule = _form_rules.rules_of(self, required, validator)
    _check_width(width, allow_content=True)
    default = bool(value)

    widget_id = element_id(
        element_type,
        user_key=key,
        dg=self,
        key_as_main_identity=True,
        label=label,
        value=default,
        help=help,
        width=width,
    )
    checked, changed = _register(
        widget_id,
        key,
        lambda ui: bool(ui if ui is not None else default),
        "bool_value",
        callback,
        args,
        kwargs,
        disabled,
        bool,
        bind=bind,
        persist_state=persist_state,
        clearable=False,
        form_id=self._current_form_id(),
        required=required_message,
        validator=rule,
        label=str(label),
    )
    self._enqueue(
        _form_rules.marked(
            _blitnoi.checkbox(
                widget_id,
                _form_rules.shown_label(str(label), required_message, label_visibility),
                form_id=self._current_form_id(),
                default=default,
                help=_help_text(help),
                disabled=disabled,
                label_visibility=visibility,
                toggle=element_type == "toggle",
                wrap=wrap,
                width=width,
                set_value=changed,
                # Like the other widgets, the value only goes out when the server sets it.
                value=bool(checked) if changed else False,
                query_param_key=_query_param_key(bind, key),
                ignore_rerun=ignore_rerun,
            ),
            widget_id,
            required_message,
            focus=focus,
        ),
        agent_props=(
            _agent_spec.element(
                # st.checkbox and st.toggle share this proto.
                element_type,
                key=widget_id,
                action="value",
                value_schema=_agent_spec.BOOLEAN,
                label=label,
                help=_help_text(help) or None,
                disabled=disabled,
                label_visibility=label_visibility,
                on_change="ignore" if on_change == "ignore" else "rerun",
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    _form_rules.error_after(self, widget_id)
    return cast("bool", checked)


def _int_to_float(value: Any) -> Any:
    return float(value) if isinstance(value, numbers.Integral) else value


@_docs.extends(_docs.callback("on_change"))
def slider(
    self: DeltaGenerator,
    label: str,
    min_value: Any = None,
    max_value: Any = None,
    value: Any = None,
    step: Any = None,
    format: str | None = None,
    key: str | int | None = None,
    help: str | None = None,
    on_change: Callable[..., Any] | str | None = "rerun",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    *,
    disabled: bool = False,
    label_visibility: str = "visible",
    width: int | str = "stretch",
    bind: str | None = None,
    persist_state: str | None = None,
    validator: Callable[..., Any] | None = None,
    focus: bool = False,
) -> Any:
    key = user_key(key)
    visibility = _label_visibility(label_visibility)
    callback, ignore_rerun = _callback(self, on_change, modes=True)
    _check_width(width, allow_content=False)

    # The ID depends on the arguments as given, before defaults apply.
    widget_id = element_id(
        "slider",
        user_key=key,
        dg=self,
        key_as_main_identity=frozenset({"min_value", "max_value", "step"}),
        label=label,
        min_value=min_value,
        max_value=max_value,
        value=value,
        step=step,
        format=format,
        help=help,
        width=width,
    )

    if value is None:
        # One handle or two: the session state can tell, through the key.
        shown = session_state().filtered_value(key, _NO_VALUE)
        single = shown is _NO_VALUE or isinstance(shown, _SLIDER_TYPES)
        low: Any = min_value if min_value is not None else 0
        value = low if single else [low, max_value if max_value is not None else 100]
    single = isinstance(value, _SLIDER_TYPES)
    if not single and not (isinstance(value, (list, tuple)) and len(value) <= 2):
        if isinstance(value, (list, tuple)):
            raise _invalid_value(
                "value",
                ["int", "float", "date", "time", "datetime",
                 "a list containing up to two such values",
                 "a tuple containing up to two such values"],
            )  # fmt: skip
        raise StreamlitInvalidParameterTypeError(
            "value",
            type(value).__name__,
            ["int", "float", "date", "time", "datetime", "list", "tuple"],
        )
    values: list[Any] = [value] if single else list(value)
    # Mixing ints and floats makes a float slider, so an int default taken
    # from data (value=25) works with float bounds (max_value=60.0).
    value_and_bounds = [*values, min_value, max_value, step]
    # Only ints, or only floats, the usual case, skip the abstract types'
    # costly checks.
    kinds = {type(a) for a in value_and_bounds} - {type(None)}
    if not (kinds <= {int} or kinds <= {float}) and (
        all(a is None or isinstance(a, numbers.Real) for a in value_and_bounds)
        and any(
            isinstance(a, numbers.Real) and not isinstance(a, numbers.Integral)
            for a in value_and_bounds
        )
    ):
        values = [_int_to_float(v) for v in values]
        min_value = _int_to_float(min_value)
        max_value = _int_to_float(max_value)
        step = _int_to_float(step)
    if len({_slider_data_type(v) for v in values}) > 1:
        raise StreamlitInvalidParameterTypeError(
            "value",
            ", ".join(type(v).__name__ for v in values),
            ["list or tuple containing values of the same type"],
        )
    data_type = _slider_data_type(values[0]) if values else _INT

    # Dates default to a window around the value, times to the whole day.
    lowest: Any = time.min
    highest: Any = time.max
    if data_type == _TIME:
        lowest = time.min.replace(tzinfo=values[0].tzinfo)
        highest = time.max.replace(tzinfo=values[0].tzinfo)
    elif data_type in (_DATETIME, _DATE):
        lowest, highest = _window_around(values[0], timedelta(days=14))
    defaults: dict[Any, tuple[Any, Any, Any, str]] = {
        _INT: (0, 100, 1, "%d"),
        _FLOAT: (0.0, 1.0, 0.01, "%0.2f"),
        _DATETIME: (lowest, highest, timedelta(days=1), "YYYY-MM-DD"),
        _DATE: (lowest, highest, timedelta(days=1), "YYYY-MM-DD"),
        _TIME: (lowest, highest, timedelta(minutes=15), "HH:mm"),
    }
    default_min, default_max, default_step, default_format = defaults[data_type]
    if min_value is None:
        min_value = default_min
    if max_value is None:
        max_value = default_max
    if step is None:
        step = default_step
        # The span in absolute value, so that reversed date bounds still
        # get a step of one day when the range is a day or more.
        if data_type in (_DATETIME, _DATE) and abs(max_value - min_value) < timedelta(
            days=1
        ):
            step = timedelta(minutes=15)  # pylint: disable=redefined-variable-type
    if format is None:
        format = default_format  # noqa: A001 (Streamlit's parameter)

    if isinstance(step, timedelta):
        if step == timedelta(0):
            raise StreamlitValueError(
                "step", ["a timedelta"], detail="Zero is not allowed."
            )
    elif step == 0:
        raise StreamlitValueError("step", ["a number"], detail="Zero is not allowed.")

    bounds = (min_value, max_value, step)
    int_args = all(isinstance(a, numbers.Integral) for a in bounds)
    float_args = all(
        isinstance(a, numbers.Real) and not isinstance(a, numbers.Integral)
        for a in bounds
    )
    timelike_args = (
        data_type in _TIMELIKE
        and isinstance(step, timedelta)
        and type(min_value) is type(max_value)
    )
    if not int_args and not float_args and not timelike_args:
        raise StreamlitInvalidParameterTypeError(
            "value",
            f"min_value={type(min_value).__name__}, "
            f"max_value={type(max_value).__name__}, step={type(step).__name__}",
            ["matching numeric types", "matching date/time types"],
        )
    all_ints = data_type == _INT and int_args
    all_floats = data_type == _FLOAT and float_args
    if (
        not all_ints
        and not all_floats
        and not (data_type in _TIMELIKE and timelike_args)
    ):
        raise StreamlitInvalidParameterTypeError(
            "value",
            f"value={type(value).__name__}, "
            f"min_value={type(min_value).__name__}, "
            f"max_value={type(max_value).__name__}",
            ["value and arguments with matching types"],
        )

    # Make min <= value(s) <= max, widening the bounds as Streamlit does.
    # Bounds given the wrong way round are swapped.
    if min_value > max_value:
        min_value, max_value = max_value, min_value
    if len(values) == 1:
        min_value = min(values[0], min_value)
        max_value = max(values[0], max_value)
    elif len(values) == 2:
        start, end = values
        if start > end:
            start, end = end, start
            values = [start, end]
        min_value = min(start, min_value)
        max_value = max(end, max_value)
    else:
        values = [min_value, max_value]
    # The effective bounds and step in their own types, for the agent API:
    # below, dates and times become microseconds, the wire's format.
    described_bounds = (min_value, max_value, step)
    if all_ints or all_floats:
        _check_js_number(min_value, "`min_value`", integer=all_ints)
        _check_js_number(max_value, "`max_value`", integer=all_ints)

    # Dates and times become datetimes, then microseconds since the epoch.
    if data_type == _TIME:
        values = [_time_to_datetime(v) for v in values]
        min_value, max_value = (
            _time_to_datetime(min_value),
            _time_to_datetime(max_value),
        )
    elif data_type == _DATE:
        values = [_date_to_datetime(v) for v in values]
        min_value, max_value = (
            _date_to_datetime(min_value),
            _date_to_datetime(max_value),
        )
    if min_value == max_value:
        raise StreamlitInvalidMinMaxError(min_value, max_value)
    # The time zone, which the browser does not know, comes back on return.
    time_zone = values[0].tzinfo if data_type in (_TIME, _DATETIME) else None
    if data_type in _TIMELIKE:
        values = [_datetime_to_micros(v) for v in values]
        min_value, max_value = (
            _datetime_to_micros(min_value),
            _datetime_to_micros(max_value),
        )
        step = _delta_to_micros(step)
        for name, micros in (("`min_value`", min_value), ("`max_value`", max_value)):
            if abs(micros) > _MAX_SAFE_INTEGER:
                raise StreamlitJSNumberBoundsError(
                    f"{name} is too far from 1970 for Streamlit to represent exactly. "
                    f"Use a value between {_MIN_SAFE_DAY:%Y-%m-%d} and "
                    f"{_MAX_SAFE_DAY:%Y-%m-%d}."
                )
    low, high = float(min_value), float(max_value)  # ty: ignore[invalid-argument-type]

    def to_value(v: float) -> Any:
        """A value as the browser sends it, in the slider's data type."""
        if data_type == _INT:
            return int(v)
        if data_type == _DATETIME:
            return _micros_to_datetime(int(v), time_zone)
        if data_type == _DATE:
            return _micros_to_datetime(int(v), time_zone).date()
        if data_type == _TIME:
            moment = _micros_to_datetime(int(v), time_zone)
            return moment.time().replace(tzinfo=time_zone)
        return v

    def deserialize(ui: list[float] | None) -> Any:
        chosen = values
        if (
            ui is not None
            and len(ui) == (1 if single else 2)
            and all(math.isfinite(v) and low <= v <= high for v in ui)
        ):
            chosen = ui
        converted = [to_value(v) for v in chosen]
        return converted[0] if single else tuple(converted)

    required_message, rule = _form_rules.rules_of(self, False, validator)
    position, changed = _register(
        widget_id,
        key,
        deserialize,
        "double_array_value",
        callback,
        args,
        kwargs,
        disabled,
        lambda v: _serialize_slider(v, data_type),
        bind=bind,
        persist_state=persist_state,
        clearable=False,
        form_id=self._current_form_id(),
        required=required_message,
        validator=rule,
        label=str(label),
    )
    serialized: list[float] = []
    # Times and datetimes are reported without an offset, which the standard
    # `time` and `date-time` formats require.
    value_item = {
        _INT: _agent_spec.INTEGER,
        _FLOAT: _agent_spec.NUMBER,
        _DATE: _agent_spec.DATE,
    }.get(data_type, _agent_spec.STRING)
    if changed:
        serialized = _serialize_slider(position, data_type)
        for v in serialized:
            if v < low:
                raise StreamlitValueBelowMinError(to_value(v), to_value(low))
            if v > high:
                raise StreamlitValueAboveMaxError(to_value(v), to_value(high))
    self._enqueue(
        _form_rules.marked(
            _blitnoi.slider(
                widget_id,
                str(label),
                form_id=self._current_form_id(),
                format=format,
                data_type=data_type,
                default=[float(v) for v in values],
                min=low,
                max=high,
                step=float(step),  # ty: ignore[invalid-argument-type]
                help=_help_text(help),
                disabled=disabled,
                label_visibility=visibility,
                ignore_rerun=ignore_rerun,
                width=width,
                set_value=changed,
                value=serialized,
                query_param_key=_query_param_key(bind, key),
            ),
            widget_id,
            required_message,
            focus=focus,
        ),
        agent_props=(
            _agent_spec.element(
                "slider",
                key=widget_id,
                action="value",
                value_schema=value_item if single else _agent_spec.range_of(value_item),
                label=label,
                min_value=described_bounds[0],
                max_value=described_bounds[1],
                step=described_bounds[2],
                format=format,
                help=_help_text(help) or None,
                disabled=disabled,
                label_visibility=label_visibility,
                on_change="ignore" if on_change == "ignore" else "rerun",
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    _form_rules.error_after(self, widget_id)
    return position


def _slider_data_type(value: Any) -> int:
    if isinstance(value, numbers.Integral):
        return _INT
    if isinstance(value, numbers.Real):
        return _FLOAT
    return {datetime: _DATETIME, date: _DATE, time: _TIME}[type(value)]


def _serialize_slider(value: Any, data_type: int) -> list[float]:
    """A slider value as the browser takes it."""
    items = list(value) if isinstance(value, (list, tuple)) else [value]
    if data_type == _DATE:
        items = [_datetime_to_micros(_date_to_datetime(item)) for item in items]
    elif data_type == _TIME:
        items = [_datetime_to_micros(_time_to_datetime(item)) for item in items]
    elif data_type == _DATETIME:
        items = [_datetime_to_micros(item) for item in items]
    return [float(item) for item in items]


def _check_js_number(value: Any, name: str, *, integer: bool) -> None:
    """Refuses numbers the browser's JavaScript cannot hold."""
    if integer:
        if value < -_MAX_SAFE_INTEGER:
            raise StreamlitJSNumberBoundsError(
                f"{name} ({value}) must be >= -((1 << 53) - 1)"
            )
        if value > _MAX_SAFE_INTEGER:
            raise StreamlitJSNumberBoundsError(
                f"{name} ({value}) must be <= (1 << 53) - 1"
            )
    else:
        # Kept apart from the comparisons, which an Integral's type does not
        # declare.
        is_number = isinstance(value, (numbers.Integral, float))
        if not is_number:
            raise StreamlitJSNumberBoundsError(f"{name} ({value}) is not a float")
        if value < -_MAX_FLOAT:
            raise StreamlitJSNumberBoundsError(
                f"{name} ({value}) must be >= -1.797e+308"
            )
        if value > _MAX_FLOAT:
            raise StreamlitJSNumberBoundsError(
                f"{name} ({value}) must be <= 1.797e+308"
            )


def _window_around(anchor: date, window: timedelta) -> tuple[Any, Any]:
    """`anchor` -/+ `window`, within what the browser can represent, and never
    past `anchor` itself, so that an unrepresentable value gets reported."""
    floor: date
    ceiling: date
    if isinstance(anchor, datetime):
        floor = datetime.combine(_MIN_SAFE_DAY, time.min, tzinfo=anchor.tzinfo)
        ceiling = datetime.combine(_MAX_SAFE_DAY, time.max, tzinfo=anchor.tzinfo)
    else:
        floor, ceiling = _MIN_SAFE_DAY, _MAX_SAFE_DAY
    try:
        low = min(anchor, max(anchor - window, floor))
    except OverflowError:
        low = anchor
    try:
        high = max(anchor, min(anchor + window, ceiling))
    except OverflowError:
        high = anchor
    return low, high


def _time_to_datetime(value: time) -> datetime:
    # Streamlit's arbitrary date, well after the epoch; the value drops it.
    return datetime.combine(date(2000, 1, 1), value)


def _date_to_datetime(value: date) -> datetime:
    return datetime.combine(value, time())


def _delta_to_micros(delta: timedelta) -> int:
    return delta.microseconds + delta.seconds * 1_000_000 + delta.days * 86_400_000_000


def _datetime_to_micros(value: datetime) -> int:
    # The browser knows no time zones: it gets the wall-clock time, as UTC.
    return _delta_to_micros(value.replace(tzinfo=UTC) - _UTC_EPOCH)


def _micros_to_datetime(micros: int, time_zone: tzinfo | None) -> datetime:
    return (_UTC_EPOCH + timedelta(microseconds=micros)).replace(tzinfo=time_zone)


def _streamlit_required(command: str, required: Any) -> bool:
    """Streamlit's `required`, a bool (since 1.65 on text_input and
    number_input, 1.67 on text_area, selectbox and the date and time inputs);
    Blitnoï's message form, which came first, is gone from these widgets
    (docs/specs/speci_issue_7165.md)."""
    if isinstance(required, str):
        raise StreamlitAPIException(
            f"`required` takes True or False on st.{command}, which Streamlit "
            "checks in the browser. For a message of your own, "
            "pass a `validator` that returns it.",
            error_id="required-message-not-supported",
        )
    return bool(required)


@_docs.extends(_docs.callback("on_change"))
def text_input(
    self: DeltaGenerator,
    label: str,
    value: str | None = "",
    max_chars: int | None = None,
    key: str | int | None = None,
    type: str = "default",
    help: str | None = None,
    autocomplete: str | None = None,
    on_change: Callable[..., Any] | str | None = "rerun",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    *,
    placeholder: str | None = None,
    disabled: bool = False,
    required: bool = False,
    label_visibility: str = "visible",
    icon: str | None = None,
    validate: Any = None,
    live: str | bool = False,
    width: int | str = "stretch",
    bind: str | None = None,
    persist_state: str | None = None,
    validator: Callable[..., Any] | None = None,
    focus: bool = False,
) -> str | None:
    key = user_key(key)
    required = _streamlit_required("text_input", required)
    callback, ignore_rerun = _callback(self, on_change, modes=True)
    live_debounce_ms = _text_input_live(live)
    if type not in _TEXT_INPUT_TYPES:
        raise _invalid_value("type", [repr(t) for t in _TEXT_INPUT_TYPES])
    visibility = _label_visibility(label_visibility)
    _check_width(width, allow_content=False)
    value = str(value) if value is not None else None

    # The ID depends on the arguments as given, before the type's defaults;
    # only a validation regex takes part, never its message.
    identity_regex, _ = _text_validation(validate)
    widget_id = element_id(
        "text_input",
        user_key=key,
        dg=self,
        key_as_main_identity=frozenset({"max_chars", "validate"}),
        label=label,
        value=value,
        max_chars=max_chars,
        type=type,
        help=help,
        autocomplete=autocomplete,
        placeholder=str(placeholder),
        icon=icon,
        width=width,
        # Normalized milliseconds, so that `True` and "250ms" share an ID.
        live=live_debounce_ms,
        validate=identity_regex,
        required=required,
    )
    if _cleared(key):
        value = None
    input_type, type_icon, type_placeholder, type_validate, type_autocomplete = (
        _TEXT_INPUT_TYPES[type]
    )
    # What is not given comes from the type; "" turns a feature off.
    if icon is None:
        icon = type_icon
    if autocomplete is None:
        autocomplete = type_autocomplete
    validate_regex, validate_message = _text_validation(
        type_validate if validate is None else validate
    )

    # Streamlit's `required` is checked in the browser; a validator, on the
    # server.
    _, rule = _form_rules.rules_of(self, validator=validator)
    text, changed = _register(
        widget_id,
        key,
        _text_deserializer(value, max_chars),
        "string_value",
        callback,
        args,
        kwargs,
        disabled,
        lambda v: v,
        bind=bind,
        persist_state=persist_state,
        clearable=True,
        form_id=self._current_form_id(),
        validator=rule,
        label=str(label),
    )
    if placeholder is None:
        placeholder = type_placeholder
    self._enqueue(
        _form_rules.marked(
            _blitnoi.text_input(
                widget_id,
                str(label),
                form_id=self._current_form_id(),
                default=value,
                input_type=input_type,
                max_chars=max_chars or 0,
                help=_help_text(help),
                autocomplete=autocomplete,
                placeholder=str(placeholder) if placeholder is not None else "",
                disabled=disabled,
                label_visibility=visibility,
                icon=_icon(icon),
                validate_regex=validate_regex,
                validate_message=validate_message,
                ignore_rerun=ignore_rerun,
                live_debounce_ms=live_debounce_ms,
                width=width,
                set_value=changed,
                value=str(text) if changed and text is not None else None,
                query_param_key=_query_param_key(bind, key),
                required=required,
            ),
            widget_id,
            None,
            focus=focus,
        ),
        agent_props=(
            _agent_spec.element(
                "text_input",
                key=widget_id,
                action="value",
                value_schema=_agent_spec.STRING,
                label=label,
                max_chars=max_chars,
                type=type,
                help=_help_text(help) or None,
                placeholder=placeholder,
                icon=icon,
                disabled=disabled,
                # `required` and `validate` are checked by the browser, not by
                # the agent API; `live` only times the browser's commits.
                required=required,
                validate=(
                    [validate_regex, validate_message]
                    if validate_message
                    else validate_regex
                )
                or None,
                autocomplete=autocomplete,
                label_visibility=label_visibility,
                on_change="ignore" if on_change == "ignore" else "rerun",
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    _form_rules.error_after(self, widget_id)
    return cast("str | None", text)


# The pause `live=True` asks for, and the longest one `live` accepts: a
# minute, so that a typo such as "60m" cannot schedule a multi-day debounce.
_DEFAULT_LIVE_DEBOUNCE_MS = 250
_MAX_LIVE_DEBOUNCE_MS = 60_000


def _text_input_live(live: Any) -> int | None:
    """A text_input's `live` as a debounce in milliseconds, or None when it is
    off, which leaves the proto field unset. 0 commits on every change."""
    if live is False:
        return None
    if live is True:
        return _DEFAULT_LIVE_DEBOUNCE_MS
    # bool is an int, so True and False are out of the way by now.
    if isinstance(live, (int, float, timedelta)):
        raise StreamlitInvalidParameterTypeError(
            "live",
            type(live).__name__,
            ["bool", "str"],
            detail=(
                "A number or `datetime.timedelta` is not accepted. "
                "Use `True` for a 250ms pause, or a duration string like "
                "`'300ms'` or `'0.5s'`. `live=300` is not milliseconds "
                "(and `live=0.3` is not seconds); duration units must be "
                "explicit."
            ),
        )
    if not isinstance(live, str):
        raise StreamlitInvalidParameterTypeError(
            "live", type(live).__name__, ["bool", "str"]
        )
    seconds = time_to_seconds(live)
    debounce_ms = round(seconds * 1000.0)
    # Only a zero-length duration commits on every change: a positive
    # sub-millisecond one would otherwise round to the most expensive mode.
    if seconds > 0 and debounce_ms == 0:
        debounce_ms = 1
    # `seconds < 0`, so that a sub-millisecond negative does not round to 0.
    if seconds < 0 or debounce_ms > _MAX_LIVE_DEBOUNCE_MS:
        raise StreamlitValueOutOfRangeError(
            "live",
            live,
            "0ms",
            "1m",
            detail=(
                "Use `True` for the 250ms default, `'0ms'` to commit on every "
                "change, or a duration string up to `'1m'`."
            ),
        )
    return debounce_ms


def _text_validation(validate: Any) -> tuple[str | None, str | None]:
    """The regex and message of a text_input's `validate`, which the browser applies."""
    if validate is None:
        return None, None
    if isinstance(validate, str):
        return validate, None
    if isinstance(validate, tuple):
        if len(validate) == 2 and all(isinstance(item, str) for item in validate):
            return validate
        raise StreamlitValueError(
            "validate", ["a regex string", "a (regex, message) tuple of strings"]
        )
    raise StreamlitInvalidParameterTypeError(
        "validate", type(validate).__name__, ["None", "str", "tuple"]
    )


@_docs.extends(_docs.callback("on_change"))
def text_area(
    self: DeltaGenerator,
    label: str,
    value: str | None = "",
    height: int | str | None = None,
    max_chars: int | None = None,
    key: str | int | None = None,
    help: str | None = None,
    on_change: Callable[..., Any] | str | None = "rerun",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    *,
    placeholder: str | None = None,
    disabled: bool = False,
    required: bool = False,
    label_visibility: str = "visible",
    width: int | str = "stretch",
    bind: str | None = None,
    persist_state: str | None = None,
    validator: Callable[..., Any] | None = None,
    focus: bool = False,
) -> str | None:
    key = user_key(key)
    required = _streamlit_required("text_area", required)
    callback, ignore_rerun = _callback(self, on_change, modes=True)
    visibility = _label_visibility(label_visibility)
    _check_width(width, allow_content=False)
    if height is not None:
        _check_height(height, allow_content=True)
    value = str(value) if value is not None else None

    widget_id = element_id(
        "text_area",
        user_key=key,
        dg=self,
        key_as_main_identity=frozenset({"max_chars"}),
        label=label,
        value=value,
        height=height,
        max_chars=max_chars,
        help=help,
        placeholder=str(placeholder),
        width=width,
        required=required,
    )
    if _cleared(key):
        value = None

    # Streamlit's `required` is checked in the browser; a validator, on the
    # server.
    _, rule = _form_rules.rules_of(self, validator=validator)
    text, changed = _register(
        widget_id,
        key,
        _text_deserializer(value, max_chars),
        "string_value",
        callback,
        args,
        kwargs,
        disabled,
        lambda v: v,
        bind=bind,
        persist_state=persist_state,
        clearable=True,
        form_id=self._current_form_id(),
        validator=rule,
        label=str(label),
    )
    if height is None:
        collapsed = label_visibility == "collapsed"
        height = _TEXT_AREA_HEIGHT_COLLAPSED if collapsed else _TEXT_AREA_HEIGHT
    self._enqueue(
        _form_rules.marked(
            _blitnoi.text_area(
                widget_id,
                str(label),
                form_id=self._current_form_id(),
                default=value,
                max_chars=max_chars or 0,
                help=_help_text(help),
                placeholder=str(placeholder) if placeholder is not None else "",
                disabled=disabled,
                label_visibility=visibility,
                height=height,
                width=width,
                set_value=changed,
                value=str(text) if changed and text is not None else None,
                query_param_key=_query_param_key(bind, key),
                ignore_rerun=ignore_rerun,
                required=required,
            ),
            widget_id,
            None,
            focus=focus,
        ),
        agent_props=(
            _agent_spec.element(
                "text_area",
                key=widget_id,
                action="value",
                value_schema=_agent_spec.STRING,
                label=label,
                max_chars=max_chars,
                help=_help_text(help) or None,
                placeholder=placeholder,
                disabled=disabled,
                # Checked by the browser, not by the agent API.
                required=required,
                label_visibility=label_visibility,
                on_change="ignore" if on_change == "ignore" else "rerun",
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    _form_rules.error_after(self, widget_id)
    return cast("str | None", text)


@_docs.extends(_docs.callback("on_change"))
def number_input(
    self: DeltaGenerator,
    label: str,
    min_value: float | None = None,
    max_value: float | None = None,
    value: float | str | None = "min",
    step: float | None = None,
    format: str | None = None,
    key: str | int | None = None,
    help: str | None = None,
    on_change: Callable[..., Any] | str | None = "rerun",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    *,
    placeholder: str | None = None,
    disabled: bool = False,
    required: bool = False,
    label_visibility: str = "visible",
    icon: str | None = None,
    width: int | str = "stretch",
    bind: str | None = None,
    persist_state: str | None = None,
    validator: Callable[..., Any] | None = None,
    focus: bool = False,
) -> int | float | None:
    key = user_key(key)
    required = _streamlit_required("number_input", required)
    callback, ignore_rerun = _callback(self, on_change, modes=True)
    visibility = _label_visibility(label_visibility)
    _check_width(width, allow_content=False)

    widget_id = element_id(
        "number_input",
        user_key=key,
        dg=self,
        key_as_main_identity=True,
        label=label,
        min_value=min_value,
        max_value=max_value,
        value=value,
        step=step,
        format=format,
        help=help,
        placeholder=None if placeholder is None else str(placeholder),
        icon=icon,
        width=width,
        required=required,
    )

    arguments = [min_value, max_value, value, step]
    all_int_args = all(
        isinstance(a, (numbers.Integral, type(None), str)) for a in arguments
    )
    all_float_args = all(isinstance(a, (float, type(None), str)) for a in arguments)
    if not all_int_args and not all_float_args:
        raise StreamlitMixedNumericTypesError(value, min_value, max_value, step)
    if _cleared(key):
        value = None
    if value == "min":
        if min_value is not None:
            value = min_value
        elif all_int_args and all_float_args:
            value = 0.0  # Without any number, the type is float.
        elif all_int_args:
            value = 0
        else:
            value = 0.0
    # "min" is replaced above: the value is a number, or None.
    value = cast("float | None", value)

    int_value = isinstance(value, numbers.Integral)
    if value is None:
        int_value = all_int_args and not all_float_args
    number_format = ("%d" if int_value else "%0.2f") if format is None else format
    if step is None:
        step = 1 if int_value else 0.01
    try:
        float(number_format % 2)
    except (TypeError, ValueError):
        raise StreamlitInvalidNumberFormatError(number_format) from None
    all_ints = int_value and all_int_args
    if min_value is not None and max_value is not None and min_value > max_value:
        raise StreamlitInvalidMinMaxError(min_value, max_value)
    if min_value is not None and value is not None and min_value > value:
        raise StreamlitValueBelowMinError(value, min_value)
    if max_value is not None and value is not None and max_value < value:
        raise StreamlitValueAboveMaxError(value, max_value)
    has_min, has_max = min_value is not None, max_value is not None
    for name, argument in (
        ("`min_value`", min_value),
        ("`max_value`", max_value),
        ("`step`", step),
        ("`value`", value),
    ):
        if argument is not None:
            _check_js_number(
                int(argument) if all_ints else argument, name, integer=all_ints
            )
    limit = _MAX_SAFE_INTEGER if all_ints else _MAX_FLOAT
    low = min_value if min_value is not None else -limit
    high = max_value if max_value is not None else limit
    data_type = 0 if all_ints else 1
    default = value

    def deserialize(ui: float | None) -> int | float | None:
        number = ui if ui is not None else default
        if number is not None:
            if data_type == 0:
                number = int(number)
            if (
                data_type == 1 and not math.isfinite(number)
            ) or not low <= number <= high:
                return default
        return number

    # Streamlit's `required` is checked in the browser; a validator, on the
    # server.
    _, rule = _form_rules.rules_of(self, validator=validator)
    number, changed = _register(
        widget_id,
        key,
        deserialize,
        "double_value",
        callback,
        args,
        kwargs,
        disabled,
        lambda v: v,
        bind=bind,
        persist_state=persist_state,
        clearable=default is None,
        form_id=self._current_form_id(),
        validator=rule,
        label=str(label),
    )
    # As in Streamlit, a value kept from a run with other bounds goes back to
    # the default when it is out of the new ones, and the browser gets it.
    if number is not None and (
        (has_min and number < min_value) or (has_max and number > max_value)
    ):
        number = default
        if key is not None:
            session_state().reset_state_value(key, number)
        changed = True
    self._enqueue(
        _form_rules.marked(
            _blitnoi.number_input(
                widget_id,
                str(label),
                form_id=self._current_form_id(),
                format=number_format,
                has_min=has_min,
                has_max=has_max,
                data_type=data_type,
                default=None if default is None else float(default),
                step=float(step),
                min=float(low),
                max=float(high),
                help=_help_text(help),
                disabled=disabled,
                label_visibility=visibility,
                placeholder="" if placeholder is None else str(placeholder),
                icon=_icon(icon),
                ignore_rerun=ignore_rerun,
                width=width,
                set_value=changed,
                value=float(number) if changed and number is not None else None,
                query_param_key=_query_param_key(bind, key),
                required=required,
            ),
            widget_id,
            None,
            focus=focus,
        ),
        agent_props=(
            _agent_spec.element(
                "number_input",
                key=widget_id,
                action="value",
                # No initial number, and not required: a later value can be
                # cleared.
                clearable=default is None and not required,
                value_schema=_agent_spec.INTEGER
                if data_type == 0
                else _agent_spec.NUMBER,
                label=label,
                # The authored bounds, absent when the author set none.
                min_value=min_value if has_min else None,
                max_value=max_value if has_max else None,
                step=step,
                format=number_format,
                help=_help_text(help) or None,
                placeholder=placeholder,
                icon=icon,
                disabled=disabled,
                # Checked by the browser, not by the agent API.
                required=required,
                label_visibility=label_visibility,
                on_change="ignore" if on_change == "ignore" else "rerun",
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    _form_rules.error_after(self, widget_id)
    return cast("int | float | None", number)


@_docs.extends(_docs.callback("on_change"))
def selectbox(
    self: DeltaGenerator,
    label: str,
    options: Any,
    index: int | None = 0,
    format_func: Callable[[Any], str] = str,
    key: str | int | None = None,
    help: str | None = None,
    on_change: Callable[..., Any] | str | None = "rerun",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    *,
    placeholder: str | None = None,
    disabled: bool = False,
    required: bool = False,
    label_visibility: str = "visible",
    icon: str | None = None,
    accept_new_options: bool = False,
    filter_mode: str | None = "fuzzy",
    width: int | str = "stretch",
    bind: str | None = None,
    persist_state: str | None = None,
    validator: Callable[..., Any] | None = None,
    focus: bool = False,
) -> Any:
    key = user_key(key)
    required = _streamlit_required("selectbox", required)
    callback, ignore_rerun = _callback(self, on_change, modes=True)
    visibility = _label_visibility(label_visibility)
    _check_width(width, allow_content=False)
    _check_filter_mode(filter_mode, accept_new_options)
    opt = _options(options)
    _check_index(index, opt)
    formatted, to_index = _mappings(opt, format_func)

    widget_id = element_id(
        "selectbox",
        user_key=key,
        dg=self,
        key_as_main_identity=frozenset({"accept_new_options"}),
        label=label,
        options=formatted,
        index=index,
        help=help,
        placeholder=" " if placeholder == "" else placeholder,
        accept_new_options=accept_new_options,
        filter_mode=filter_mode,
        width=width,
        required=required,
        icon=icon,
    )
    if _cleared(key):
        index = None
    plain_strings = format_func is str and all(type(item) is str for item in opt)
    default_choice = opt[index] if index is not None and opt else None
    if plain_strings:

        def deserialize(ui: str | None) -> Any:
            return default_choice if ui is None else ui

    else:

        def deserialize(ui: str | None) -> Any:
            if ui is None:
                return default_choice
            position = to_index.get(ui)
            return opt[position] if position is not None else ui

    # Streamlit's `required` is checked in the browser; a validator, on the
    # server.
    _, rule = _form_rules.rules_of(self, validator=validator)
    choice, changed = _register(
        widget_id,
        key,
        deserialize,
        "string_value",
        callback,
        args,
        kwargs,
        disabled,
        str
        if plain_strings
        else lambda v: None if v is None else _format_option(format_func, v),
        bind=bind,
        persist_state=persist_state,
        formatted_options=formatted
        if bind == "query-params" and not accept_new_options
        else None,
        clearable=index is None,
        form_id=self._current_form_id(),
        validator=rule,
        label=str(label),
        authored_options=tuple(opt),
    )
    save_for_app_testing(widget_id, format_func)
    choice = _coerce_enum(choice, options, opt)
    if not accept_new_options:
        choice, reset = _resolve_against_options(
            choice,
            opt,
            to_index,
            index,
            key,
            format_func,
            session_state().incoming_string(widget_id),
        )
        changed = changed or reset
    # Streamlit's own placeholder, translated (docs/specs/speci_issue_1353.md).
    shown_placeholder, shown_disabled = _i18n.select_placeholder(
        " " if placeholder == "" else (placeholder or ""),
        disabled,
        options=len(formatted),
        accept_new=accept_new_options,
        multiple=False,
    )
    self._enqueue(
        _form_rules.marked(
            _blitnoi.selectbox(
                widget_id,
                str(label),
                form_id=self._current_form_id(),
                default=index,
                options=formatted,
                help=_help_text(help),
                placeholder=shown_placeholder,
                disabled=shown_disabled,
                label_visibility=visibility,
                accept_new_options=accept_new_options,
                filter_mode=_FILTER_MODES[filter_mode],
                ignore_rerun=ignore_rerun,
                width=width,
                set_value=changed,
                raw_value=_format_option(format_func, choice) if changed else None,
                query_param_key=_query_param_key(bind, key),
                required=required,
                icon=_icon(icon),
            ),
            widget_id,
            None,
            focus=focus,
        ),
        agent_props=(
            _agent_spec.element(
                "selectbox",
                key=widget_id,
                action="value",
                value_schema=_agent_spec.STRING,
                # No initial selection, and not required: a later choice can be
                # cleared back to the placeholder.
                clearable=index is None and not required,
                label=label,
                # The formatted options: the strings a client sends back.
                options=formatted,
                help=_help_text(help) or None,
                # Report what the author passed, not the wire's single space.
                placeholder=placeholder if placeholder != " " else "",
                icon=_icon(icon) or None,
                disabled=disabled,
                required=required,
                label_visibility=label_visibility,
                accept_new_options=accept_new_options,
                filter_mode=filter_mode,
                on_change="ignore" if on_change == "ignore" else "rerun",
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    _form_rules.error_after(self, widget_id)
    return choice


@_docs.extends(_docs.callback("on_change"))
def radio(
    self: DeltaGenerator,
    label: str,
    options: Any,
    index: int | None = 0,
    format_func: Callable[[Any], str] = str,
    key: str | int | None = None,
    help: str | None = None,
    on_change: Callable[..., Any] | str | None = "rerun",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    *,
    disabled: bool = False,
    horizontal: bool = False,
    captions: Sequence[str] | None = None,
    label_visibility: str = "visible",
    width: int | str = "content",
    bind: str | None = None,
    persist_state: str | None = None,
    required: bool | str = False,
    validator: Callable[..., Any] | None = None,
    focus: bool = False,
) -> Any:
    key = user_key(key)
    callback, ignore_rerun = _callback(self, on_change, modes=True)
    visibility = _label_visibility(label_visibility)
    _check_width(width, allow_content=True)
    opt = _options(options)
    formatted, to_index = _mappings(opt, format_func)

    widget_id = element_id(
        "radio",
        user_key=key,
        dg=self,
        key_as_main_identity=True,
        label=label,
        options=formatted,
        index=index,
        help=help,
        horizontal=horizontal,
        captions=captions,
        width=width,
    )
    # Unlike selectbox, radio checks its index after computing its ID.
    _check_index(index, opt)
    # Never truth-tested: a Series or an array has no truth value.
    for caption in () if captions is None else captions:
        if caption is not None and not isinstance(caption, str):
            raise StreamlitInvalidParameterTypeError(
                "captions", type(caption).__name__, ["str", "None"]
            )
    if _cleared(key):
        index = None
    has_options = bool(opt)
    plain_strings = (
        has_options and format_func is str and all(type(item) is str for item in opt)
    )
    default_choice = opt[index] if index is not None and has_options else None
    if plain_strings:

        def deserialize(ui: str | None) -> Any:
            return default_choice if ui is None else ui

    else:

        def deserialize(ui: str | None) -> Any:
            if not opt:
                return None
            if ui is None:
                return default_choice
            position = to_index.get(ui)
            return opt[position] if position is not None else ui

    required_message, rule = _form_rules.rules_of(self, required, validator)
    choice, changed = _register(
        widget_id,
        key,
        deserialize,
        "string_value",
        callback,
        args,
        kwargs,
        disabled,
        (lambda v: None if v is None else str(v))
        if plain_strings
        else (
            lambda v: (
                None if v is None or not has_options else _format_option(format_func, v)
            )
        ),
        bind=bind,
        persist_state=persist_state,
        formatted_options=formatted if bind == "query-params" else None,
        clearable=index is None,
        form_id=self._current_form_id(),
        required=required_message,
        validator=rule,
        label=str(label),
    )
    save_for_app_testing(widget_id, format_func)
    choice = _coerce_enum(choice, options, opt)
    choice, reset = _resolve_against_options(
        choice, opt, to_index, index, key, format_func
    )
    changed = changed or reset
    self._enqueue(
        _form_rules.marked(
            _blitnoi.radio(
                widget_id,
                _form_rules.shown_label(str(label), required_message, label_visibility),
                form_id=self._current_form_id(),
                default=index,
                options=formatted,
                help=_help_text(help),
                disabled=disabled,
                horizontal=horizontal,
                label_visibility=visibility,
                captions=[
                    caption or "" for caption in (() if captions is None else captions)
                ],
                width=width,
                set_value=changed,
                raw_value=_format_option(format_func, choice)
                if changed and opt
                else None,
                query_param_key=_query_param_key(bind, key),
                ignore_rerun=ignore_rerun,
            ),
            widget_id,
            required_message,
            focus=focus,
        ),
        agent_props=(
            _agent_spec.element(
                "radio",
                key=widget_id,
                action="value",
                value_schema=_agent_spec.STRING,
                label=label,
                # The formatted options a client must send back.
                options=formatted,
                # The captions as the browser receives them, copied only while
                # recording. Never truth-tested: an array has no truth value.
                captions=(
                    [caption or "" for caption in captions]
                    if captions is not None
                    else None
                )
                if _agent_spec.is_recording()
                else None,
                help=_help_text(help) or None,
                disabled=disabled,
                label_visibility=label_visibility,
                on_change="ignore" if on_change == "ignore" else "rerun",
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    _form_rules.error_after(self, widget_id)
    return choice


@_docs.extends(_docs.callback("on_change"))
def multiselect(
    self: DeltaGenerator,
    label: str,
    options: Any,
    default: Any = None,
    format_func: Callable[[Any], str] = str,
    key: str | int | None = None,
    help: str | None = None,
    on_change: Callable[..., Any] | str | None = "rerun",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    *,
    max_selections: int | None = None,
    placeholder: str | None = None,
    disabled: bool = False,
    label_visibility: str = "visible",
    accept_new_options: bool = False,
    filter_mode: str | None = "fuzzy",
    select_all: bool | int = 1000,
    width: int | str = "stretch",
    wrap: bool | None = None,
    bind: str | None = None,
    persist_state: str | None = None,
    required: bool | str = False,
    validator: Callable[..., Any] | None = None,
    focus: bool = False,
) -> list[Any]:
    key = user_key(key)
    callback, ignore_rerun = _callback(self, on_change, modes=True)
    visibility = _label_visibility(label_visibility)
    _check_width(width, allow_content=False)
    _check_filter_mode(filter_mode, accept_new_options)
    if max_selections is not None and (
        isinstance(max_selections, bool)
        or not isinstance(max_selections, numbers.Integral)
        or max_selections < 1
    ):
        raise StreamlitValueError(
            "max_selections",
            ["a positive integer"],
            detail="To disable `st.multiselect`, use `disabled=True`."
            if isinstance(max_selections, numbers.Integral) and max_selections == 0
            else None,
        )
    select_all_code = _select_all(select_all)
    opt = _options(options)
    formatted, to_index = _mappings(opt, format_func)
    default_indices = _default_indices(opt, default)

    widget_id = element_id(
        "multiselect",
        user_key=key,
        dg=self,
        key_as_main_identity=frozenset({"max_selections", "accept_new_options"}),
        label=label,
        options=formatted,
        default=default_indices,
        help=help,
        max_selections=max_selections,
        placeholder=placeholder,
        accept_new_options=accept_new_options,
        filter_mode=filter_mode,
        select_all=select_all_code,
        width=width,
    )

    # Multiselect resolves equal labels to their first option, unlike the
    # last-wins mapping other selection widgets use. Reuse the mapping in
    # place, so duplicate labels need neither repeated scans nor another
    # dictionary retained by the session.
    if len(to_index) != len(formatted):
        for index in range(len(formatted) - 1, -1, -1):
            to_index[formatted[index]] = index

    plain_strings = format_func is str and all(type(item) is str for item in opt)
    default_values = tuple(opt[i] for i in default_indices)
    if plain_strings:

        def deserialize(ui: list[str] | None) -> list[Any]:
            return list(default_values) if ui is None else list(ui)

    else:

        def deserialize(ui: list[str] | None) -> list[Any]:
            if ui is None:
                return list(default_values)
            chosen = []
            for item in ui:
                index = to_index.get(item)
                chosen.append(item if index is None else opt[index])
            return chosen

    required_message, rule = _form_rules.rules_of(self, required, validator)
    chosen, changed = _register(
        widget_id,
        key,
        deserialize,
        "string_array_value",
        callback,
        args,
        kwargs,
        disabled,
        (lambda v: [str(item) for item in _options(v)])
        if plain_strings
        else (lambda v: [_format_item(format_func, item) for item in _options(v)]),
        bind=bind,
        persist_state=persist_state,
        formatted_options=formatted
        if bind == "query-params" and not accept_new_options
        else None,
        clearable=True,
        max_array_length=max_selections,
        form_id=self._current_form_id(),
        required=required_message,
        validator=rule,
        label=str(label),
        authored_options=tuple(opt),
    )
    save_for_app_testing(widget_id, format_func)
    chosen = _coerce_enum_sequence(chosen, options, opt)
    if not accept_new_options:
        valid = [v for v in chosen if _format_item(format_func, v) in to_index]
        if len(valid) != len(chosen):
            chosen, changed = valid, True
            if key is not None:
                session_state().reset_state_value(key, valid)
    if max_selections is not None and len(chosen) > max_selections:
        raise StreamlitSelectionCountExceedsMaxError(len(chosen), max_selections)
    # Streamlit's own placeholder, translated (docs/specs/speci_issue_1353.md).
    shown_placeholder, shown_disabled = _i18n.select_placeholder(
        "" if placeholder is None else str(placeholder),
        disabled,
        options=len(formatted),
        accept_new=accept_new_options,
        multiple=True,
    )
    self._enqueue(
        _form_rules.marked(
            _blitnoi.multiselect(
                widget_id,
                _form_rules.shown_label(str(label), required_message, label_visibility),
                form_id=self._current_form_id(),
                default=default_indices,
                options=formatted,
                help=_help_text(help),
                disabled=shown_disabled,
                label_visibility=visibility,
                max_selections=max_selections or 0,
                placeholder=shown_placeholder,
                accept_new_options=accept_new_options,
                filter_mode=_FILTER_MODES[filter_mode],
                select_all=select_all_code,
                wrap=wrap,
                width=width,
                set_value=changed,
                raw_values=[_format_option(format_func, v) for v in chosen]
                if changed
                else [],
                query_param_key=_query_param_key(bind, key),
                ignore_rerun=ignore_rerun,
            ),
            widget_id,
            required_message,
            focus=focus,
        ),
        agent_props=(
            _agent_spec.element(
                "multiselect",
                key=widget_id,
                action="value",
                value_schema=_agent_spec.list_of(_agent_spec.STRING),
                label=label,
                # The formatted options a client must send back.
                options=formatted,
                help=_help_text(help) or None,
                placeholder=placeholder,
                max_selections=max_selections,
                accept_new_options=accept_new_options,
                filter_mode=filter_mode,
                disabled=disabled,
                label_visibility=label_visibility,
                on_change="ignore" if on_change == "ignore" else "rerun",
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    _form_rules.error_after(self, widget_id)
    return cast("list[Any]", chosen)


def save_for_app_testing(widget_id: str, value: Any) -> None:
    """Keeps what AppTest needs to drive a widget, in its runs, as
    Streamlit's `save_for_app_testing` does: format functions, and the
    values of widgets that reset after each run."""
    if current() is None or not _config.get_option("global.appTest"):
        return
    state = session_state()
    try:
        state[TESTING_KEY][widget_id] = value
    except KeyError:
        state[TESTING_KEY] = {widget_id: value}


def _register(
    widget_id: str,
    key: str | None,
    deserializer: Callable[[Any], Any],
    value_type: str,
    callback: Callable[..., Any] | None,
    args: Sequence[Any] | None,
    kwargs: dict[str, Any] | None,
    disabled: bool,
    serializer: Callable[[Any], Any] | None = None,
    *,
    bind: str | None = None,
    persist_state: str | None = None,
    formatted_options: list[str] | None = None,
    clearable: bool | None = None,
    max_array_length: int | None = None,
    allow_url_duplicates: bool = False,
    callbacks: dict[str, Callable[..., Any]] | None = None,
    presenter: Callable[[Any, Any], Any] | None = None,
    form_id: str = "",
    required: str | None = None,
    validator: Callable[..., Any] | None = None,
    label: str = "",
    skip_validation: bool = False,
    authored_options: Sequence[Any] | None = None,
) -> tuple[Any, bool]:
    """Returns the widget's value, and whether the browser must be sent it.

    With `bind="query-params"`, the value follows the query parameter named
    after the key; with `persist_state`, it stays while the widget is not
    shown, for the session or its page.
    """
    if bind is not None and bind != "query-params":
        raise StreamlitValueError("bind", ["'query-params'", "None"])
    if bind == "query-params":
        if key is None:
            raise StreamlitMissingRequiredParameterError(
                "key",
                detail="When using bind='query-params', the widget must have a "
                "unique 'key' parameter specified. This 'key' will be used as the "
                "name of the query parameter.",
            )
        if clearable is None:
            raise ValueError(
                "clearable must be explicitly set when bind='query-params'. This is "
                "required for correct empty value handling."
            )
    if persist_state is not None:
        if persist_state not in {"page", "session"}:
            raise StreamlitValueError("persist_state", ["'page'", "'session'", "None"])
        if key is None:
            raise StreamlitMissingRequiredParameterError(
                "key",
                detail="When using persist_state, the widget must have a unique "
                "'key' parameter specified so its value can be preserved across "
                "reruns and page switches.",
            )
    if current() is None:
        # Outside a script run, as in Streamlit: the default value.
        return deserializer(None), False
    metadata = WidgetMetadata(
        widget_id,
        deserializer,
        value_type,
        callback,
        args,
        kwargs,
        disabled,
        serializer,
        current_fragment_id() or None,
        bind,
        persist_state,
        formatted_options,
        bool(clearable),
        max_array_length,
        allow_url_duplicates,
        callbacks,
        presenter,
        form_id,
        required,
        validator,
        label,
        skip_validation,
        authored_options=authored_options,
    )
    return session_state().register_widget(metadata, key)


def _query_param_key(bind: str | None, key: str | None) -> str | None:
    """The query parameter a bound widget's browser keeps its value in."""
    return str(key) if bind == "query-params" and key is not None else None


def _callback(
    dg: DeltaGenerator,
    on_change: Any,
    *,
    modes: bool = False,
    none_allowed: bool = True,
    param_name: str = "on_change",
    allowed_in_form: bool = False,
) -> tuple[Callable[..., Any] | None, bool]:
    """The callback, and whether a change should leave the script alone.

    Widgets with `modes` also take "rerun" and "ignore"; the others take a
    callback, or None when `none_allowed`. Streamlit checks this before the
    rules a widget's key and value must follow.
    """
    supported = _ON_CHANGE_MODES if modes else ()
    if on_change is None and none_allowed:
        callback = None
    elif callable(on_change):
        callback = on_change
    elif isinstance(on_change, str) and on_change in _ON_CHANGE_MODES:
        if on_change not in supported:
            raise StreamlitAPIException(
                f'`{param_name}="{on_change}"` is not supported on this widget. '
                f"Pass a callback, or omit `{param_name}`.",
                error_id="unsupported-on-change-mode",
            )
        callback = None
    else:
        raise StreamlitValueError(
            param_name, [repr(mode) for mode in supported] + ["a callback function"]
        )
    check_cache_replay_rules()
    if callback is not None and not allowed_in_form and dg._current_form_id():
        raise StreamlitInvalidFormCallbackError
    return callback, on_change == "ignore"


def _label_visibility(label_visibility: str) -> int:
    if label_visibility not in _LABEL_VISIBILITIES:
        raise _invalid_value(
            "label_visibility", ["'visible'", "'hidden'", "'collapsed'"]
        )
    return _LABEL_VISIBILITIES[label_visibility]


def _cleared(key: str | None) -> bool:
    """Whether the session state holds None for a keyed widget, which then
    stays empty instead of showing its default."""
    return session_state().filtered_value(key, _NO_VALUE) is None


def _text_deserializer(
    default: str | None, max_chars: int | None
) -> Callable[[str | None], str | None]:
    def deserialize(ui: str | None) -> str | None:
        text = ui if ui is not None else default
        if text is not None and max_chars is not None:
            text = text[:max_chars]
        return text

    return deserialize


def _options(options: Any) -> list[Any]:
    """Options as a list, as Streamlit's `convert_anything_to_list` makes it:
    the first column of dataframe-like data, such as database cursors."""
    return to_list(options)


def _mappings(
    options: list[Any], format_func: Callable[[Any], str]
) -> tuple[list[str], dict[str, int]]:
    """The labels of the options, and the index of each label (the last wins)."""
    if format_func is str and all(type(option) is str for option in options):
        formatted: list[str] = options
    else:
        formatted = [format_func(option) for option in options]
    return formatted, {label: index for index, label in enumerate(formatted)}


def _format_option(format_func: Callable[[Any], str], value: Any) -> str | None:
    if value is None:
        return None
    try:
        return format_func(value)
    except Exception:  # noqa: BLE001
        return str(value)


def _format_item(format_func: Callable[[Any], str], value: Any) -> str:
    """The label of a chosen item of a multiselect, where None is an option
    like any other, as Streamlit formats it."""
    try:
        return format_func(value)
    except Exception:  # noqa: BLE001
        return str(value)


def _resolve_against_options(
    value: Any,
    options: list[Any],
    to_index: dict[str, int],
    index: int | None,
    key: str | None,
    format_func: Callable[[Any], str],
    incoming: str | None = None,
) -> tuple[Any, bool]:
    """Resets a value that is not among the options, for instance after they
    changed; returns the value and whether it was reset.

    When `format_func` cannot format the value, as a dict lookup on an
    option made by an earlier run, the label the browser sent, `incoming`,
    tells the option instead, as in Streamlit 1.66 (#15618)."""
    if value is None:
        return value, False
    try:
        if format_func(value) in to_index:
            return value, False
    except Exception:  # noqa: BLE001
        position = to_index.get(incoming) if incoming is not None else None
        if position is not None and 0 <= position < len(options):
            return options[position], False
    new_value = options[index] if index is not None and options else None
    if key is not None:
        session_state().reset_state_value(key, new_value)
    return new_value, True


def _check_index(index: Any, options: list[Any]) -> None:
    if index is not None and not isinstance(index, int):
        raise StreamlitInvalidParameterTypeError(
            "index", type(index).__name__, ["int", "None"]
        )
    if index is not None and options and not 0 <= index < len(options):
        raise StreamlitValueOutOfRangeError("index", index, 0, len(options) - 1)


def _check_filter_mode(filter_mode: Any, accept_new_options: bool) -> None:
    try:
        valid = filter_mode in _FILTER_MODES
    except TypeError:
        valid = False
    if not valid:
        raise StreamlitValueError(
            "filter_mode", ["fuzzy", "contains", "prefix", "None"]
        )
    if filter_mode is None and accept_new_options:
        raise StreamlitIncompatibleParametersError(
            "filter_mode=None",
            "accept_new_options=True",
            explanation=(
                "`filter_mode` cannot be `None` when `accept_new_options=True`. "
                "Set `filter_mode` to `fuzzy`, `contains`, or `prefix`."
            ),
        )


# Past this many defaults, finding each by a scan of the options costs more
# than an index of the options.
_SCANNED_DEFAULTS = 32


def _default_indices(options: list[Any], default: Any) -> list[int]:
    if default is None:
        return []
    values = _options(default)
    first = _first_indices(options) if len(values) > _SCANNED_DEFAULTS else None
    indices = []
    for value in values:
        if first is not None:
            try:
                index = first.get(value)
            except TypeError:
                index = None
            if index is not None:
                indices.append(index)
                continue
        # Found by equality, as `in` finds it: a value that cannot be
        # hashed, or whose hash differs from an option it equals.
        if value not in options:
            raise StreamlitDefaultNotInOptionsError(value)
        indices.append(options.index(value))
    return indices


def _first_indices(items: list[Any]) -> dict[Any, int] | None:
    """Where each item first is, or None when one cannot be hashed."""
    try:
        return dict(zip(reversed(items), range(len(items) - 1, -1, -1), strict=True))
    except TypeError:
        return None


def _select_all(select_all: Any) -> int:
    if isinstance(select_all, bool):
        return -1 if select_all else 0
    if isinstance(select_all, int):
        if select_all < 0:
            raise StreamlitValueError(
                "select_all",
                ["True", "False", "a non-negative integer"],
                detail="When using an int, `select_all` must be a non-negative integer.",
            )
        return min(select_all, 2**31 - 1)
    raise StreamlitInvalidParameterTypeError(
        "select_all", type(select_all).__name__, ["bool", "int"]
    )


@_docs.extends(_docs.callback("on_change"))
def color_picker(
    self: DeltaGenerator,
    label: str,
    value: str | None = None,
    key: str | int | None = None,
    help: str | None = None,
    on_change: Callable[..., Any] | str | None = "rerun",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    *,
    disabled: bool = False,
    label_visibility: str = "visible",
    width: int | str = "content",
    bind: str | None = None,
    persist_state: str | None = None,
    validator: Callable[..., Any] | None = None,
    focus: bool = False,
) -> str:
    key = user_key(key)
    callback, ignore_rerun = _callback(self, on_change, modes=True)
    visibility = _label_visibility(label_visibility)
    # Narrower than 40 pixels, a color picker could not show its color.
    if isinstance(width, int) and width < 40:
        width = 40
    _check_width(width, allow_content=True)

    widget_id = element_id(
        "color_picker",
        user_key=key,
        dg=self,
        key_as_main_identity=True,
        label=label,
        value=str(value),
        help=help,
        width=width,
    )
    if value is None:
        value = "#000000"
    if not isinstance(value, str):
        raise StreamlitInvalidParameterTypeError(
            "value",
            type(value).__name__,
            ["str"],
            detail="Pass a hex string like `'#00FFAA'` or `'#000'`.",
        )
    if not _HEX_COLOR.match(value):
        raise StreamlitAPIException(
            f"'{value}' is not a valid hex code for colors. Valid ones are like "
            "'#00FFAA' or '#000'."
        )
    default = value

    def deserialize(ui: str | None) -> str:
        if ui is None or ui == "":
            return default
        color = ui if ui.startswith("#") else f"#{ui}"
        return color if _HEX_COLOR.match(color) else default

    required_message, rule = _form_rules.rules_of(self, False, validator)
    color, changed = _register(
        widget_id,
        key,
        deserialize,
        "string_value",
        callback,
        args,
        kwargs,
        disabled,
        str,
        bind=bind,
        persist_state=persist_state,
        clearable=False,
        form_id=self._current_form_id(),
        required=required_message,
        validator=rule,
        label=str(label),
    )
    self._enqueue(
        _form_rules.marked(
            _blitnoi.color_picker(
                widget_id,
                str(label),
                form_id=self._current_form_id(),
                default=default,
                help=_help_text(help),
                disabled=disabled,
                label_visibility=visibility,
                width=width,
                set_value=changed,
                value=str(color) if changed else "",
                query_param_key=_query_param_key(bind, key),
                ignore_rerun=ignore_rerun,
            ),
            widget_id,
            required_message,
            focus=focus,
        ),
        agent_props=(
            _agent_spec.element(
                "color_picker",
                key=widget_id,
                action="value",
                value_schema=_agent_spec.STRING,
                label=label,
                help=_help_text(help) or None,
                disabled=disabled,
                label_visibility=label_visibility,
                on_change="ignore" if on_change == "ignore" else "rerun",
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    _form_rules.error_after(self, widget_id)
    return cast("str", color)


@_docs.extends(_docs.callback("on_change"))
def select_slider(
    self: DeltaGenerator,
    label: str,
    options: Any = (),
    value: Any = None,
    format_func: Callable[[Any], Any] = str,
    key: str | int | None = None,
    help: str | None = None,
    on_change: Callable[..., Any] | str | None = "rerun",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    *,
    disabled: bool = False,
    label_visibility: str = "visible",
    width: int | str = "stretch",
    bind: str | None = None,
    persist_state: str | None = None,
    validator: Callable[..., Any] | None = None,
    focus: bool = False,
) -> Any:
    key = user_key(key)
    callback, ignore_rerun = _callback(self, on_change, modes=True)
    visibility = _label_visibility(label_visibility)
    opt = _options(options)
    _check_comparable(opt)
    if not opt:
        raise StreamlitMissingRequiredParameterError(
            "options", detail="Provide at least one option."
        )

    def option_index(v: Any) -> int:
        try:
            return _index_of(opt, v)
        except ValueError:
            raise StreamlitDefaultNotInOptionsError(v) from None

    def as_indices(v: Any) -> list[int]:
        if isinstance(v, (list, tuple)):
            start, end = [option_index(item) for item in v]
            return [end, start] if start > end else [start, end]
        if v is None:
            # Without a value, a `None` option, or the first one.
            try:
                return [_index_of(opt, v)]
            except ValueError:
                return [0]
        return [option_index(v)]

    indices = as_indices(value)
    formatted, to_index = _mappings(opt, format_func)
    widget_id = element_id(
        "select_slider",
        user_key=key,
        dg=self,
        key_as_main_identity=True,
        label=label,
        options=formatted,
        value=indices,
        help=help,
        width=width,
    )
    is_range = len(indices) >= 2

    def default_value() -> Any:
        if is_range:
            end = indices[1] if len(indices) > 1 else len(opt) - 1
            return (opt[indices[0]], opt[end])
        return opt[indices[0]]

    def deserialize(ui: list[str] | None) -> Any:
        if not ui or len(ui) != (2 if is_range else 1):
            return default_value()
        chosen = []
        for position, text in enumerate(ui):
            index = to_index.get(text)
            if index is None or index >= len(opt):
                index = indices[min(position, len(indices) - 1)]
            chosen.append((index, opt[index]))
        if is_range:
            # pylint: disable-next=unbalanced-tuple-unpacking
            first, second = chosen
            if first[0] > second[0]:
                return (second[1], first[1])
            return (first[1], second[1])
        return chosen[0][1]

    def serialize(v: Any) -> list[str]:
        try:
            text = format_func(v)
            if text in to_index:
                return [text]
        except Exception:  # noqa: BLE001, S110
            pass
        if isinstance(v, (tuple, list)):
            return [format_func(item) for item in v]
        return [format_func(v)]

    _check_width(width, allow_content=False)
    required_message, rule = _form_rules.rules_of(self, False, validator)
    chosen, changed = _register(
        widget_id,
        key,
        deserialize,
        "string_array_value",
        callback,
        args,
        kwargs,
        disabled,
        serialize,
        bind=bind,
        persist_state=persist_state,
        clearable=False,
        allow_url_duplicates=True,
        form_id=self._current_form_id(),
        required=required_message,
        validator=rule,
        label=str(label),
    )
    save_for_app_testing(widget_id, format_func)
    if isinstance(chosen, tuple):
        chosen = _coerce_enum_sequence(chosen, options, opt)
        chosen, reset = _resolve_range_against_options(
            chosen, opt, to_index, indices, key, format_func
        )
    else:
        chosen = _coerce_enum(chosen, options, opt)
        chosen, reset = _resolve_against_options(
            chosen, opt, to_index, indices[0], key, format_func
        )
    changed = changed or reset
    self._enqueue(
        _form_rules.marked(
            _blitnoi.select_slider(
                widget_id,
                str(label),
                form_id=self._current_form_id(),
                default=[float(index) for index in indices],
                options=formatted,
                help=_help_text(help),
                disabled=disabled,
                label_visibility=visibility,
                ignore_rerun=ignore_rerun,
                width=width,
                set_value=changed,
                raw_value=serialize(chosen) if changed else [],
                query_param_key=_query_param_key(bind, key),
            ),
            widget_id,
            required_message,
            focus=focus,
        ),
        agent_props=(
            _agent_spec.element(
                # st.slider and st.select_slider share this proto.
                "select_slider",
                key=widget_id,
                action="value",
                value_schema=_agent_spec.range_of(_agent_spec.STRING)
                if isinstance(chosen, tuple)
                else _agent_spec.STRING,
                label=label,
                options=formatted,
                help=_help_text(help) or None,
                disabled=disabled,
                label_visibility=label_visibility,
                on_change="ignore" if on_change == "ignore" else "rerun",
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    _form_rules.error_after(self, widget_id)
    return chosen


def _index_of(options: list[Any], value: Any) -> int:
    """The index of the first option equal to `value`, as Streamlit finds it."""
    for index, option in enumerate(options):
        if value == option:
            return index
        if (
            isinstance(option, float)
            and isinstance(value, float)
            and abs(value - option) < _FLOAT_EQUALITY_EPSILON
        ):
            return index
    raise ValueError(f"{value} is not in iterable")


def _check_comparable(options: list[Any]) -> None:
    try:
        bool(options[0] == options[0])
    except LookupError:
        pass
    except ValueError:
        raise StreamlitAPIException(
            "Invalid option type provided. Options must be comparable, returning a "
            f"boolean when used with *==*. \n\nGot **{type(options[0]).__name__}**, "
            "which cannot be compared. Refactor your code to use elements of "
            "comparable types as options, e.g. use indices instead."
        ) from None


def _resolve_range_against_options(
    value: tuple[Any, Any],
    options: list[Any],
    to_index: dict[str, int],
    indices: list[int],
    key: str | None,
    format_func: Callable[[Any], Any],
) -> tuple[tuple[Any, Any], bool]:
    """Like _resolve_against_options, for the two ends of a range."""
    if not options:
        return value, False

    def valid(end: Any) -> bool:
        try:
            return format_func(end) in to_index
        except Exception:  # noqa: BLE001
            return False

    if valid(value[0]) and valid(value[1]):
        return value, False
    last = indices[1] if len(indices) > 1 else len(options) - 1
    new_value = (options[indices[0]], options[last])
    if key is not None:
        session_state().reset_state_value(key, new_value)
    return new_value, True


def _coerce_enum(value: Any, options: Any, opt: list[Any]) -> Any:
    """A widget's Enum value, as a member of the Enum class of this run.

    The script defines its classes again on each run, while values from the
    previous run stay in the session state: as Streamlit does, a member of an
    older class becomes the member of the same name in the current one.
    """
    if not isinstance(value, Enum):
        return value
    enum_class = options if isinstance(options, EnumMeta) else _common_class(opt)
    if enum_class is None:
        return value
    return _coerce_member(value, enum_class)


def _coerce_enum_sequence(values: Any, options: Any, opt: list[Any]) -> Any:
    """Like _coerce_enum, for the list or tuple a widget returns."""
    if not all(isinstance(value, Enum) for value in values):
        return values
    enum_class = options if isinstance(options, EnumMeta) else _common_class(opt)
    if enum_class is None:
        return values
    return type(values)(_coerce_member(value, enum_class) for value in values)


def _common_class(options: list[Any]) -> Any:
    """The class of all the options, or None if they differ."""
    if not options:
        return None
    first = type(options[0])
    return first if all(type(option) is first for option in options) else None


def _coerce_member(member: Enum, enum_class: Any) -> Any:
    if not isinstance(enum_class, EnumMeta):
        raise ValueError(  # noqa: TRY004 (Streamlit's error)
            f"Expected an EnumMeta/Type in the second argument. Got {type(enum_class)}"
        )
    if isinstance(member, enum_class):
        return member
    # Streamlit's default, `runner.enumCoercion = "nameOnly"`: the classes
    # match if they have the same name and the same member names.
    member_class = type(member)
    if member_class.__qualname__ != enum_class.__qualname__ or set(
        enum_class._member_names_
    ) != set(member_class._member_names_):
        return member
    return enum_class[member._name_]
