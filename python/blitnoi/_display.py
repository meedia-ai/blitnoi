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
# Parts adapted from Streamlit's
# `streamlit.elements.metric` for Blitnoï.
"""Status and data elements, with the signatures and rules of Streamlit 1.66:
`st.error`, `st.warning`, `st.info`, `st.success`, `st.metric` and `st.json`.
"""

from __future__ import annotations

import contextlib

# An `st.json` body is the text Streamlit writes, spaces and all, and
# `skipkeys` drops the keys that are not serializable: the standard
# library's, not `blitnoi._json`.
import json as _stdlib_json
import logging
import numbers
import sys
import textwrap
import threading
import types
from collections import ChainMap, UserDict
from collections.abc import Generator
from typing import TYPE_CHECKING, Any

from blitnoi import _agent_spec, _blitnoi, _i18n, _skeleton_slot
from blitnoi._button_group import _leading_icon
from blitnoi._commands import (
    _check_height,
    _check_width,
    _clean_text,
    _help_text,
    _icon,
    _is_custom_dict,
)
from blitnoi._dataframe_util import is_list_like, is_namedtuple, is_pydantic_model
from blitnoi._state import current_fragment_id
from blitnoi._widgets import _label_visibility, _options
from blitnoi.errors import (
    StreamlitAPIException,
    StreamlitInvalidParameterTypeError,
    StreamlitValueError,
)

if TYPE_CHECKING:
    from blitnoi._delta_generator import DeltaGenerator

_LOGGER = logging.getLogger(__name__)

# Alert.Format numbers.
_ERROR, _WARNING, _INFO, _SUCCESS = 1, 2, 3, 4
# Metric enums: MetricColor, MetricDirection and ChartType.
_RED, _GREEN, _GRAY = 0, 1, 2
_METRIC_COLORS = {
    "red": _RED,
    "orange": 3,
    "yellow": 4,
    "green": _GREEN,
    "blue": 5,
    "violet": 6,
    "gray": _GRAY,
    "grey": _GRAY,
    "primary": 7,
}
_DELTA_COLORS = ("normal", "inverse", "off", *_METRIC_COLORS)
_DOWN, _UP, _NO_DIRECTION = 0, 1, 2
_DELTA_ARROWS = {"off": _NO_DIRECTION, "up": _UP, "down": _DOWN}
_CHART_TYPES = {"bar": 1, "area": 2}  # Anything else draws a line.
# A spinner shows once what it waits for has taken this long.
_SPINNER_DELAY = 0.5


def error(
    self: DeltaGenerator,
    body: Any,
    *,
    icon: str | None = None,
    width: int | str = "stretch",
    title: Any = None,
) -> DeltaGenerator:
    return _alert(self, _ERROR, body, icon, width, title, "error")


def warning(
    self: DeltaGenerator,
    body: Any,
    *,
    icon: str | None = None,
    width: int | str = "stretch",
    title: Any = None,
) -> DeltaGenerator:
    return _alert(self, _WARNING, body, icon, width, title, "warning")


def info(
    self: DeltaGenerator,
    body: Any,
    *,
    icon: str | None = None,
    width: int | str = "stretch",
    title: Any = None,
) -> DeltaGenerator:
    return _alert(self, _INFO, body, icon, width, title, "info")


def success(
    self: DeltaGenerator,
    body: Any,
    *,
    icon: str | None = None,
    width: int | str = "stretch",
    title: Any = None,
) -> DeltaGenerator:
    return _alert(self, _SUCCESS, body, icon, width, title, "success")


