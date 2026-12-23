# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Dataframe column selection shared by report and workbook exports."""

import pandas as pd
import pyarrow as pa
import pytest

from blitnoi import _report


@pytest.mark.parametrize(
    "index",
    [
        pd.RangeIndex(2, 10, 2, name="row"),
        pd.Index([10, 4, 9, 4], name="row"),
        pd.MultiIndex.from_tuples(
            [("a", 2), ("b", 3), ("a", 6), ("c", 6)], names=[None, "part"]
        ),
    ],
)
@pytest.mark.parametrize(
    "columns",
    [
        ["rank", "events", "score"],
        [12, 24, 36],
        pd.MultiIndex.from_tuples([("a", "x"), ("b", "y"), ("b", "z")]),
    ],
)
def test_projection_preserves_axes_and_settings(index, columns):
    source = pd.DataFrame(
        {
            "rank": pd.array([1, None, 9, 8], dtype="Int64"),
            "events": [[1, 2], [], [3], [4]],
            "score": pd.Categorical(["A", "B", "A", "C"]),
        },
        index=index,
    )
    source.columns = columns
    table = pa.Table.from_pandas(source).slice(1, 2)
    first, _, last = (str(column) for column in columns)
    config = {
        f"_pos:{index.nlevels}": {"label": "Position", "help": "rank info"},
        first: {"label": "Rank"},
        f"_pos:{index.nlevels + 1}": {"hidden": True},
    }
    full = table.to_pandas()
    for order, positions in (
        ([], [0, 2]),
        ([last, first, "unknown", last], [2, 0, 2]),
        (["unknown"], []),
    ):
        actual, settings = _report.shown_arrow_columns(table, config, order)
        expected = full.iloc[:, positions]
        expected.columns = ["Rank" if pos == 0 else columns[pos] for pos in positions]
        pd.testing.assert_frame_equal(actual, expected)
        assert settings == [
            {"label": "Rank", "help": "rank info"} if pos == 0 else {}
            for pos in positions
        ]


def test_projection_materializes_only_visible_fields_and_index():
    source = pd.DataFrame(
        {"visible": [1, 2], "hidden": [[1, 2], [3, 4]]},
        index=pd.Index(["first", "second"], name="label"),
    )
    table = pa.Table.from_pandas(source)

    class ProjectionOnly:
        schema = table.schema

        def select(self, names):
            assert names == ["visible", "label"]
            return table.select(names)

    actual, _ = _report.shown_arrow_columns(ProjectionOnly(), {}, ["visible"])
    pd.testing.assert_frame_equal(actual, source[["visible"]])


def test_duplicate_arrow_names_preserve_last_match_in_column_order():
    table = pa.Table.from_arrays(
        [pa.array([1]), pa.array([2]), pa.array([3])], names=["x", "x", "y"]
    )
    actual, _ = _report.shown_arrow_columns(table, {}, ["x"])
    assert actual.to_dict("list") == {"x": [2]}


def test_order_uses_logical_column_names_in_pandas_metadata():
    import json

    table = pa.Table.from_pandas(pd.DataFrame({"first": [1], "second": [2]}))
    metadata = table.schema.pandas_metadata
    metadata["columns"][1]["name"] = "logical name"
    table = table.replace_schema_metadata({b"pandas": json.dumps(metadata).encode()})
    actual, _ = _report.shown_arrow_columns(table, {}, ["logical name", "first"])
    assert list(actual.columns) == ["logical name", "first"]
    assert actual.iloc[0].tolist() == [2, 1]
