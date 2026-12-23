# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Bulk pastes preserve scalar assignment, including its fallback behavior."""

import math

import numpy as np
import pandas as pd
import pytest

from blitnoi import _data_editor as editor


def assert_matches_scalar(monkeypatch, source, edits, schema):
    frames = [source.copy(), source.copy()]
    errors = []
    for position, frame in enumerate(frames):
        try:
            # Deletions give a new frame (Streamlit 1.67): the result counts.
            frames[position] = editor._apply_dataframe_edits(frame, edits, schema)
        except Exception as error:  # noqa: BLE001 (compare pandas' errors too)
            errors.append((type(error), str(error)))
        else:
            errors.append(None)
        monkeypatch.setattr(editor, "_apply_numeric_edits", lambda *_: False)
    actual, expected = frames
    assert errors[0] == errors[1]
    pd.testing.assert_frame_equal(actual, expected, check_index_type=True)
    return actual


@pytest.mark.parametrize(
    "dtype", ["int8", "uint8", "int64", "uint64", "float64", "bool"]
)
@pytest.mark.parametrize("count", [0, 1, 31, 32, 1000])
def test_numeric_pastes(monkeypatch, dtype, count):
    kind = (
        "boolean" if dtype == "bool" else "float" if dtype == "float64" else "integer"
    )
    source = pd.DataFrame({"a": np.zeros(1100, dtype=dtype), "untouched": "keep"})
    rows = {
        str(row): {"a": bool(row % 2) if dtype == "bool" else row % 100}
        for row in reversed(range(count))
    }
    result = assert_matches_scalar(
        monkeypatch, source, {"edited_rows": rows}, {"a": kind}
    )
    assert result["a"].iloc[:count].tolist() == [
        bool(row % 2) if dtype == "bool" else row % 100 for row in range(count)
    ]


def test_sparse_mixed_paste_with_duplicate_positions_and_shared_data(monkeypatch):
    source = pd.DataFrame(
        {"a": np.zeros(100, dtype="int64"), "b": np.zeros(100), "c": False},
        index=["duplicate"] * 100,
    )
    untouched = source.copy()
    # pandas 3 always uses copy-on-write; older supported versions need an
    # independent copy, just as the editor prepares before applying edits.
    shared = source.copy(deep=int(pd.__version__.split(".", maxsplit=1)[0]) < 3)
    rows = {i: {"a": i, "b": i / 7, "c": True} for i in range(40)}
    rows["0"] = {"a": 71}
    rows[-100] = {"a": 72, "b": math.nan}
    schema = {"a": "integer", "b": "float", "c": "boolean"}
    assert editor._apply_numeric_edits(shared, rows, schema)
    pd.testing.assert_frame_equal(source, untouched)
    result = assert_matches_scalar(monkeypatch, source, {"edited_rows": rows}, schema)
    pd.testing.assert_frame_equal(shared, result)
    assert result.iloc[0, 0] == 72


@pytest.mark.parametrize(
    ("dtype", "kind", "last"),
    [
        ("int8", "integer", 128),
        ("uint8", "integer", -1),
        ("int64", "integer", 2**63),
        ("uint64", "integer", 2**64),
        ("float64", "float", 10**400),
        ("float64", "float", "3.25"),
        ("float64", "float", "invalid"),
        ("int64", "integer", None),
        ("int64", "integer", 2.75),
        ("bool", "boolean", "false"),
        ("Float64", "float", None),
        ("Int64", "integer", None),
        ("float32", "float", 3.25),
        ("object", "integer", [1]),
    ],
)
def test_conversions_and_overflows_retain_scalar_behavior(
    monkeypatch, dtype, kind, last
):
    source = pd.DataFrame({"a": pd.Series([0] * 40, dtype=dtype)})
    rows = {i: {"a": i % 2} for i in range(32)}
    rows[31]["a"] = last
    assert not editor._apply_numeric_edits(source, rows, {"a": kind})
    assert not source["a"].any()  # Validation never applies a partial batch.
    assert_matches_scalar(monkeypatch, source, {"edited_rows": rows}, {"a": kind})


@pytest.mark.parametrize("last", [{"missing": 1}, {"_index": 1}, {"a": "12"}])
def test_fallback_after_valid_edits(monkeypatch, last):
    source = pd.DataFrame({"a": np.zeros(40, dtype="int64")})
    rows = {i: {"a": i} for i in range(32)}
    rows[31] = last
    assert_matches_scalar(
        monkeypatch,
        source,
        {"edited_rows": rows},
        {"a": "integer", "_index": "integer"},
    )


@pytest.mark.parametrize("last_row", [40, -41, "bad", 1.5])
def test_row_errors_and_conversions(monkeypatch, last_row):
    source = pd.DataFrame({"a": np.zeros(40, dtype="int64")})
    rows = {i: {"a": i} for i in range(32)}
    rows[last_row] = {"a": 99}
    assert_matches_scalar(monkeypatch, source, {"edited_rows": rows}, {"a": "integer"})


