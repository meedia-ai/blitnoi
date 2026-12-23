# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Numeric row additions preserve the scalar editor's values and metadata."""

import math
import warnings

import numpy as np
import pandas as pd
import pytest

from blitnoi import _data_editor as editor


def compare(monkeypatch, frame, rows, schema):
    actual, expected = frame.copy(), frame.copy()
    errors = []
    for output in (actual, expected):
        try:
            editor._apply_row_additions(output, rows, schema)
        except Exception as error:  # noqa: BLE001 (compare pandas errors too)
            errors.append((type(error), str(error)))
        else:
            errors.append(None)
        monkeypatch.setattr(editor, "_append_numeric_rows", lambda *_: False)
    assert errors[0] == errors[1]
    pd.testing.assert_frame_equal(actual, expected)
    assert type(actual.index) is type(expected.index)
    assert actual.attrs == expected.attrs
    return actual


def numeric_frame(dtypes=("int64", "float64", "bool"), index=None):
    if index is None:
        index = pd.RangeIndex(10, name="row")
    frame = pd.DataFrame(
        {str(i): np.zeros(len(index), dtype=dtype) for i, dtype in enumerate(dtypes)},
        index=index,
    )
    frame.columns.name = "column"
    frame.attrs = {"source": {"version": 1}}
    schema = {
        str(i): {"int64": "integer", "float64": "float", "bool": "boolean"}[dtype]
        for i, dtype in enumerate(dtypes)
    }
    rows = [
        {
            name: bool(row % 2)
            if kind == "boolean"
            else row / 7
            if kind == "float"
            else row
            for name, kind in schema.items()
        }
        for row in range(40)
    ]
    return frame, rows, schema


@pytest.mark.parametrize("count", [0, 1, 31, 32, 40])
@pytest.mark.parametrize(
    "dtypes",
    [
        ("int64",),
        ("float64",),
        ("bool",),
        ("int64", "float64", "bool"),
        ("int64", "int64"),
    ],
)
def test_numeric_additions(monkeypatch, count, dtypes):
    frame, rows, schema = numeric_frame(dtypes)
    result = compare(monkeypatch, frame, rows[:count], schema)
    assert len(result) == len(frame) + count


@pytest.mark.parametrize(
    "index",
    [
        pd.RangeIndex(10, 20),
        pd.RangeIndex(0, 19, 2, name="noncanonical-stop"),
        pd.RangeIndex(20, 0, -2, name="descending"),
        pd.RangeIndex(20, 1, -2),
        pd.RangeIndex(-100, -90),
        pd.RangeIndex(0),
        pd.Index([0, 2, 7], name="holes"),
        pd.Index(["a", "b"], name="labels"),
    ],
)
def test_index_semantics(monkeypatch, index):
    frame, rows, schema = numeric_frame(index=index)
    compare(monkeypatch, frame, rows, schema)


@pytest.mark.parametrize(
    "last",
    [
        {"0": None, "1": 1.0, "2": False},
        {"0": "3", "1": 1.0, "2": False},
        {"0": 2**63, "1": 1.0, "2": False},
        {"0": 3, "1": "bad", "2": False},
        {"0": 3, "1": 10**400, "2": False},
        {"0": 3, "1": 1.0, "2": "false"},
        {"0": 3},
        {"missing": 3},
        {"_index": 99, "0": 3, "1": 1.0, "2": False},
    ],
)
def test_fallback_preserves_partial_updates_and_errors(monkeypatch, last):
    frame, rows, schema = numeric_frame()
    schema["_index"] = "integer"
    rows[-1] = last
    before = frame.copy()
    assert not editor._append_numeric_rows(frame, rows, schema)
    pd.testing.assert_frame_equal(frame, before)
    compare(monkeypatch, frame, rows, schema)


@pytest.mark.parametrize(
    "dtype", ["Int64", "Float64", "float32", "uint64", "int8", "object"]
)
def test_other_dtypes_keep_scalar_inference(monkeypatch, dtype):
    frame = pd.DataFrame({"a": pd.Series([1, 2], dtype=dtype)})
    rows = [{"a": row} for row in range(40)]
    schema = {"a": "float" if "float" in dtype.lower() else "integer"}
    assert not editor._append_numeric_rows(frame, rows, schema)
    compare(monkeypatch, frame, rows, schema)


def test_limits_nan_and_infinity_keep_their_values(monkeypatch):
    frame, rows, schema = numeric_frame()
    for i, row in enumerate(rows):
        row["0"] = -(2**63) if i % 2 else 2**63 - 1
        row["1"] = [math.nan, math.inf, -math.inf, -0.0][i % 4]
    result = compare(monkeypatch, frame, rows, schema)
    assert int(result.iloc[-1, 0]) == -(2**63)


def test_parent_frame_and_existing_series_stay_unchanged():
    frame, rows, schema = numeric_frame()
    before = frame.copy()
    series = frame["0"]
    # The editor requests an independent copy. pandas 3 additionally supports
    # a shallow copy through its mandatory copy-on-write behavior.
    target = frame.copy(deep=int(pd.__version__.split(".", maxsplit=1)[0]) < 3)
    assert editor._append_numeric_rows(target, rows, schema)
    pd.testing.assert_frame_equal(frame, before)
    pd.testing.assert_series_equal(series, before["0"])
    assert len(target) == len(frame) + len(rows)


def test_empty_and_duplicate_columns_keep_scalar_errors(monkeypatch):
    for columns in ([], ["a", "a"]):
        with monkeypatch.context() as patch:
            frame = pd.DataFrame(np.zeros((3, len(columns))), columns=columns)
            compare(patch, frame, [{"a": 1}] * 40, {"a": "float"})


@pytest.mark.parametrize(
    ("dtype", "schema_kind", "value", "widened"),
    [
        ("bool", "boolean", None, "object"),
        ("int64", "integer", 2**63, "float64"),
        ("float32", "float", 1e300, "float64"),
    ],
)
def test_a_value_the_column_cannot_hold_widens_it_without_a_warning(
    dtype, schema_kind, value, widened
):
    # Streamlit's `df.loc` widens the column; pandas 3 warns that pandas 4
    # will refuse, which the editor keeps to itself.
    frame = pd.DataFrame({"a": np.zeros(2, dtype=dtype)})
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        editor._apply_row_additions(frame, [{"a": value}], {"a": schema_kind})
    assert len(frame) == 3
    assert frame["a"].dtype == widened
