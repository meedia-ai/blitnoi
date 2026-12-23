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
# `streamlit.components.v2.bidi_component.main` for Blitnoï.
"""`st._bidi_component`, which mounts a component v2, as in Streamlit 1.66:
its data, its state and events, and their callbacks."""

from __future__ import annotations

import json  # what Streamlit also writes, byte for byte (see blitnoi._json)
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from blitnoi import _agent_spec, _blitnoi, _json
from blitnoi._caching import check_cache_replay_rules
from blitnoi._commands import _check_width
from blitnoi._dataframe_util import data_format, to_arrow_bytes
from blitnoi._state import STREAMLIT_INTERNAL_KEY_PREFIX, current, element_id
from blitnoi._widgets import _register
from blitnoi.components.v2.bidi_component.constants import EVENT_DELIM
from blitnoi.components.v2.bidi_component.serialization import (
    BidiComponentSerde,
    calc_hash,
    deserialize_trigger_list,
    serialize_mixed_data,
)
from blitnoi.components.v2.bidi_component.state import (
    ComponentResult,
    unwrap_component_state,
)
from blitnoi.components.v2.component_manager import get_bidi_component_manager
from blitnoi.components.v2.presentation import make_bidi_component_presenter
from blitnoi.errors import (
    BidiComponentInvalidCallbackNameError,
    BidiComponentInvalidDefaultKeyError,
    BidiComponentInvalidIdError,
    BidiComponentUnserializableDataError,
    StreamlitAPIException,
)

if TYPE_CHECKING:
    from blitnoi._delta_generator import DeltaGenerator


def _make_trigger_id(base: str, event: str) -> str:
    """The ID of the widget that holds a component's events."""
    if EVENT_DELIM in base:
        raise BidiComponentInvalidIdError("base", EVENT_DELIM)
    if EVENT_DELIM in event:
        raise BidiComponentInvalidIdError("event", EVENT_DELIM)
    return f"{STREAMLIT_INTERNAL_KEY_PREFIX}_{base}{EVENT_DELIM}{event}"


def _canonical_json_digest(payload: str) -> str:
    """The hash of a JSON payload, whatever the order of its keys."""
    canonical = payload
    if payload:
        try:
            canonical = json.dumps(_json.loads(payload), sort_keys=True)
        except (TypeError, ValueError):
            canonical = payload
    return calc_hash(canonical)


def _serialize_data(data: Any) -> tuple[Any, dict[str, Any]]:
    """The data as the element carries it, and what of it its identity has."""
    if isinstance(data, (bytes, bytearray)):
        payload = bytes(data)
        return payload, {"bytes": calc_hash(payload)}
    if isinstance(data, (Mapping, list, tuple)):
        serialized = serialize_mixed_data(data)
    elif data_format(data) != "UNKNOWN":
        arrow_bytes = to_arrow_bytes(data)
        return (arrow_bytes, True), {"arrow_data": calc_hash(arrow_bytes)}
    else:
        serialized = json.dumps(data)
    if isinstance(serialized, tuple):
        mixed_json, blobs = serialized
        return serialized, {
            "mixed_json": _canonical_json_digest(mixed_json),
            "mixed_arrow_blobs": ",".join(sorted(ref for ref, _ in blobs)),
        }
    try:
        digest = calc_hash(json.dumps(data, sort_keys=True))
    except (TypeError, ValueError):
        digest = _canonical_json_digest(serialized)
    return serialized, {"json": digest}


