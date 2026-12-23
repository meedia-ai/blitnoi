# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Sparsified multi-level labels in st.table, a Blitnoï extension
(docs/specs/speci_issue_5370.md): the values, pandas' rule, the CSS, and
what AppTest shows."""

import math

import numpy as np
import pandas as pd
import pytest

import blitnoi as bn
from blitnoi import _blitnoi_fields, _lazy_dataframe, _sparsify
from blitnoi.errors import StreamlitAPIException
from blitnoi.testing.v1 import AppTest


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, False),
        (False, False),
        (True, True),
        ("index", "index"),
        ("columns", "columns"),
    ],
)
def test_values(value, expected):
    assert _sparsify.normalize(value) == expected
    assert type(_sparsify.normalize(value)) is type(expected)


@pytest.mark.parametrize("value", [1, 0, "both", "rows", "Index"])
def test_other_values_are_refused(value):
    with pytest.raises(StreamlitAPIException) as info:
        _sparsify.normalize(value)

    assert str(info.value) == (
        "Invalid `sparsify` value. Supported values: True, False, None, "
        "'index', 'columns'."
    )
    assert info.value.error_id == "sparsify-invalid-value"


def pandas_hidden_rows(frame):
    body = frame.style._translate(True, True)["body"]
    return [
        [not cell["is_visible"] for cell in row if "row_heading" in cell["class"]]
        for row in body
    ]


def pandas_hidden_columns(frame):
    head = frame.style._translate(True, True)["head"]
    levels = [
        [not cell["is_visible"] for cell in row if "col_heading" in cell["class"]]
        for row in head
    ]
    return [list(column) for column in zip(*levels, strict=True)]


@pytest.mark.parametrize(
    "tuples",
    [
        [
            ("a", "x", 1),
            ("a", "x", 2),
            ("b", "x", 1),
            (math.nan, "y", 1),
            (math.nan, "y", 2),
        ],
        [("a", "x"), ("a", "x"), ("a", "y")],
        [("one", "a"), ("one", "b"), ("three", "a"), ("two", "a"), ("two", "b")],
    ],
)
def test_rows_hide_what_pandas_hides(tuples):
    frame = pd.DataFrame(
        {"v": range(len(tuples))}, index=pd.MultiIndex.from_tuples(tuples)
    )

    assert _sparsify.suppressed(list(frame.index)) == pandas_hidden_rows(frame)


def test_headers_hide_what_pandas_hides():
    columns = pd.MultiIndex.from_product(
        [["Decision Tree", "Regression"], ["Tumour", "Non-Tumour"]]
    )
    frame = pd.DataFrame([[1, 2, 3, 4]], columns=columns)

    assert _sparsify.suppressed(list(frame.columns)) == pandas_hidden_columns(frame)


@pytest.mark.parametrize(
    "index",
    [
        pd.MultiIndex.from_arrays([[], [], []]),
        pd.MultiIndex.from_tuples([("a", "x")]),
        pd.MultiIndex.from_arrays([["a", "a", "b"]]),
        pd.MultiIndex.from_tuples(
            [("a", "x", 1), ("a", "x", 2), ("b", "x", 3), ("a", "x", 4)]
        ),
        pd.MultiIndex.from_tuples(
            [(None, "x", 1), (math.nan, "x", 1), ("a", None, 2), ("a", None, 3)]
        ),
        pd.MultiIndex.from_arrays(
            [
                pd.Categorical(["b", "b", None, None, "a"], categories=["a", "b", "c"]),
                [1, 2, 1, 2, 1],
            ]
        ),
        pd.MultiIndex.from_arrays(
            [
                pd.to_datetime(["2026-01-01", "2026-01-01", None, None], utc=True),
                [1, 2, 1, 2],
            ]
        ),
        pd.MultiIndex.from_product(
            [pd.period_range("2026-01", periods=2, freq="M"), [1, 2]]
        ),
        pd.MultiIndex(
            levels=[pd.Index([("a", 1), ("b", 2)], tupleize_cols=False), [1, 2]],
            codes=[[0, 0, 1, 1], [0, 1, 0, 1]],
        ),
        pd.MultiIndex(
            levels=[["same", "same"], [1, 2]],
            codes=[[0, 1, 0], [0, 1, 0]],
            verify_integrity=False,
        ),
        pd.MultiIndex(
            levels=[[math.nan, "a"], [1, 2]],
            codes=[[0, -1, 0, 1], [0, 1, 0, 1]],
            verify_integrity=False,
        ),
    ],
)
def test_index_codes_hide_the_same_labels_as_value_comparisons(index):
    hidden = _sparsify._suppressed_index(index)
    expected = [row[:-1] for row in _sparsify.suppressed(list(index))]
    assert hidden[:-1].tolist() == expected
    assert not hidden[-1].any()


def test_index_codes_preserve_unsorted_and_missing_group_boundaries():
    rng = np.random.default_rng(42)
    for levels in range(2, 6):
        codes = [rng.integers(-1, 3, size=200) for _ in range(levels)]
        index = pd.MultiIndex(levels=[list("abc")] * levels, codes=codes)
        expected = [row[:-1] for row in _sparsify.suppressed(list(index))]
        assert _sparsify._suppressed_index(index)[:-1].tolist() == expected


def test_rules_do_not_materialize_multiindex_tuples():
    index = pd.MultiIndex.from_product([list("ab"), range(100)])
    columns = pd.MultiIndex.from_product([list("AB"), range(10)])
    frame = pd.DataFrame(
        np.empty((len(index), len(columns))), index=index, columns=columns
    )
    assert "_values" not in index._cache
    assert "_values" not in columns._cache
    assert _sparsify.rules(frame, "u", rows=True, columns=True)
    assert "_values" not in index._cache
    assert "_values" not in columns._cache


FRAME = pd.DataFrame(
    [[1, 2, 3, 4]] * 3,
    index=pd.MultiIndex.from_tuples([("a", "x"), ("a", "y"), ("b", "x")]),
    columns=pd.MultiIndex.from_product([["A", "B"], ["u", "v"]]),
)


def test_the_rules_of_the_rows():
    rules = _sparsify.rules(FRAME, "u", rows=True, columns=False)

    assert rules == (
        "#T_u_level0_row1, #T_u_level0_row1 * { color: transparent !important; }\n"
        "#T_u_level0_row0 { vertical-align: top; }\n"
        "#T_u_level0_row0 { border-bottom: none; }"
    )


def test_the_rules_of_the_headers():
    rules = _sparsify.rules(FRAME, "u", rows=False, columns=True)

    heading = "#T_u .col_heading.level0.col"
    assert (
        f"{heading}1, {heading}1 *, {heading}3, {heading}3 * "
        "{ color: transparent !important; }"
    ) in rules
    assert f"{heading}0, {heading}2 {{ border-right: none; }}" in rules
    assert "level1" not in rules
    assert "st-emotion-cache" not in rules


def test_single_level_labels_are_left_alone():
    frame = pd.DataFrame({"v": [1, 1]}, index=["a", "a"])

    assert _sparsify.rules(frame, "u", rows=True, columns=True) == ""


SCRIPT = """\
import pandas as pd
import blitnoi as bn

