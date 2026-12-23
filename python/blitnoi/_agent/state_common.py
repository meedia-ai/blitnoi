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
# Parts adapted from Streamlit 1.67's `streamlit.runtime.state.common` for
# Blitnoï.
"""What the agent API needs of how widget values travel: element IDs, the
wire's value fields, and a `WidgetState` as a widget's deserializer reads
it, in Blitnoï's form of it (that of the browser's values once the server
has read them)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

from blitnoi._state import ID_PREFIX, user_key_from_element_id

if TYPE_CHECKING:
    from blitnoi.proto.WidgetStates_pb2 import WidgetState

__all__ = [
    "is_array_value_field_name",
    "is_element_id",
    "unpack_widget_state_value",
    "user_key_from_element_id",
]

_ARRAY_VALUE_FIELD_NAMES: Final = frozenset(
    {"double_array_value", "int_array_value", "string_array_value"}
)


def is_array_value_field_name(name: object) -> bool:
    return name in _ARRAY_VALUE_FIELD_NAMES


def is_element_id(key: str) -> bool:
    """Whether a key has the structure of an element ID."""
    return key.startswith(ID_PREFIX)


def unpack_widget_state_value(widget_state: WidgetState) -> Any:
    """What a widget's deserializer receives for `widget_state`, as the
    server hands the browser's values to the script: an array's items, a
    trigger's payload, JSON as its text; None for a cleared value."""
    field_name = widget_state.WhichOneof("value")
    if field_name is None:
        return None
    value = getattr(widget_state, field_name)
    if is_array_value_field_name(field_name):
        return list(value.data)
    if field_name == "string_trigger_value":
        return value.data if value.HasField("data") else None
    if field_name == "chat_input_value":
        # Its text, or None; its files and its recording, as the server
        # reads them: `(file_id, name, size, file_urls)`.
        def info(file: Any) -> tuple[Any, ...]:
            urls = (
                (
                    file.file_urls.file_id,
                    file.file_urls.upload_url,
                    file.file_urls.delete_url,
                )
                if file.HasField("file_urls")
                else None
            )
            return (file.file_id, file.name, file.size, urls)

        files = (
            [info(file) for file in value.file_uploader_state.uploaded_file_info]
            if value.HasField("file_uploader_state")
            else None
        )
        audio = (
            info(value.audio_file_info) if value.HasField("audio_file_info") else None
        )
        return (value.data if value.HasField("data") else None, files, audio)
    return value


def to_wire(widget_state: WidgetState) -> tuple[str, str | None, Any]:
    """`(widget_id, value_type, value)`, a browser's value as the server
    gives it to session state."""
    field_name = widget_state.WhichOneof("value")
    return (widget_state.id, field_name, unpack_widget_state_value(widget_state))


def from_wire(widget_id: str, kind: str | None, value: Any) -> WidgetState | None:
    """The `WidgetState` a browser sends for a value in the server's form,
    as `get_widget_states` lists them; None for a value no request can carry
    (an upload, a table, a chat message with its files)."""
    from blitnoi.proto.WidgetStates_pb2 import WidgetState  # noqa: PLC0415

    state = WidgetState()
    state.id = widget_id
    if kind is None:
        return state
    if is_array_value_field_name(kind):
        getattr(state, kind).data.extend(value or [])
    elif kind == "string_trigger_value":
        state.string_trigger_value.SetInParent()
        if value is not None:
            state.string_trigger_value.data = value
    elif kind in {
        "bool_value",
        "trigger_value",
        "double_value",
        "int_value",
        "string_value",
        "json_value",
        "json_trigger_value",
        "bytes_value",
    }:
        setattr(state, kind, value)
    else:
        return None
    return state