def bidi_component(
    self: DeltaGenerator,
    component_name: str,
    key: str | None = None,
    isolate_styles: bool = True,
    data: Any = None,
    default: dict[str, Any] | None = None,
    width: Any = "stretch",
    height: Any = "content",
    **kwargs: Any,
) -> ComponentResult:
    """Add a bidirectional component instance to the app."""
    check_cache_replay_rules()
    key = None if key is None else str(key)
    if current() is None:
        return ComponentResult({}, {})
    component_def = get_bidi_component_manager().get(component_name)
    if component_def is None:
        raise StreamlitAPIException(
            f"Component '{component_name}' is not registered.",
            error_id="bidi-component-not-registered",
        )

    # Callbacks follow the pattern `on_<event>_change`.
    callbacks_by_event: dict[str, Any] = {}
    for kwarg_key, kwarg_value in list(kwargs.items()):
        if not callable(kwarg_value):
            continue
        if not (kwarg_key.startswith("on_") and kwarg_key.endswith("_change")):
            continue
        event_name = kwarg_key[3:-7]
        if not event_name or event_name == "_":
            raise BidiComponentInvalidCallbackNameError(kwarg_key)
        callbacks_by_event[event_name] = kwarg_value
    if default is not None:
        for state_key in default:
            if state_key not in callbacks_by_event:
                raise BidiComponentInvalidDefaultKeyError(
                    state_key, list(callbacks_by_event.keys())
                )

    _check_width(width, allow_content=True)
    payload = None
    identity: dict[str, Any] = {
        "component_name": component_name,
        "isolate_styles": isolate_styles,
        "width": width,
        "height": height,
        "default": default,
    }
    if data is not None:
        try:
            payload, data_identity = _serialize_data(data)
        except Exception:  # noqa: BLE001
            # As a last resort, JSON, so that data is not dropped silently.
            try:
                payload = json.dumps(data)
            except Exception:  # noqa: BLE001
                raise BidiComponentUnserializableDataError from None
            data_identity = {"json": _canonical_json_digest(payload)}
        identity.update(data_identity)

    form_id = self._current_form_id()
    computed_id = element_id(
        "bidi_component",
        user_key=key,
        key_as_main_identity=True,
        dg=self,
        **identity,
    )
    serde = BidiComponentSerde(default=default)
    aggregator_id = _make_trigger_id(computed_id, "events")
    presenter = make_bidi_component_presenter(
        aggregator_id,
        computed_id,
        set(callbacks_by_event.keys()) if callbacks_by_event else None,
    )
    state_value, _ = _register(
        computed_id,
        key,
        serde.deserialize,
        "json_value",
        None,
        None,
        None,
        False,
        serde.serialize,
        callbacks=callbacks_by_event or None,
        presenter=presenter,
    )
    trigger_payloads, _ = _register(
        aggregator_id,
        None,
        deserialize_trigger_list,
        "json_trigger_value",
        None,
        None,
        None,
        False,
        json.dumps,
        callbacks=callbacks_by_event or None,
    )
    event_to_value: dict[str, Any] = {}
    for trigger_payload in trigger_payloads or []:
        if isinstance(trigger_payload, dict):
            event = trigger_payload.get("event")
            if isinstance(event, str):
                event_to_value[event] = trigger_payload.get("value")
    trigger_values = {
        event_name: event_to_value.get(event_name) for event_name in callbacks_by_event
    }

    delta = _blitnoi.bidi_component(
        id=computed_id,
        component_name=component_name,
        js_content=component_def.js_content or "",
        js_source_path=component_def.js_url or "",
        html_content=component_def.html_content or "",
        css_content=component_def.css_content or "",
        css_source_path=component_def.css_url or "",
        form_id=form_id,
        isolate_styles=isolate_styles,
        data=payload,
        width=width,
        height=height,
    )
    agent_props = None
    if _agent_spec.is_recording():
        from blitnoi import _agent_data  # noqa: PLC0415

        proto = _agent_data.element_proto(delta)
        # What the component was given, not what it renders (Streamlit 1.67).
        agent_props = (
            _agent_spec.element(
                "components.v2.component",
                key=proto.id or None,
                support="browser_required",
                component_name=proto.component_name or None,
                data=_described_bidi_data(proto),
            )
            if _agent_spec.ACTIVE
            else None
        )
    self._enqueue(delta, agent_props=agent_props)
    return ComponentResult(unwrap_component_state(state_value), trigger_values)


def _described_bidi_data(proto: Any) -> Any:
    """Streamlit 1.67's agent-facing payload of a component: its JSON, or
    the JSON half of mixed data; bytes as their length; None otherwise."""
    kind = proto.WhichOneof("data")
    if kind == "json" and proto.json:
        return _agent_spec.Content(json.loads(proto.json))
    if kind == "bytes":
        return {"bytes": len(proto.bytes)}
    if kind == "mixed" and proto.mixed.json:
        return _agent_spec.Content(json.loads(proto.mixed.json))
    return None