frame = pd.DataFrame(
    [[1, 2, 3, 4]] * 3,
    index=pd.MultiIndex.from_tuples([("a", "x"), ("a", "y"), ("b", "x")]),
    columns=pd.MultiIndex.from_product([["A", "B"], ["u", "v"]]),
)
bn.table(frame, sparsify="index")
bn.table(frame)
bn.table(frame.style.format("{:.1f}"), sparsify=True)
bn.table(frame, sparsify=True, hide_index=True)
"""


def test_apptest_tells_the_value_and_keeps_every_label():
    at = AppTest.from_string(SCRIPT).run()

    assert [table.sparsify for table in at.table] == ["index", False, True, True]
    pd.testing.assert_frame_equal(at.table[0].value, at.table[1].value)


def test_without_sparsify_the_table_has_no_styler():
    at = AppTest.from_string(SCRIPT).run()

    assert at.table[1].proto.arrow_data.styler.uuid == ""
    assert at.table[0].proto.arrow_data.styler.uuid != ""


def test_a_styler_keeps_its_rules_first():
    at = AppTest.from_string(SCRIPT).run()

    styles = at.table[2].proto.arrow_data.styler.styles
    assert styles.index("/* blitnoi sparsify: True */") >= 0
    assert "col_heading.level0.col1" in styles


def test_hidden_parts_are_left_alone():
    at = AppTest.from_string(SCRIPT).run()

    styles = at.table[3].proto.arrow_data.styler.styles
    assert "_row" not in styles
    assert "col_heading" in styles


# st.dataframe (docs/specs/speci_issue_5370.md, second step).

GRID_FRAME = pd.DataFrame(
    {"v": [4, 1, 3, 2]},
    index=pd.MultiIndex.from_tuples([("a", "x"), ("a", "y"), ("b", "x"), ("b", "y")]),
)
GRID_APP = """
import pandas as pd
import blitnoi as bn

