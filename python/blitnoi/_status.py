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
# `streamlit.elements.progress` for Blitnoï.
"""Status elements, with the signatures and rules of Streamlit 1.66:
`st.progress`, `st.toast`, `st.status` and `st.empty`.

A status is an expander with a state, which `update` sends again at its
place; a toast goes to the event root container, as in Streamlit.
"""

from __future__ import annotations

import math
import time
from typing import TYPE_CHECKING, Any

from blitnoi import _agent_spec, _blitnoi, _proto_text
from blitnoi._commands import _check_width, _clean_text, _icon
from blitnoi.errors import (
    StreamlitInvalidParameterTypeError,
    StreamlitMissingRequiredParameterError,
    StreamlitValueError,
    StreamlitValueOutOfRangeError,
)

if TYPE_CHECKING:
    from blitnoi._delta_generator import DeltaGenerator

# Block.Expandable.Type and Block.Expandable.State numbers.
_EXPANDABLE_TYPES = {"default": 0, "compact": 1, "step": 2}
_STATES = {"running": 1, "complete": 2, "error": 3}
# Streamlit sends these icons as they are, without checking them.
STATE_ICONS = {
    "running": "spinner",
    "complete": ":material/check:",
    "error": ":material/error:",
}
# Toast durations, in seconds; 0 keeps the toast until it is closed.
_TOAST_DURATIONS = {"short": 4, "long": 10, "infinite": 0}
# Streamlit waits this long around a status, so that the browser shows it.
_STATUS_PAUSE = 0.05


def progress(
    self: DeltaGenerator,
    value: float,
    text: str | None = None,
    width: int | str = "stretch",
) -> DeltaGenerator:
    percent = _progress_value(value)
    label = _progress_text(text)
    _check_width(width, allow_content=False)
    return self._enqueue(
        _blitnoi.progress(percent, text=label or "", width=width),
        # Always a fraction, from the whole percent the browser receives.
        agent_props=(
            _agent_spec.element("progress", value=percent / 100, text=label)
            if _agent_spec.ACTIVE
            else None
        ),
    )


def _progress_value(value: Any) -> int:
    if isinstance(value, int):
        if not 0 <= value <= 100:
            raise StreamlitValueOutOfRangeError("value", value, 0, 100)
        return value
    if isinstance(value, float):
        in_range = (
            0.0 <= value <= 1.0
            or math.isclose(value, 0.0, rel_tol=1e-9, abs_tol=1e-9)
            or math.isclose(value, 1.0, rel_tol=1e-9, abs_tol=1e-9)
        )
        if not in_range:
            raise StreamlitValueOutOfRangeError("value", value, 0.0, 1.0)
        return int(value * 100)
    raise StreamlitInvalidParameterTypeError(
        "value", type(value).__name__, ["int", "float"]
    )


def _progress_text(text: Any) -> str | None:
    if text is None:
        return None
    if isinstance(text, str):
        return _clean_text(text)
    raise StreamlitInvalidParameterTypeError("text", type(text).__name__, ["str"])


def toast(
    self: DeltaGenerator,
    body: Any,
    *,
    icon: str | None = None,
    duration: str | int = "short",
) -> DeltaGenerator:
    if str(body) == "":
        raise StreamlitMissingRequiredParameterError(
            "body", detail="Please provide a message."
        )
    text = _clean_text(body)
    icon_value = _icon(icon)
    if duration in _TOAST_DURATIONS:
        seconds = _TOAST_DURATIONS[duration]
    elif isinstance(duration, int) and duration > 0:
        seconds = duration
    else:
        raise StreamlitValueError(
            "duration", ["short", "long", "infinite", "a positive integer"]
        )
    return self._enqueue(
        _blitnoi.toast(text, icon=icon_value, duration=seconds),
        agent_props=(
            _agent_spec.element(
                "toast", body=text, icon=icon_value or None, duration=duration
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )


def empty(self: DeltaGenerator) -> DeltaGenerator:
    return self._enqueue(
        _blitnoi.empty(),
        agent_props=(_agent_spec.element("empty") if _agent_spec.ACTIVE else None),
    )


def status(
    self: DeltaGenerator,
    label: str,
    *,
    expanded: bool = False,
    state: str = "running",
    type: str = "default",  # noqa: A002
    width: int | str = "stretch",
) -> Any:
    from blitnoi._delta_generator import StatusContainer  # noqa: PLC0415 (import cycle)

    if type not in _EXPANDABLE_TYPES:
        raise StreamlitValueError("type", [repr(name) for name in _EXPANDABLE_TYPES])
    if state not in STATE_ICONS:
        raise StreamlitValueError("state", [repr(name) for name in STATE_ICONS])
    _check_width(width, allow_content=False)
    fields = {
        "label": label or "",
        "expanded": expanded,
        "expandable_type": _EXPANDABLE_TYPES[type],
        "state": state,
        "width": width,
    }
    container = self._block(
        status_block(fields),
        "expandable",
        StatusContainer,
        agent_props=(
            _agent_spec.block(
                "status", label=label, expanded=expanded, state=state, type=type
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    if isinstance(container, StatusContainer):
        container._current_expanded = expanded
        # Updates send the block again where `_block()` put it, as Streamlit.
        container._delta_path = container._block_delta_path
        container._fields = fields
        container._current_state = state
        container._type = type
    time.sleep(_STATUS_PAUSE)
    return container


def status_block(fields: dict[str, Any]) -> _blitnoi.Delta:
    """The block of a status with these fields; `expanded` None leaves the
    browser's choice as it is."""
    return _blitnoi.status_block(
        label=fields["label"],
        expanded=fields["expanded"],
        icon=STATE_ICONS[fields["state"]],
        expandable_type=fields["expandable_type"],
        state=_STATES[fields["state"]],
        width=fields["width"],
    )


def block_text(fields: dict[str, Any]) -> str:
    """The text of the block of a status with these fields, as Streamlit's
    `StatusContainer` shows it in its repr."""
    return _proto_text.status_block_text(
        label=fields["label"],
        expanded=fields["expanded"],
        icon=STATE_ICONS[fields["state"]],
        expandable_type=fields["expandable_type"],
        state=_STATES[fields["state"]],
        width=fields["width"],
    )


def pause() -> None:
    time.sleep(_STATUS_PAUSE)
