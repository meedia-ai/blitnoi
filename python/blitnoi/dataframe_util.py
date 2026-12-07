# Copyright (c) Streamlit Inc. (2018-2022) Snowflake Inc. (2022-2026)
# Copyright (c) 2026 meeDIA
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Adapted from Streamlit 1.66's `streamlit.dataframe_util` for Blitnoï.
"""`streamlit.dataframe_util`'s `DataFormat` and `determine_data_format`,
which tests of data elements use, and `convert_anything_to_pandas_df`,
which component packages import (docs/specs/streamlit_imports.md)."""

from __future__ import annotations

from enum import Enum, auto
from typing import Any

from blitnoi import _dataframe_util


class DataFormat(Enum):
    """The formats of data that Streamlit's data elements tell apart."""

    UNKNOWN = auto()
    EMPTY = auto()
    COLUMN_INDEX_MAPPING = auto()
    COLUMN_SERIES_MAPPING = auto()
    COLUMN_VALUE_MAPPING = auto()
    DASK_OBJECT = auto()
    DBAPI_CURSOR = auto()
    DUCKDB_RELATION = auto()
    KEY_VALUE_DICT = auto()
    LIST_OF_RECORDS = auto()
    LIST_OF_ROWS = auto()
    LIST_OF_VALUES = auto()
    MODIN_OBJECT = auto()
    NUMPY_LIST = auto()
    NUMPY_MATRIX = auto()
    PANDAS_ARRAY = auto()
    PANDAS_DATAFRAME = auto()
    PANDAS_INDEX = auto()
    PANDAS_SERIES = auto()
    PANDAS_STYLER = auto()
    POLARS_DATAFRAME = auto()
    POLARS_LAZYFRAME = auto()
    POLARS_SERIES = auto()
    PYARROW_ARRAY = auto()
    PYARROW_TABLE = auto()
    PYSPARK_OBJECT = auto()
    SET_OF_VALUES = auto()
    SNOWPANDAS_OBJECT = auto()
    SNOWPARK_OBJECT = auto()
    TUPLE_OF_VALUES = auto()
    XARRAY_DATASET = auto()
    XARRAY_DATA_ARRAY = auto()


def determine_data_format(input_data: Any) -> DataFormat:
    """The format of `input_data`, as Streamlit determines it."""
    return DataFormat[_dataframe_util.data_format(input_data)]


def convert_anything_to_pandas_df(
    data: Any,
    max_unevaluated_rows: int = _dataframe_util._MAX_UNEVALUATED_ROWS,
    ensure_copy: bool = False,
) -> Any:
    """`data` as a pandas DataFrame, as Streamlit converts what its data
    elements take; streamlit-pivot imports it."""
    return _dataframe_util.to_pandas(data, max_unevaluated_rows, ensure_copy)
