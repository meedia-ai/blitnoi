# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The display values of a pandas Styler, built at once from its body
(`_dataframe_util._display_values`), are the same bytes as the conversion
and overwrite they replace, whatever the frame and the Styler."""

import numpy as np
import pandas as pd
import pytest

from blitnoi import _dataframe_util as du


def _reference(df, styles):
    """The former implementation: every cell converted to a string, then
    the body's display values written over them, column by column."""
    from collections import defaultdict
    from enum import Enum

    new_df = df.astype(str)
    updates: defaultdict[int, dict[int, str]] = defaultdict(dict)
    for row in styles.get("body", []):
        for cell in row:
            match = du._CELL_ID.match(cell.get("id") or "")
            if not match:
                continue
            row_index, column_index = (int(group) for group in match.groups())
            value = cell.get("display_value")
            updates[column_index][row_index] = str(
                value.value if isinstance(value, Enum) else value
            )
    for column_index, values in updates.items():
        new_df.iloc[list(values), column_index] = list(values.values())
    return new_df


N = 7
FRAMES = {
    "mixed": lambda: pd.DataFrame(
        {
            "f": [1.5, np.nan, 3.0, 4.25, 5.0, 6.0, 7.0],
            "i": range(N),
            "s": list("abcdefg"),
            "b": [True, False] * 3 + [True],
            "l": [["x", "y"]] * N,
            "d": pd.date_range("2026-01-01", periods=N),
            "c": pd.Categorical(list("aabbccd")),
            "o": [1, "two", 3.0, None, {"k": 1}, (1, 2), b"bytes"],
        }
    ),
    "multiindex": lambda: pd.DataFrame(
        np.arange(N * 3, dtype=float).reshape(N, 3),
        index=pd.MultiIndex.from_tuples(
            [(i // 2, i) for i in range(N)], names=["g", "i"]
        ),
        columns=pd.MultiIndex.from_tuples([("x", 1), ("x", 2), ("y", 1)]),
    ),
    "empty": lambda: pd.DataFrame(
        {"a": pd.Series([], dtype=float), "b": pd.Series([], dtype=str)}
    ),
    "one cell": lambda: pd.DataFrame({"a": [0.1]}),
    "string index": lambda: pd.DataFrame({"a": [1, 2, 3]}, index=["x", "y", "z"]),
    "no columns": lambda: pd.DataFrame(index=[1, 2]),
}


def _stylers(df):
    first = [df.columns[0]] if len(df.columns) else []
    if first:
        yield (
            "map subset",
            df.style.map(lambda v: "background-color: red", subset=first),
        )
        yield (
            "apply all",
            df.style.apply(
                lambda col: ["color: blue" if i % 2 else "" for i in range(len(col))]
            ),
        )
    yield "format", df.style.format(precision=2, na_rep="-")
    if first and df.dtypes.iloc[0].kind == "f":
        yield "format subset", df.style.format("{:.1f}", subset=first)
    if len(df) > 2:
        yield "hide rows", df.style.hide(subset=df.index[:2], axis=0)
    if first and not isinstance(df.columns, pd.MultiIndex):
        yield "hide cols", df.style.hide(subset=first, axis=1)
    yield (
        "caption and table styles",
        df.style.set_caption("cap").set_table_styles(
            [{"selector": "th", "props": [("color", "red")]}]
        ),
    )
    yield "plain", df.style


@pytest.mark.parametrize("trim", [None, 3], ids=["whole", "trimmed to 3 rows"])
@pytest.mark.parametrize("frame", list(FRAMES))
def test_display_values_match_the_conversion_they_replace(frame, trim):
    pd.set_option("styler.render.max_rows", trim)
    try:
        compared = 0
        for name, styler in _stylers(FRAMES[frame]()):
            styler.set_uuid("fixed")
            df = styler.data
            styler._compute()
            styles = styler._translate(False, False)
            expected = _reference(df, styles)
            actual = du._display_values(df, styles)
            pd.testing.assert_frame_equal(actual, expected)
            assert du.pandas_to_arrow_bytes(actual) == du.pandas_to_arrow_bytes(
                expected
            ), name
            compared += 1
        assert compared >= 3
    finally:
        pd.set_option("styler.render.max_rows", None)


def test_out_of_order_cells_do_not_stringify_overridden_input():
    class NeverShown:
        def __str__(self):
            raise AssertionError("the Styler supplies every display value")

    df = pd.DataFrame([[NeverShown(), NeverShown()]], columns=["x", "x"])
    body = [
        [
            {"id": "row0_col1", "display_value": "second"},
            {"id": "row0_col0", "display_value": "first"},
        ]
    ]
    actual = du._display_values(df, {"body": body})
    assert actual.iloc[0].tolist() == ["first", "second"]
    assert actual.columns.equals(df.columns)
