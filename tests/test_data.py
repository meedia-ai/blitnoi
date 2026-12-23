# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Data formats and column configs, run in-process."""

import pytest

np = pytest.importorskip("numpy")
pd = pytest.importorskip("pandas")
pa = pytest.importorskip("pyarrow")

from blitnoi import _dataframe_util as data_util  # noqa: E402
from blitnoi._data import _column_config, _columns_json  # noqa: E402


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (None, "EMPTY"),
        (pd.DataFrame(), "PANDAS_DATAFRAME"),
        (np.array([1, 2]), "NUMPY_LIST"),
        (np.zeros((2, 2)), "NUMPY_MATRIX"),
        (pa.table({"a": [1]}), "PYARROW_TABLE"),
        (pd.Series([1]), "PANDAS_SERIES"),
        ([1, 2], "LIST_OF_VALUES"),
        ((1, 2), "TUPLE_OF_VALUES"),
        ({1, 2}, "SET_OF_VALUES"),
        ([{"a": 1}], "LIST_OF_RECORDS"),
        ([[1, 2]], "LIST_OF_ROWS"),
        ({"a": [1]}, "COLUMN_VALUE_MAPPING"),
        ({"a": {"x": 1}}, "COLUMN_INDEX_MAPPING"),
        ({"a": pd.Series([1])}, "COLUMN_SERIES_MAPPING"),
        ({"a": 1}, "KEY_VALUE_DICT"),
        ({}, "KEY_VALUE_DICT"),
    ],
)
def test_data_formats_are_streamlits(data, expected):
    assert data_util.data_format(data) == expected


def test_st_write_takes_dataframes_but_not_lists_or_dicts_for_dataframes():
    assert data_util.is_dataframe_like(pd.DataFrame())
    assert data_util.is_dataframe_like({"a": pd.Series([1])})
    assert not data_util.is_dataframe_like([1, 2])
    assert not data_util.is_dataframe_like({"a": 1})


def test_column_config_becomes_json_for_the_browser():
    config = _column_config({"a": "A", "b": None, 0: {"width": "small", "help": None}})

    assert _columns_json(config) == (
        '{"a": {"label": "A"}, "b": {"hidden": true}, "_pos:0": {"width": "small"}}'
    )


def test_large_arrow_stream_matches_native_writer_with_sliced_buffers():
    table = pa.table({"n": np.arange(140_000), "s": ["text"] * 140_000}).slice(5)
    table = table.replace_schema_metadata({b"key": b"value"})
    sink = pa.BufferOutputStream()
    with pa.RecordBatchStreamWriter(sink, table.schema) as writer:
        writer.write_table(table)
    assert data_util.arrow_table_bytes(table) == sink.getvalue().to_pybytes()


def test_table_delivers_rows_from_a_map_iterator():
    from blitnoi.testing.v1 import AppTest

    app = AppTest.from_string("""
import blitnoi as st
st.table(map(str, range(3)))
""").run()
    assert not app.exception
    assert app.table[0].value.iloc[:, 0].tolist() == ["0", "1", "2"]


@pytest.mark.skipif(
    not data_util._pyarrow_at_least(15), reason="requires the Arrow C stream protocol"
)
def test_table_delivers_rows_from_an_arrow_stream():
    from blitnoi.testing.v1 import AppTest

    app = AppTest.from_string("""
import blitnoi as st
import pyarrow as pa
batch = pa.record_batch({"x": [10, 20]})
st.table(pa.RecordBatchReader.from_batches(batch.schema, [batch]))
""").run()
    assert not app.exception
    assert app.table[0].value["x"].tolist() == [10, 20]


def test_table_index_visibility_follows_arrow_metadata():
    from blitnoi.testing.v1 import AppTest

    app = AppTest.from_string("""
import blitnoi as st
import pandas as pd
import pyarrow as pa

plain = pa.table({"x": [1, 2]})
st.table(plain)
st.table(plain, hide_index=False)
st.table(pa.Table.from_pandas(pd.DataFrame({"x": [1, 2]}, index=["a", "b"])))
""").run()
    assert not app.exception
    assert [table.proto.hide_index for table in app.table] == [True, False, False]


def test_a_placeholder_in_a_numeric_column_becomes_text():
    df = pd.DataFrame({"price": [1.5, "—", 3.0], "qty": [1, 2, 3]})

    table = data_util.pandas_to_arrow_table(df)

    assert pa.types.is_string(table.schema.field("price").type) or (
        pa.types.is_large_string(table.schema.field("price").type)
    )
    assert table.column("price").to_pylist() == ["1.5", "—", "3.0"]
    assert table.column("qty").to_pylist() == [1, 2, 3]


@pytest.mark.parametrize(("level", "traceback"), [("INFO", False), ("DEBUG", True)])
def test_the_arrow_fallback_logs_its_traceback_at_debug_only(caplog, level, traceback):
    import logging

    with caplog.at_level(getattr(logging, level), logger=data_util._LOGGER.name):
        data_util.pandas_to_arrow_table(pd.DataFrame({"price": [1.5, "—", 3.0]}))

    [record] = caplog.records
    assert record.levelname == "INFO"
    # The error is Arrow's, which Blitnoï's faster conversion words its own way.
    assert record.getMessage().startswith(
        "Converting Arrow-incompatible dataframe columns to strings or lists. "
        "Conversion error: "
    )
    assert bool(record.exc_info) is traceback