def test_edits_precede_deletions_and_additions(monkeypatch):
    source = pd.DataFrame({"a": np.zeros(50, dtype="int64")})
    edits = {
        "edited_rows": {i: {"a": i + 1} for i in range(40)},
        "deleted_rows": [1, 5, 10],
        "added_rows": [{"a": 101}, {"a": 102}],
    }
    result = assert_matches_scalar(monkeypatch, source, edits, {"a": "integer"})
    assert result["a"].iloc[-2:].tolist() == [101, 102]


@pytest.mark.parametrize("dtype", ["int8", "uint8", "int64", "uint64"])
def test_integer_limits_keep_their_exact_values(monkeypatch, dtype):
    limits = np.iinfo(dtype)
    source = pd.DataFrame({"a": np.zeros(40, dtype=dtype)})
    rows = {i: {"a": limits.min if i % 2 else limits.max} for i in range(32)}
    result = assert_matches_scalar(
        monkeypatch, source, {"edited_rows": rows}, {"a": "integer"}
    )
    assert int(result.iloc[0, 0]) == limits.max
    assert int(result.iloc[1, 0]) == limits.min


def test_random_numeric_pastes(monkeypatch):
    rng = np.random.default_rng(742)
    source = pd.DataFrame(rng.normal(size=(1000, 8)))
    source.columns = [str(i) for i in source.columns]
    schema = dict.fromkeys(source.columns, "float")
    rows = {
        int(row): {
            str(col): float(rng.normal())
            for col in rng.choice(8, size=4, replace=False)
        }
        for row in rng.choice(1000, size=200, replace=False)
    }
    assert_matches_scalar(monkeypatch, source, {"edited_rows": rows}, schema)


@pytest.mark.parametrize(
    ("index", "kind"),
    [
        (pd.RangeIndex(150, 250, 2), "integer"),
        (pd.RangeIndex(70, -30, -2), "integer"),
        (pd.Index(np.zeros(50, dtype="int8")), "integer"),
        (pd.Index(np.zeros(50, dtype="uint64")), "integer"),
        (pd.Index(np.zeros(50)), "float"),
        (pd.Index(np.zeros(50, dtype="bool")), "boolean"),
    ],
)
def test_bulk_row_labels_and_cells(monkeypatch, index, kind):
    source = pd.DataFrame(
        {"a": np.zeros(len(index), dtype=int)}, index=index.rename("id")
    )
    original_index = source.index.copy(deep=True)
    rows = {
        str(i): {"_index": bool(i % 2) if kind == "boolean" else i, "a": i + 1}
        for i in reversed(range(40))
    }
    rows[0] = {"_index": rows["1"]["_index"]}
    if index.dtype == np.dtype("uint64"):
        rows[0]["_index"] = 2**64 - 1
    result = assert_matches_scalar(
        monkeypatch, source, {"edited_rows": rows}, {"a": "integer", "_index": kind}
    )
    assert not isinstance(result.index, pd.RangeIndex)
    assert result.index[0] == rows[0]["_index"]
    pd.testing.assert_index_equal(source.index, original_index)


@pytest.mark.parametrize("last", [0, -1, "unparseable"])
def test_range_index_idempotent_and_scalar_edits(monkeypatch, last):
    source = pd.DataFrame({"a": range(50)})
    rows = {str(i): {"_index": i} for i in range(40)}
    if last == -1:
        rows[-1] = {"_index": 6}
    elif last:
        rows["15"] = {"_index": last}
    assert_matches_scalar(
        monkeypatch, source, {"edited_rows": rows}, {"_index": "integer"}
    )


@pytest.mark.parametrize(
    "dtype", ["int64", "float64", "bool", "string", "object", "range", "extreme_range"]
)
def test_index_signature_matches_whole_index(monkeypatch, dtype):
    if dtype == "extreme_range":
        index = pd.RangeIndex(2**63 - 120, 2**63 + 40, 2)
    elif dtype == "range":
        index = pd.RangeIndex(150, -30, -2)
    elif dtype in {"string", "object"}:
        labels = ["a", None, "a", "b", None, None] * 15
        if dtype == "object":
            labels[2:4] = [1, "1"]
        index = pd.Index(labels, dtype=dtype)
    else:
        index = pd.Index(np.arange(90).astype(dtype))
    frame = pd.DataFrame(index=index)

    def signature():
        return editor._data_signature(frame, "PANDAS_DATAFRAME", (), {}, False, [])

    expected = signature()
    monkeypatch.setattr(editor, "_INDEX_HASH_BLOCK_SIZE", 2)
    assert signature() == expected


def test_index_signature_discards_partial_hash_on_fallback(monkeypatch):
    frame = pd.DataFrame(index=pd.RangeIndex(10, 30))
    real_hash = pd.util.hash_pandas_object

    def sometimes_fails(chunk, index):
        if chunk[0] == 10 and len(chunk) < len(frame):
            return real_hash(chunk, index=index)
        raise TypeError

    monkeypatch.setattr(pd.util, "hash_pandas_object", sometimes_fails)
    expected = editor._data_signature(frame, "PANDAS_DATAFRAME", (), {}, False, [])
    monkeypatch.setattr(editor, "_INDEX_HASH_BLOCK_SIZE", 2)
    assert (
        editor._data_signature(frame, "PANDAS_DATAFRAME", (), {}, False, []) == expected
    )
