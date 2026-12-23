# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Wide chart preparation preserves pandas' column and row ordering."""

import numpy as np
import pandas as pd
import pytest

from blitnoi import _built_in_charts as charts


@pytest.mark.parametrize("count", [3, 40, 1000])
@pytest.mark.parametrize("aliases", [False, True])
def test_wide_preparation_matches_pandas(count, aliases):
    names = [f"series.[{i}]" if aliases else f"series-{i}" for i in range(count)]
    source = pd.DataFrame(np.arange(5 * count).reshape(5, count), columns=names)
    source.index = pd.date_range("2024-01-01", periods=5, name="day")
    # Reordered and repeated requests must retain their existing semantics.
    selected = [*reversed(names), names[0]]
    actual = charts._prep_data_fast(source, None, selected, None, None, None)
    expected = charts._prep_data_with_pandas(
        source.copy(), None, selected, None, None, None
    )
    pd.testing.assert_frame_equal(actual[0], expected[0])
    assert actual[1:] == expected[1:]


@pytest.mark.parametrize(
    "dtypes",
    [("int64", "int64"), ("int16", "float64"), ("uint32", "int32"), ("bool", "bool")],
)
@pytest.mark.parametrize("rows", [0, 7])
def test_melt_order_and_dtypes(dtypes, rows):
    source = pd.DataFrame(
        {
            "id": np.arange(rows),
            "a": np.arange(rows).astype(dtypes[0]),
            "b": np.arange(rows).astype(dtypes[1]),
            "order": np.arange(rows)[::-1],
        }
    )
    arrays = [charts._column_array(source, i) for i in range(len(source.columns))]
    ids, values = ["order", "id"], ["b", "a", "b", "id"]
    actual = charts._melt_fast(
        arrays, list(source.columns), ids, values, "value", "series"
    )
    expected = pd.melt(
        source, id_vars=ids, value_vars=values, var_name="series", value_name="value"
    )
    pd.testing.assert_frame_equal(actual, expected)


@pytest.mark.parametrize(
    "identifier",
    [
        pd.Categorical(["a", "b", "a"]),
        pd.date_range("2024-01-01", periods=3, tz="Europe/Paris")._values,
        pd.array([1, None, 3], dtype="Int64"),
    ],
)
def test_extension_identifiers(identifier):
    source = pd.DataFrame({"id": identifier, "a": [1, 2, 3], "b": [4, 5, 6]})
    actual = charts._melt_fast(
        [charts._column_array(source, i) for i in range(3)],
        list(source.columns),
        ["id"],
        ["b", "a"],
        "value",
        "series",
    )
    expected = pd.melt(
        source,
        id_vars=["id"],
        value_vars=["b", "a"],
        var_name="series",
        value_name="value",
    )
    pd.testing.assert_frame_equal(actual, expected)


def test_duplicate_names_keep_the_first_array():
    actual = charts._melt_fast(
        [np.array([1, 2]), np.array([3, 4]), np.array([99, 99]), np.array([5, 6])],
        ["id", "a", "a", "b"],
        ["id"],
        ["b", "a"],
        "value",
        "series",
    )
    assert actual.to_dict("list") == {
        "id": [1, 2, 1, 2],
        "series": ["b", "b", "a", "a"],
        "value": [5, 6, 3, 4],
    }


def test_unsupported_values_still_fall_back():
    assert (
        charts._melt_fast(
            [np.array([1, 2]), pd.array([1, None], dtype="Int64")],
            ["id", "a"],
            ["id"],
            ["a"],
            "value",
            "series",
        )
        is None
    )
    assert (
        charts._melt_fast([np.array([1])], ["id"], ["id"], ["id"], "value", "series")
        is None
    )
