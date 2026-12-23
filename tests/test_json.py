# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The JSON of `blitnoi._json`: what orjson writes, and that the standard
library writes the same text where a platform has no orjson wheel."""

import dataclasses
import datetime
import importlib
import json
import sys
import uuid

import pytest

from blitnoi import _json

VALUES = [
    {},
    {"a": 1, "b": [1, 2.5, None, True], "c": {"d": "é → ø"}},
    [],
    [{"row": 3, "label": "Buy"}],
    {"origin": "abc", "op": "rerun", "user": None},
    {2: "int key", 2.5: "float key", True: "bool key", None: "none key"},
    "a string",
    3,
]


@pytest.fixture
def without_orjson(monkeypatch):
    """`blitnoi._json` as an install that could not get orjson has it."""
    monkeypatch.setitem(sys.modules, "orjson", None)
    yield importlib.reload(_json)
    monkeypatch.undo()
    importlib.reload(_json)


@pytest.mark.parametrize("value", VALUES)
def test_both_backends_write_the_same_text(value, without_orjson):
    assert without_orjson.dumps(value) == _json.dumps(value)
    assert without_orjson.dumpb(value) == _json.dumpb(value)


def test_the_text_is_compact_and_utf_8():
    assert _json.dumps({"a": 1, "b": ["é"]}) == '{"a":1,"b":["é"]}'
    assert _json.dumpb({"a": "é"}) == b'{"a":"\xc3\xa9"}'


def test_keys_are_sorted_on_demand():
    assert _json.dumps({"b": 1, "a": 2}) == '{"b":1,"a":2}'
    assert _json.dumps({"b": 1, "a": 2}, sort_keys=True) == '{"a":2,"b":1}'


def test_a_key_that_is_not_a_string_becomes_one():
    assert _json.dumps({1: "a", None: "b"}) == '{"1":"a","null":"b"}'
    with pytest.raises(TypeError):
        _json.dumps({(1, 2): "a tuple key"})


def test_a_date_and_a_dataclass_go_to_default():
    @dataclasses.dataclass
    class Point:
        x: int

    moment = datetime.datetime(2026, 9, 17, 10, 30)
    # `str`, as `json.dumps` gives it, not orjson's RFC 3339 of its own.
    assert _json.dumps({"at": moment}, default=str) == '{"at":"2026-09-17 10:30:00"}'
    assert _json.dumps(Point(1), default=str).endswith('Point(x=1)"')
    with pytest.raises(TypeError):
        _json.dumps({"at": moment})


def test_a_uuid_is_written_as_its_text():
    identifier = uuid.UUID(int=1)
    assert _json.dumps([identifier], default=str) == json.dumps(
        [identifier], default=str, separators=(",", ":")
    )


def test_text_and_bytes_both_parse():
    assert _json.loads('{"a": 1}') == _json.loads(b'{"a": 1}') == {"a": 1}


def test_a_parse_failure_is_a_json_decode_error():
    with pytest.raises(_json.JSONDecodeError) as error:
        _json.loads("{not json")
    assert isinstance(error.value, json.JSONDecodeError)
    assert isinstance(error.value, ValueError)
    assert error.value.pos == 1