df = pd.DataFrame(
    {"v": [4, 1, 3, 2]},
    index=pd.MultiIndex.from_tuples([("a", "x"), ("a", "y"), ("b", "x"), ("b", "y")]),
)
"""


@pytest.mark.parametrize(
    ("value", "expected", "sent"),
    [
        (True, True, "all"),
        ("index", "index", "index"),
        ("columns", "columns", "columns"),
        (False, False, None),
        (None, False, None),
    ],
)
def test_dataframes_send_the_labels_to_sparsify(value, expected, sent):
    at = AppTest.from_string(GRID_APP + f"bn.dataframe(df, sparsify={value!r})").run()

    assert at.dataframe[0].sparsify == expected
    assert _blitnoi_fields.string(at.dataframe[0].proto, 1001) == sent


def test_without_sparsify_the_dataframe_is_streamlit_s():
    at = AppTest.from_string(
        GRID_APP + "bn.dataframe(df)\nbn.dataframe(df, sparsify=False)"
    ).run()

    first, second = (element.proto.SerializeToString() for element in at.dataframe)
    assert first == second
    assert _blitnoi_fields.string(at.dataframe[0].proto, 1001) is None


def test_dataframes_refuse_other_values():
    with pytest.raises(StreamlitAPIException) as info:
        bn.dataframe(GRID_FRAME, sparsify="rows")

    assert info.value.error_id == "sparsify-invalid-value"


def test_lazy_dataframes_cannot_be_sparsified():
    with pytest.raises(StreamlitAPIException) as info:
        bn.dataframe(GRID_FRAME, lazy=True, sparsify="index")

    assert str(info.value) == (
        "`lazy=True` is not supported with `sparsify`. Set `lazy=False` or "
        "`sparsify=False`."
    )
    assert info.value.error_id == "lazy-sparsify-unsupported"


def test_sparsified_dataframes_load_every_row(monkeypatch):
    asked = []
    resolve = _lazy_dataframe.resolve_lazy_source
    monkeypatch.setattr(
        _lazy_dataframe,
        "resolve_lazy_source",
        lambda data, lazy, **fields: (
            asked.append(lazy),
            resolve(data, lazy, **fields),
        )[1],
    )

    bn.dataframe(GRID_FRAME, sparsify="index")
    bn.dataframe(GRID_FRAME, sparsify=True, lazy=False)
    bn.dataframe(GRID_FRAME)

    assert asked == [False, False, None]


def test_sparsify_leaves_the_widget_alone():
    at = AppTest.from_string(
        GRID_APP + "bn.dataframe(df, key='grid', on_select='rerun', "
        "sparsify='index' if bn.checkbox('Sparse') else False)"
    ).run()
    widget = at.dataframe[0].proto.id

    at.checkbox[0].check().run()

    assert at.dataframe[0].sparsify == "index"
    assert at.dataframe[0].proto.id == widget


def test_css_only_styler_has_bufferless_display_columns_and_preserves_axes():
    import pyarrow as pa

    index = pd.MultiIndex.from_tuples([("a", 1), ("a", 2), ("b", 1)])
    columns = pd.MultiIndex.from_product([["first", "second"], [1, 2]])
    frame = pd.DataFrame(1, index=index, columns=columns)
    fields = _sparsify.styler_fields(
        frame, {"styler_uuid": None}, "bench", True, rows=True, columns=True
    )
    table = pa.ipc.open_stream(fields["styler_display_values"]).read_all()
    for values in table.columns[: len(columns)]:
        assert pa.types.is_null(values.type)
        assert values.nbytes == 0
    shown = table.to_pandas()
    pd.testing.assert_index_equal(shown.index, index)
    pd.testing.assert_index_equal(shown.columns, columns)
    assert shown.isna().all().all()