def _alert(
    dg: DeltaGenerator,
    alert_format: int,
    body: Any,
    icon: str | None,
    width: Any,
    title: Any,
    command: str,
) -> DeltaGenerator:
    text = _clean_text(body)
    if icon is not None:
        icon = _icon(icon)
    else:
        # Without an icon given, one that starts the text is shown apart.
        icon, rest = _leading_icon(text)
        if icon:
            text = rest
    _check_width(width, allow_content=False)
    title_text = "" if title is None else _clean_text(title)
    return dg._enqueue(
        _blitnoi.alert(
            text,
            format=alert_format,
            icon=icon,
            title=title_text,
            width=width,
        ),
        # The processed values the browser receives, as in Streamlit 1.67.
        agent_props=(
            _agent_spec.element(
                command, body=text, icon=icon or None, title=title_text or None
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )


def metric(
    self: DeltaGenerator,
    label: str,
    value: Any,
    delta: Any = None,
    delta_color: str = "normal",
    *,
    help: str | None = None,
    icon: str | None = None,
    label_visibility: str = "visible",
    border: bool = False,
    width: int | str = "stretch",
    height: int | str = "content",
    chart_data: Any = None,
    chart_type: str = "line",
    delta_arrow: str = "auto",
    format: str | None = None,
    delta_description: str | None = None,
) -> DeltaGenerator:
    body = _metric_value(value)
    delta_text = _metric_delta(delta)
    authored_icon = icon
    icon = _icon(icon)
    color, direction = _color_and_direction(_clean_text(delta_color), delta)
    arrow = _clean_text(delta_arrow)
    if arrow not in ("auto", "up", "down", "off"):
        raise StreamlitValueError("delta_arrow", ["'auto'", "'up'", "'down'", "'off'"])
    direction = _DELTA_ARROWS.get(arrow, direction)
    visibility = _label_visibility(label_visibility)
    data = []
    if chart_data is not None:
        for item in _options(chart_data):
            try:
                data.append(float(item))
            except Exception as error:
                raise StreamlitAPIException(
                    "Only numeric values are supported for chart data sequence. The "
                    f"value '{item}' is of type {type(item)} and cannot be converted "
                    "to float."
                ) from error
    _check_width(width, allow_content=True)
    _check_height(height, allow_content=True)
    return self._enqueue(
        _blitnoi.metric(
            label,
            body,
            delta=delta_text,
            direction=direction,
            color=color,
            help=_help_text(help),
            label_visibility=visibility,
            show_border=border,
            chart_data=data,
            chart_type=_CHART_TYPES.get(chart_type, 0),
            format="" if format is None else format,
            delta_description="" if delta_description is None else delta_description,
            icon=icon,
            width=width,
            height=height,
        ),
        # As Streamlit 1.67 describes it: `value` and `delta` as authored, so
        # a number stays a number; the delta's styling only with a delta.
        agent_props=(
            _agent_spec.element(
                "metric",
                label=label,
                value=body if value is None else value,
                delta=delta_text if isinstance(delta, str) else delta,
                delta_color=delta_color if delta is not None else None,
                delta_arrow=delta_arrow if delta is not None else None,
                delta_description=delta_description,
                help=(_help_text(help) or None) if help is not None else None,
                icon=authored_icon,
                format=format,
                chart_data=(list(data) or None if _agent_spec.is_recording() else None),
                chart_type=chart_type if data else None,
                label_visibility=label_visibility,
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )


def _metric_value(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, str):
        return value
    return _metric_number(value, "value")


def _metric_delta(delta: Any) -> str:
    if delta is None or delta == "":
        return ""
    if isinstance(delta, str):
        return textwrap.dedent(delta)
    return _metric_number(delta, "delta")


def _metric_number(value: Any, parameter: str) -> str:
    """A number as a metric shows it; NumPy numbers go through their item."""
    if isinstance(value, numbers.Number):
        return str(value)
    if hasattr(value, "item"):
        try:
            item = value.item()
            if isinstance(item, (float, int)):
                return str(item)
        except Exception:  # noqa: BLE001, S110
            pass
    raise StreamlitInvalidParameterTypeError(
        parameter,
        type(value).__name__,
        ["int", "float", "Decimal", "NumPy number"],
        detail="Convert the value to a number type.",
    )


def _is_zero_delta(delta: Any) -> bool:
    """A number equal to zero, or a text with a 0 and no other digit, such as
    "+0.0 pts" (Streamlit 1.69): one anywhere counts, as in "0h 30m"."""
    if isinstance(delta, str):
        return "0" in delta and not any(digit in delta for digit in "123456789")
    return bool(delta == 0)


def _color_and_direction(delta_color: str, delta: Any) -> tuple[int, int]:
    if delta_color not in _DELTA_COLORS:
        raise StreamlitValueError(
            "delta_color", [f"'{color}'" for color in _DELTA_COLORS]
        )
    if delta is None or delta == "":
        return _GRAY, _NO_DIRECTION
    if _is_zero_delta(delta):
        direction = _NO_DIRECTION
    elif textwrap.dedent(str(delta)).startswith("-"):
        direction = _DOWN
    else:
        direction = _UP
    if delta_color in _METRIC_COLORS:
        return _METRIC_COLORS[delta_color], direction
    if direction == _NO_DIRECTION or delta_color == "off":
        return _GRAY, direction
    # "normal" shows a rise in green, "inverse" in red.
    rising = direction == _UP
    return (_GREEN if rising == (delta_color == "normal") else _RED), direction


def json(
    self: DeltaGenerator,
    body: object,
    *,
    expanded: bool | int = True,
    width: int | str = "stretch",
) -> DeltaGenerator:
    # Any: the checks below tell what it is before its members are read.
    value: Any = body
    if _is_custom_dict(value):
        value = value.to_dict()
    if is_namedtuple(value):
        value = value._asdict()
    if isinstance(value, (ChainMap, types.MappingProxyType, UserDict)) or (
        is_pydantic_model(value)
    ):
        value = dict(value)
    if is_list_like(value):
        # The value, normalized as it goes, takes the types it may come in.
        value = list(value)  # pylint: disable=redefined-variable-type
    if not isinstance(value, str):
        try:
            value = _stdlib_json.dumps(value, default=_json_default)
        except TypeError as error:
            message = (
                "this data structure was not fully serializable as JSON due to one "
                f"or more unexpected keys.  (Error was: {error})"
            )
            _LOGGER.warning("%s", message, stack_info=True)
            self.warning(f"Warning: {message}")
            value = _stdlib_json.dumps(value, skipkeys=True, default=_json_default)
    if isinstance(expanded, bool):
        max_expand_depth = None
    elif isinstance(expanded, int):
        expanded, max_expand_depth = True, expanded
    else:
        raise StreamlitInvalidParameterTypeError(
            "expanded", type(expanded).__name__, ["bool", "int"]
        )
    _check_width(width, allow_content=False)
    authored_expanded = expanded if max_expand_depth is None else max_expand_depth
    return self._enqueue(
        _blitnoi.json(
            value, expanded=expanded, max_expand_depth=max_expand_depth, width=width
        ),
        agent_props=_agent_spec.element(
            "json",
            body=_agent_spec.Content(_described_json_body(value)),
            expanded=authored_expanded,
        )
        if _agent_spec.is_recording()
        else None,
    )


def _described_json_body(body: str) -> Any:
    """The JSON value the body encodes, for the agent API (Streamlit 1.67):
    `NaN` and infinities become null; a body that is not JSON is as written."""
    try:
        return _stdlib_json.loads(body, parse_constant=lambda _constant: None)
    except ValueError:
        return body


def _json_default(value: object) -> str | list[Any]:
    """What JSON cannot hold: sets become lists, the rest their repr."""
    return list(value) if isinstance(value, set) else repr(value)


@contextlib.contextmanager
def spinner(
    self: DeltaGenerator,
    text: str = "In progress...",
    *,
    show_time: bool = False,
    _cache: bool = False,
    width: int | str = "content",
) -> Generator[None]:
    _check_width(width, allow_content=True)
    text = _i18n.builtin_default(_clean_text(text), "In progress...", markdown=True)
    element = _blitnoi.spinner(
        text,
        cache=_cache,
        show_time=show_time,
        width=width,
        # The frontend shows the text on the skeleton instead of a second
        # spinner (Streamlit 1.68).
        in_skeleton_slot=_skeleton_slot.is_in_skeleton_slot(),
    )
    transient = self._transient(element)
    if transient is None:
        yield
        return
    create, clear, delta_path = transient
    # The spinner shows from another thread, and only if the work is slow.
    handle = _blitnoi.current_run_handle()
    fragment_id = current_fragment_id()
    display_message = True
    lock = threading.Lock()
    timer: threading.Timer | None = None
    try:

        def show() -> None:
            with lock:
                if display_message and handle is not None:
                    handle.enqueue(create(), delta_path, fragment_id)

        if sys.platform == "emscripten":
            # No threads in the browser (docs/specs/wasm_spike.md): the
            # spinner shows at once, and the page draws it while the work
            # goes on in the worker.
            show()
        else:
            timer = threading.Timer(_SPINNER_DELAY, show)
            timer.daemon = True
            timer.start()
        yield
    finally:
        if timer is not None:
            timer.cancel()
        with lock:
            display_message = False
            _blitnoi.enqueue(clear(), delta_path, fragment_id)
