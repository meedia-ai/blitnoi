# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Blitnoï's own protobuf fields (crates/blitnoi-proto/proto/blitnoi), read from
a Streamlit message, whose Python class keeps them as unknown fields."""

from __future__ import annotations

from typing import Any, cast


def _varint(data: bytes, at: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        byte = data[at]
        at += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, at
        shift += 7


def string(message: Any, number: int) -> str | None:
    """The string field `number` of the message, None if unset."""
    found = _field(message, number)
    return None if found is None else found.decode()


def varint(message: Any, number: int) -> int | None:
    """The integer field `number` of the message, None if unset."""
    return cast("int | None", _field(message, number))


def _field(message: Any, number: int) -> Any:
    data = message.SerializeToString()
    found = None
    at = 0
    while at < len(data):
        key, at = _varint(data, at)
        wire = key & 7
        if wire == 0:
            value, at = _varint(data, at)
            if key >> 3 == number:
                found = value
        elif wire == 1:
            at += 8
        elif wire == 5:
            at += 4
        elif wire == 2:
            length, at = _varint(data, at)
            if key >> 3 == number:
                found = data[at : at + length]
            at += length
        else:
            raise ValueError(f"unexpected wire type {wire}")
    return found
