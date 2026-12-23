# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""JSON as Blitnoï reads and writes it: orjson where it is installed, and the
standard library where it is not.

`loads` is orjson's, which reads bytes and text alike and raises a
`json.JSONDecodeError`, so every caller and every `except` clause reads the
same as before. It reads an integer that 64 bits cannot hold as a float,
where the standard library keeps every digit; nothing Blitnoï parses -- a
browser's widget state, a cookie, a config option, a chart's own spec --
carries one.

`dumps` is not the standard library's, on two counts. It writes compact JSON
(`{"a":1}`) where `json.dumps` spaces its separators (`{"a": 1}`), and it
writes non-finite numbers as null where `json.dumps` writes the `NaN` and
`Infinity` that no JSON parser reads. Both are fine for the texts that are
Blitnoï's own -- a message between replicas, a cookie, a run's margins, the
payload of an exported page -- and none of them are for a text Streamlit
also writes: an `st.json` body, a chart's spec, a widget's state and a
column's configuration keep `json.dumps`, so that a delta stays what
Streamlit's frontend, and the parity tests, expect byte for byte.

orjson is optional, the `fast` extra: it refuses to build for free-threaded
Python. The two backends write the same text, so an install without it
behaves as one with it does, only slower. One exception: orjson refuses an
integer beyond 64 bits, which the standard library writes; a caller that
must refuse it checks it itself.
"""

from __future__ import annotations

import json as _stdlib
from collections.abc import Callable
from typing import Any

try:
    import orjson as _orjson
except ImportError:  # pragma: no cover - installed with the `fast` extra
    _orjson = None  # type: ignore[assignment]

JSONDecodeError = _stdlib.JSONDecodeError

if _orjson is not None:
    # What orjson does not take on by itself and `json.dumps` does: keys that
    # are not strings become strings, and a date or a dataclass goes to
    # `default` instead of being written as orjson would write it.
    _OPTIONS = (
        _orjson.OPT_NON_STR_KEYS
        | _orjson.OPT_PASSTHROUGH_DATACLASS
        | _orjson.OPT_PASSTHROUGH_DATETIME
    )
    _SORTED = _OPTIONS | _orjson.OPT_SORT_KEYS

    # `orjson.JSONDecodeError` is a `json.JSONDecodeError`, with its `pos`.
    loads = _orjson.loads

    def dumpb(
        value: Any,
        *,
        default: Callable[[Any], Any] | None = None,
        sort_keys: bool = False,
    ) -> bytes:
        """The value as UTF-8 JSON, for a caller that encodes it anyway."""
        return _orjson.dumps(value, default, _SORTED if sort_keys else _OPTIONS)  # ty: ignore[missing-union-attribute]

    def dumps(
        value: Any,
        *,
        default: Callable[[Any], Any] | None = None,
        sort_keys: bool = False,
    ) -> str:
        return _orjson.dumps(  # ty: ignore[missing-union-attribute]
            value, default, _SORTED if sort_keys else _OPTIONS
        ).decode()

else:  # pragma: no cover - tests/test_json.py runs it without orjson
    loads = _stdlib.loads

    def dumps(
        value: Any,
        *,
        default: Callable[[Any], Any] | None = None,
        sort_keys: bool = False,
    ) -> str:
        return _stdlib.dumps(
            value,
            default=default,
            sort_keys=sort_keys,
            ensure_ascii=False,
            separators=(",", ":"),
        )

    def dumpb(
        value: Any,
        *,
        default: Callable[[Any], Any] | None = None,
        sort_keys: bool = False,
    ) -> bytes:
        """The value as UTF-8 JSON, for a caller that encodes it anyway."""
        return dumps(value, default=default, sort_keys=sort_keys).encode("utf-8")
