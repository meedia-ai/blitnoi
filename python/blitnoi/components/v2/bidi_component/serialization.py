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
# `streamlit.components.v2.bidi_component.serialization` for Blitnoï.
"""The data components v2 get, and the state and events they send back, as
Streamlit 1.66 serializes them."""

from __future__ import annotations

import hashlib
import json  # what Streamlit also writes, byte for byte (see blitnoi._json)
import logging
from dataclasses import dataclass
from typing import Any

from blitnoi import _json
from blitnoi._context import AttributeDictionary
from blitnoi._dataframe_util import is_dataframe_like, to_arrow_bytes
from blitnoi.components.v2.bidi_component.constants import ARROW_REF_KEY

_LOGGER = logging.getLogger(__name__)


def calc_hash(value: bytes | str) -> str:
    """Streamlit's `calc_hash`: a 16-byte BLAKE2b digest, in hexadecimal."""
    data = value.encode("utf-8") if isinstance(value, str) else value
    hasher = hashlib.blake2b(digest_size=16, usedforsecurity=False)
    hasher.update(data)
    return hasher.hexdigest()


def _extract_dataframes_from_dict(
    data: dict[str, Any], arrow_blobs: dict[str, bytes]
) -> dict[str, Any]:
    """The dictionary, with its dataframes replaced by references to their
    Arrow tables, which go to `arrow_blobs`."""
    processed = {}
    for key, value in data.items():
        if is_dataframe_like(value):
            try:
                arrow_bytes = to_arrow_bytes(value)
                ref_id = calc_hash(arrow_bytes)
                arrow_blobs[ref_id] = arrow_bytes
                processed[key] = {ARROW_REF_KEY: ref_id}
            except Exception as e:  # noqa: BLE001
                _LOGGER.debug(
                    "Arrow serialization failed for key %r, keeping original value: %s",
                    key,
                    e,
                )
                processed[key] = value
        else:
            processed[key] = value
    return processed


def serialize_mixed_data(data: Any) -> Any:
    """Data that is a mapping, a list or a tuple: as JSON, or as JSON with
    Arrow tables, when a dictionary holds dataframes."""
    arrow_blobs: dict[str, bytes] = {}
    processed = (
        _extract_dataframes_from_dict(data, arrow_blobs)
        if isinstance(data, dict)
        else data
    )
    try:
        payload = json.dumps(processed)
    except TypeError:
        payload = json.dumps(str(processed))
    if arrow_blobs:
        return (payload, list(arrow_blobs.items()))
    return payload


def handle_deserialize(s: str | None) -> Any:
    """A JSON string, parsed; the string itself when it is not JSON."""
    if s is None:
        return None
    try:
        return _json.loads(s)
    except _json.JSONDecodeError:
        return s


def deserialize_trigger_list(s: str | None) -> list[Any] | None:
    """The events a component sent, as a list."""
    value = handle_deserialize(s)
    if value is None:
        return None
    if isinstance(value, list):
        return value
    return [value]


@dataclass
class BidiComponentSerde:
    """How a component's state goes between the browser (JSON) and Python
    (a flat mapping, with defaults for the missing keys)."""

    default: dict[str, Any] | None = None

    def deserialize(self, ui_value: str | dict[str, Any] | None) -> Any:
        if isinstance(ui_value, dict):
            deserialized = ui_value
        elif isinstance(ui_value, str):
            try:
                parsed = _json.loads(ui_value)
                deserialized = parsed if isinstance(parsed, dict) else {}
            except (_json.JSONDecodeError, TypeError) as e:
                _LOGGER.warning(
                    "Failed to deserialize component state from frontend: %s",
                    e,
                    exc_info=e,
                )
                deserialized = {}
        else:
            deserialized = {}
        if self.default is not None:
            for key, value in self.default.items():
                if key not in deserialized:
                    deserialized[key] = value
        return AttributeDictionary(deserialized)

    def serialize(self, value: Any) -> str:
        return json.dumps(value)
