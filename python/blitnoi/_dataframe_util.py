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
# Parts adapted from Streamlit 1.66's `streamlit.dataframe_util` for Blitnoï.
"""Turning data into what Streamlit's data elements take, as Streamlit does:
a pandas DataFrame, then an Arrow IPC stream built with pyarrow.

pandas, NumPy and pyarrow are imported only for data that needs them: an app
that never imported them cannot have made their objects.
"""

from __future__ import annotations

import array
import contextlib
import dataclasses
import inspect
import io
import logging
import math
import re
import sys
import warnings
import zlib
from collections import ChainMap, UserDict, UserList, defaultdict, deque
from collections.abc import Callable, ItemsView, Iterable, KeysView, Mapping, ValuesView
from enum import Enum, EnumMeta
from types import MappingProxyType
from typing import Any, cast

from blitnoi._state import SessionStateProxy, current
from blitnoi.errors import StreamlitAPIException, StreamlitDataframeConversionError

_LOGGER = logging.getLogger(__name__)
_MAX_UNEVALUATED_ROWS = 10_000
_STYLER = "pandas.io.formats.style.Styler"
_POLARS_DATAFRAME = "polars.dataframe.frame.DataFrame"
_POLARS_LAZYFRAME = "polars.lazyframe.frame.LazyFrame"
_POLARS_SERIES = "polars.series.series.Series"
# The formats of data from other libraries, by type: Streamlit shows the
# first rows of those that compute them on demand, and xarray data whole.
_OTHER_SOURCES = {
    "dask.dataframe.dask_expr._collection.DataFrame": "DASK_OBJECT",
    "dask.dataframe.dask_expr._collection.Series": "DASK_OBJECT",
    "dask.dataframe.dask_expr._collection.Index": "DASK_OBJECT",
    "dask.dataframe.core.DataFrame": "DASK_OBJECT",
    "dask.dataframe.core.Series": "DASK_OBJECT",
    "dask.dataframe.core.Index": "DASK_OBJECT",
    # DuckDB moved its relation type across releases; every path counts.
    "duckdb._relation.DuckDBPyRelation": "DUCKDB_RELATION",
    "_duckdb.DuckDBPyRelation": "DUCKDB_RELATION",
    "duckdb.duckdb.DuckDBPyRelation": "DUCKDB_RELATION",
    "modin.pandas.dataframe.DataFrame": "MODIN_OBJECT",
    "modin.pandas.series.Series": "MODIN_OBJECT",
    "pyspark.sql.dataframe.DataFrame": "PYSPARK_OBJECT",
    "pyspark.sql.connect.dataframe.DataFrame": "PYSPARK_OBJECT",
    "snowflake.snowpark.modin.pandas.dataframe.DataFrame": "SNOWPANDAS_OBJECT",
    "snowflake.snowpark.modin.pandas.series.Series": "SNOWPANDAS_OBJECT",
    "snowflake.snowpark.modin.plugin.extensions.index.Index": "SNOWPANDAS_OBJECT",
    "snowflake.snowpark.dataframe.DataFrame": "SNOWPARK_OBJECT",
    "snowflake.snowpark.table.Table": "SNOWPARK_OBJECT",
    "xarray.core.dataset.Dataset": "XARRAY_DATASET",
    "xarray.core.dataarray.DataArray": "XARRAY_DATA_ARRAY",
}
_XARRAY_FORMATS = {"XARRAY_DATASET", "XARRAY_DATA_ARRAY"}
_SNOWPARK_ROW = "snowflake.snowpark.row.Row"
# How Streamlit reads the first rows of each format that computes them on
# demand, and how to show them all.
_PREVIEWS: dict[str, tuple[Callable[[Any, int], Any], str]] = {
    "DASK_OBJECT": (
        lambda data, rows: data.head(rows, compute=True),
        "Call `compute()` on the data object",
    ),
    "MODIN_OBJECT": (
        lambda data, rows: data.head(rows)._to_pandas(),
        "Call `_to_pandas()` on the data object",
    ),
    "PYSPARK_OBJECT": (
        lambda data, rows: data.limit(rows).toPandas(),
        "Call `toPandas()` on the data object",
    ),
    "SNOWPANDAS_OBJECT": (
        lambda data, rows: data[:rows].to_pandas(),
        "Call `to_pandas()` on the data object",
    ),
    "SNOWPARK_OBJECT": (
        lambda data, rows: data.limit(rows).to_pandas(),
        "Call `to_pandas()` on the data object",
    ),
    "DUCKDB_RELATION": (
        lambda data, rows: data.limit(rows).df(),
        "Call `df()` on the relation",
    ),
}
# The formats st.write shows with st.dataframe.
_DATAFRAME_LIKE = {
    "COLUMN_SERIES_MAPPING", "DASK_OBJECT", "DBAPI_CURSOR", "MODIN_OBJECT",
    "NUMPY_LIST", "NUMPY_MATRIX", "PANDAS_ARRAY", "PANDAS_DATAFRAME", "PANDAS_INDEX",
    "PANDAS_SERIES", "PANDAS_STYLER", "POLARS_DATAFRAME", "POLARS_LAZYFRAME",
    "POLARS_SERIES", "PYARROW_ARRAY", "PYARROW_TABLE", "PYSPARK_OBJECT",
    "SNOWPANDAS_OBJECT", "SNOWPARK_OBJECT", "XARRAY_DATASET", "XARRAY_DATA_ARRAY",
}  # fmt: skip
_CELL_ID = re.compile(r"row(\d+)_col(\d+)")


def is_namedtuple(value: Any) -> bool:
    return isinstance(value, tuple) and callable(getattr(value, "_asdict", None))


def is_pydantic_model(value: Any) -> bool:
    return not isinstance(value, type) and any(
        _qualified_name(cls) == "pydantic.main.BaseModel" for cls in type(value).__mro__
    )


def is_list_like(value: Any) -> bool:
    """Whether Streamlit takes `value` as a list: not a string, but a list,
    set, tuple, or another collection that keeps its items in order."""
    if isinstance(value, str):
        return False
    return isinstance(
        value,
        (
            list, set, tuple, array.ArrayType, deque, EnumMeta, enumerate,
            frozenset, ItemsView, KeysView, map, range, UserList, ValuesView,
        ),
    )  # fmt: skip


def is_styler(value: Any) -> bool:
    return _qualified_name(type(value)) == _STYLER


def is_dataframe_like(value: Any) -> bool:
    """Whether st.write shows `value` with st.dataframe."""
    if value is None or isinstance(value, (tuple, set, str, bytes, int, float, bool)):
        return False
    # Lists never are, and telling what kind of list they are takes pandas.
    if isinstance(value, (list, frozenset)):
        return False
    return data_format(value) in _DATAFRAME_LIKE


def is_unevaluated(value: Any) -> bool:
    """Whether `value` computes its rows on demand, of which Streamlit reads
    only the first ones."""
    source = _source_format(value)
    return (
        _qualified_name(type(value)) == _POLARS_LAZYFRAME
        or (source is not None and source not in _XARRAY_FORMATS)
        or _is_dbapi_cursor(value)
        or inspect.isgeneratorfunction(value)
    )


def _source_format(value: Any) -> str | None:
    """The format of data from Dask, DuckDB, Modin, PySpark, Snowpark or xarray."""
    source = _OTHER_SOURCES.get(_qualified_name(type(value)))
    if source == "PYSPARK_OBJECT" and not callable(getattr(value, "toPandas", None)):
        return None
    return source


def _is_dbapi_cursor(value: Any) -> bool:
    """Whether `value` is a PEP 249 cursor, as Streamlit's protocol checks it."""
    return all(
        hasattr(value, name) for name in ("description", "fetchmany", "fetchall")
    )


def _is_snowpark_row_list(value: Any) -> bool:
    return (
        isinstance(value, list)
        and len(value) > 0
        and _qualified_name(type(value[0])) == _SNOWPARK_ROW
        and callable(getattr(value[0], "as_dict", None))
    )


def data_format(data: Any) -> str:
    """The name of Streamlit's DataFormat for `data`."""
    if data is None:
        return "EMPTY"
    np, pd, pa = (sys.modules.get(name) for name in ("numpy", "pandas", "pyarrow"))
    if pd is not None and isinstance(data, pd.DataFrame):
        return "PANDAS_DATAFRAME"
    if np is not None and isinstance(data, np.ndarray):
        return "NUMPY_LIST" if len(data.shape) == 1 else "NUMPY_MATRIX"
    if pa is not None and isinstance(data, pa.Table):
        return "PYARROW_TABLE"
    if pa is not None and isinstance(data, pa.Array):
        return "PYARROW_ARRAY"
    if pd is not None and isinstance(data, pd.Series):
        return "PANDAS_SERIES"
    if pd is not None and isinstance(data, pd.Index):
        return "PANDAS_INDEX"
    name = _qualified_name(type(data))
    if name == _STYLER:
        return "PANDAS_STYLER"
    if pd is not None and isinstance(data, pd.api.extensions.ExtensionArray):
        return "PANDAS_ARRAY"
    polars = {
        _POLARS_SERIES: "POLARS_SERIES",
        _POLARS_DATAFRAME: "POLARS_DATAFRAME",
        _POLARS_LAZYFRAME: "POLARS_LAZYFRAME",
    }
    if name in polars:
        return polars[name]
    source = _source_format(data)
    if source is not None:
        return source
    if _is_snowpark_row_list(data):
        return "SNOWPARK_OBJECT"
    if _is_dbapi_cursor(data):
        return "DBAPI_CURSOR"
    if (
        isinstance(data, (ChainMap, UserDict, MappingProxyType, SessionStateProxy))
        or _is_dataclass_instance(data)
        or is_namedtuple(data)
        or is_pydantic_model(data)
    ):
        return "KEY_VALUE_DICT"
    if isinstance(data, (ItemsView, enumerate)):
        return "LIST_OF_ROWS"
    if isinstance(data, (list, tuple, set, frozenset)):
        if _is_list_of_scalars(data):
            if isinstance(data, tuple):
                return "TUPLE_OF_VALUES"
            if isinstance(data, (set, frozenset)):
                return "SET_OF_VALUES"
            return "LIST_OF_VALUES"
        first = next(iter(data))
        if isinstance(first, dict) or is_pydantic_model(first):
            return "LIST_OF_RECORDS"
        if isinstance(first, (list, tuple, set, frozenset)):
            return "LIST_OF_ROWS"
    elif isinstance(data, Mapping):
        if not data:
            return "KEY_VALUE_DICT"
        first = next(iter(data.values()))
        if isinstance(first, dict):
            return "COLUMN_INDEX_MAPPING"
        if isinstance(first, (list, tuple)):
            return "COLUMN_VALUE_MAPPING"
        if pd is not None and isinstance(first, pd.Series):
            return "COLUMN_SERIES_MAPPING"
        return "KEY_VALUE_DICT"
    elif is_list_like(data):
        return "LIST_OF_VALUES"
    return "UNKNOWN"


def to_pandas(
    data: Any,
    max_unevaluated_rows: int = _MAX_UNEVALUATED_ROWS,
    ensure_copy: bool = False,
) -> Any:
    """`data` as a pandas DataFrame, as Streamlit converts it."""
    import numpy as np
    import pandas as pd

    if isinstance(data, pd.DataFrame):
        return data.copy() if ensure_copy else data
    if isinstance(data, (pd.Series, pd.Index, pd.api.extensions.ExtensionArray)):
        # Copied once made: pandas < 3 may share the data of some of these
        # whatever `copy` says, and pandas keeps a Series' own index.
        df = pd.DataFrame(data)
        return df.copy() if ensure_copy else df
    if is_styler(data):
        return data.data.copy() if ensure_copy else data.data
    if isinstance(data, np.ndarray):
        return (
            pd.DataFrame([])
            if len(data.shape) == 0
            else _name_value_column(
                pd.DataFrame(data, copy=True if ensure_copy else None)
            )
        )
    name = _qualified_name(type(data))
    if name == _POLARS_DATAFRAME:
        return (data.clone() if ensure_copy else data).to_pandas()
    if name == _POLARS_SERIES:
        # `to_pandas` may give a read-only view of Arrow's memory, which a
        # clone would share.
        df = data.to_pandas().to_frame()
        return df.copy() if ensure_copy else df
    if name == _POLARS_LAZYFRAME:
        df = data.limit(max_unevaluated_rows).collect().to_pandas()
        if df.shape[0] == max_unevaluated_rows:
            _show_truncation(max_unevaluated_rows, "Call `collect()` on the dataframe")
        return df
    source = _source_format(data)
    if source in _XARRAY_FORMATS:
        if ensure_copy:
            data = data.copy(deep=True)
        if source == "XARRAY_DATASET":
            return data.to_dataframe()
        return data.to_series().to_frame()
    if source is not None:
        read_first_rows, remedy = _PREVIEWS[source]
        df = read_first_rows(data, max_unevaluated_rows)
        if isinstance(df, (pd.Series, pd.Index)):
            df = df.to_frame()
        if df.shape[0] == max_unevaluated_rows:
            _show_truncation(max_unevaluated_rows, remedy)
        return df
    if _is_dbapi_cursor(data):
        columns = (
            [d[0] if d else "" for d in data.description] if data.description else None
        )
        df = pd.DataFrame(data.fetchmany(max_unevaluated_rows), columns=columns)
        if df.shape[0] == max_unevaluated_rows:
            _show_truncation(max_unevaluated_rows, "Call `fetchall()` on the Cursor")
        return df
    if _is_snowpark_row_list(data):
        return pd.DataFrame([row.as_dict() for row in data])
    if (
        isinstance(data, (list, tuple, set, frozenset))
        and data
        and (is_pydantic_model(next(iter(data))))
    ):
        return pd.DataFrame([item.model_dump() for item in data])
    if callable(getattr(data, "to_pandas", None)):
        # Copied: `to_pandas` may give what the caller still holds.
        df = pd.DataFrame(data.to_pandas())
        return df.copy() if ensure_copy else df
    if callable(getattr(data, "__arrow_c_stream__", None)) and _pyarrow_at_least(15):
        import pyarrow as pa

        try:
            df = pa.RecordBatchReader.from_stream(data).read_all().to_pandas()
            return df.copy() if ensure_copy else df
        except (pa.ArrowInvalid, pa.ArrowTypeError, pa.ArrowNotImplementedError):
            pass
    if callable(getattr(data, "__dataframe__", None)):
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", "The Dataframe Interchange Protocol")
            df = pd.api.interchange.from_dataframe(data)
        return df.copy() if ensure_copy else df
    if inspect.isgeneratorfunction(data):
        rows = []
        for index, row in enumerate(data()):
            if index >= max_unevaluated_rows:
                break
            rows.append(row)
        df = _name_value_column(pd.DataFrame(rows))
        if df.shape[0] == max_unevaluated_rows:
            _show_truncation(max_unevaluated_rows, "Convert the data to a list")
        return df
    if isinstance(data, EnumMeta):
        members = cast("type[Enum]", data)
        return _name_value_column(pd.DataFrame([member.value for member in members]))
    if isinstance(data, (deque, map, array.ArrayType, UserList)):
        return _name_value_column(pd.DataFrame(list(data)))
    if isinstance(data, SessionStateProxy):
        return _dict_to_pandas(data.to_dict())
    if is_namedtuple(data):
        return _dict_to_pandas(data._asdict())
    if _is_dataclass_instance(data):
        return _dict_to_pandas(dataclasses.asdict(data))
    if isinstance(data, (ChainMap, MappingProxyType, UserDict)) or is_pydantic_model(
        data
    ):
        return _dict_to_pandas(dict(data))
    try:
        return _name_value_column(pd.DataFrame(data))
    except (ValueError, TypeError) as error:
        if isinstance(data, dict):
            with contextlib.suppress(ValueError, TypeError):
                return _dict_to_pandas(data)
        raise StreamlitDataframeConversionError(
            f"\nUnable to convert object of type `{type(data)}` to `pandas.DataFrame`."
            f"\nOffending object:\n```py\n{data}\n```"
        ) from error


def to_list(obj: Any) -> list[Any]:
    """`obj` as a list: the first column of dataframe-like objects, the keys
    of mappings, and other values wrapped in a list, as Streamlit converts
    them."""
    if obj is None:
        return []
    if isinstance(obj, (str, int, float, bool)):
        return [obj]
    if isinstance(obj, EnumMeta):
        members = cast("type[Enum]", obj)
        return [
            member.value if isinstance(member, str) else member for member in members
        ]
    if isinstance(obj, Mapping):
        return list(obj.keys())
    if is_list_like(obj) and not _is_snowpark_row_list(obj):
        return list(obj)
    np, pd, pa = (sys.modules.get(name) for name in ("numpy", "pandas", "pyarrow"))
    if pd is not None:
        if isinstance(obj, (pd.Series, pd.Index)):
            return cast("list[Any]", obj.to_list())
        if isinstance(obj, pd.api.extensions.ExtensionArray):
            return cast("list[Any]", obj.tolist())
        if isinstance(obj, pd.DataFrame):
            return [] if obj.empty else cast("list[Any]", obj.iloc[:, 0].to_list())
    if np is not None and isinstance(obj, np.ndarray) and obj.ndim == 1:
        return cast("list[Any]", obj.tolist())
    if pa is not None and isinstance(obj, (pa.Array, pa.ChunkedArray)):
        return cast("list[Any]", obj.to_pylist())
    try:
        # Reading a column does not mutate the frame; to_list makes its own list.
        df = to_pandas(obj)
    except StreamlitAPIException:  # pragma: no cover
        return [obj]
    return [] if df.empty else df.iloc[:, 0].to_list()


def _dataframe_cache_guard(df: Any) -> tuple[Any, ...] | None:
    """A lightweight guard over a DataFrame's columns, index and backing arrays
    so repeated Arrow conversions within one run reuse the first result while
    detecting in-place changes."""
    import numpy as np
    import pandas as pd

    if type(df) is not pd.DataFrame or len(df) < 32:
        return None
    columns = df.columns
    if isinstance(columns, pd.MultiIndex) or not columns.is_unique:
        return None
    index = df.index
    if isinstance(index, pd.RangeIndex):
        index_guard: Any = (
            type(index),
            index.start,
            index.stop,
            index.step,
            index.name,
        )
    elif isinstance(index, pd.MultiIndex):
        return None
    else:
        idx_values = getattr(index, "_values", index)
        index_guard = (
            type(index),
            id(idx_values),
            index.name,
            len(index),
            index[0] if len(index) else None,
            index[-1] if len(index) else None,
        )
    col_guards: list[Any] = []
    nrows = len(df)
    for pos in range(len(columns)):
        arr = _column_array(df, pos)
        pa_arr = getattr(arr, "_pa_array", None)
        if pa_arr is not None:
            col_guards.append((type(arr), id(pa_arr)))
        elif isinstance(arr, np.ndarray):
            if arr.flags.writeable:
                if not arr.dtype.hasobject and arr.flags.c_contiguous:
                    checksum = zlib.crc32(memoryview(arr).cast("B"))
                    col_guards.append((id(arr), arr.dtype, checksum))
                else:
                    sample = (arr[0], arr[nrows >> 1], arr[nrows - 1]) if nrows else ()
                    col_guards.append((id(arr), arr.dtype, sample))
            else:
                col_guards.append((id(arr), arr.dtype))
        else:
            col_guards.append((type(arr), id(arr)))
    return (df.shape, tuple(columns), index_guard, tuple(col_guards))


def remember_pandas_arrow_bytes(df: Any, arrow_bytes: bytes) -> None:
    """Records `arrow_bytes` for `df` in the current run's Arrow cache."""
    ctx = current()
    if ctx is None:
        return
    guard = _dataframe_cache_guard(df)
    if guard is None:
        return
    if ctx.arrow_cache is None:
        ctx.arrow_cache = {}
    if len(ctx.arrow_cache) < 32:
        ctx.arrow_cache[id(df)] = (df, guard, arrow_bytes)


def to_arrow_bytes(data: Any) -> bytes:
    """`data` as an Arrow IPC stream, as Streamlit converts it."""
    import pyarrow as pa

    if isinstance(data, pa.Table):
        return arrow_table_bytes(data)
    name = _qualified_name(type(data))
    if name in (_POLARS_DATAFRAME, _POLARS_SERIES):
        try:
            frame = data if name == _POLARS_DATAFRAME else data.to_frame()
            return arrow_table_bytes(frame.to_arrow())
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Direct Polars to Arrow failed, going through pandas")
    if name == _POLARS_LAZYFRAME:
        collected = data.limit(_MAX_UNEVALUATED_ROWS + 1).collect()
        if collected.height > _MAX_UNEVALUATED_ROWS:
            collected = collected.head(_MAX_UNEVALUATED_ROWS)
            _show_truncation(_MAX_UNEVALUATED_ROWS, "Call `collect()` on the dataframe")
        try:
            return arrow_table_bytes(collected.to_arrow())
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Direct Polars to Arrow failed, going through pandas")
    return pandas_to_arrow_bytes(to_pandas(data))


def pandas_to_arrow_bytes(df: Any) -> bytes:
    ctx = current()
    guard = _dataframe_cache_guard(df) if ctx is not None else None
    if ctx is not None and guard is not None and ctx.arrow_cache is not None:
        cached = ctx.arrow_cache.get(id(df))
        if cached is not None and cached[0] is df and cached[1] == guard:
            return cached[2]
    result = arrow_table_bytes(pandas_to_arrow_table(df))
    if ctx is not None and guard is not None:
        if ctx.arrow_cache is None:
            ctx.arrow_cache = {}
        if len(ctx.arrow_cache) < 32:
            ctx.arrow_cache[id(df)] = (df, guard, result)
    return result


# Below this many cells, a frame goes to Arrow on the calling thread.
_SINGLE_THREADED_ARROW_CELLS = 200_000


def arrow_conversion_errors() -> tuple[type[BaseException], ...]:
    """The errors PyArrow raises when it cannot take a pandas object.

    `OverflowError` is one of them: PyArrow raises it for a value out of
    range, such as an int wider than int64, rather than an error of its own.
    """
    import pyarrow as pa

    return (
        pa.ArrowTypeError,
        pa.ArrowInvalid,
        pa.ArrowNotImplementedError,
        OverflowError,
    )


def pandas_to_arrow_table(df: Any, *, preserve_index: bool | None = None) -> Any:
    """`df` as an Arrow table, with its columns fixed as Streamlit fixes them
    when Arrow cannot take them."""
    import pyarrow as pa

    conversion_errors = arrow_conversion_errors()
    try:
        table = arrow_table_of_pandas(df) if preserve_index is None else None
        if table is None:
            # Arrow converts the columns on threads of its own, which it
            # starts for the call: for a small frame, starting them takes
            # longer than they save.
            threads = 1 if df.size <= _SINGLE_THREADED_ARROW_CELLS else None
            table = pa.Table.from_pandas(
                df, preserve_index=preserve_index, nthreads=threads
            )
    except conversion_errors as error:
        # The traceback at debug level only: this expected fallback can run
        # on every rerun.
        _LOGGER.info(
            "Converting Arrow-incompatible dataframe columns to strings or lists. "
            "Conversion error: %s",
            error,
            exc_info=_LOGGER.isEnabledFor(logging.DEBUG),
        )
        try:
            return pa.Table.from_pandas(
                fix_arrow_incompatible_columns(df), preserve_index=preserve_index
            )
        except conversion_errors as retry_error:
            raise StreamlitDataframeConversionError(
                f"Unable to convert dataframe to Arrow table.\n{retry_error}"
            ) from retry_error
    return table


def arrow_table_of_pandas(df: Any) -> Any:
    """`pa.Table.from_pandas(df)`, the same table with the same metadata,
    without the Series pyarrow makes of each column on the way, which cost
    more than the conversion of a small frame; None for a frame this does
    not take, which goes to pyarrow.

    pyarrow raises for a frame it cannot convert, as `from_pandas` does.
    """
    import pandas as pd
    import pyarrow as pa

    try:
        from pyarrow.pandas_compat import (
            _column_name_to_strings,
            _get_range_index_descriptor,
            _index_level_name,
            construct_metadata,
        )
    except ImportError:  # pragma: no cover (another pyarrow)
        return None
    columns = df.columns
    if (
        isinstance(columns, pd.MultiIndex)
        or not columns.is_unique
        or df.size > _SINGLE_THREADED_ARROW_CELLS
    ):
        return None
    index = df.index
    if isinstance(index, pd.MultiIndex) or not (
        index.name is None or isinstance(index.name, str)
    ):
        return None
    get_array = getattr(df, "_get_column_array", None)
    if get_array is None:  # pragma: no cover (another pandas)
        return None
    names = []
    arrays = []
    for position, name in enumerate(columns):
        array = get_array(position)
        if isinstance(array.dtype, pd.SparseDtype):
            return None  # Refused by pyarrow, with its own message.
        names.append(_column_name_to_strings(name))
        arrays.append(array)
    if not arrays:
        return None  # An empty table is made with its row count.
    to_convert = list(arrays)
    index_descriptors: list[Any] = []
    index_names: list[str] = []
    if isinstance(index, pd.RangeIndex):
        index_descriptors.append(_get_range_index_descriptor(index))
    else:
        name = _index_level_name(index, 0, names)
        to_convert.append(index)
        index_names.append(name)
        index_descriptors.append(name)
    converted = [pa.array(values, from_pandas=True) for values in to_convert]
    types = [values.type for values in converted]
    field_names = [str(name) for name in names] + index_names
    schema = pa.schema(
        [pa.field(name, type_) for name, type_ in zip(field_names, types, strict=True)]
    )
    metadata = construct_metadata(
        to_convert, df, names, [index], index_descriptors, None, types
    )
    return pa.Table.from_arrays(converted, schema=schema.with_metadata(metadata))


def arrow_table_bytes(table: Any) -> bytes:
    import pyarrow as pa

    if _has_large_list(table.schema):
        # The browser reads lists, not large lists.
        table = table.cast(_without_large_lists(table.schema))
    # For a single-chunk batch of moderate size or above, write straight into
    # Python-owned bytes: converting a native BufferOutputStream to Python
    # bytes allocates and copies a second buffer of the full IPC size.
    if table.num_rows >= 4096 and all(
        column.num_chunks == 1 for column in table.itercolumns()
    ):
        output = io.BytesIO()
        with pa.RecordBatchStreamWriter(output, table.schema) as writer:
            writer.write_table(table)
        return output.getvalue()
    sink = pa.BufferOutputStream()
    writer = pa.RecordBatchStreamWriter(sink, table.schema)
    writer.write_table(table)
    writer.close()
    return cast("bytes", sink.getvalue().to_pybytes())


def styler_output(styler: Any, default_uuid: str) -> dict[str, Any]:
    """What a pandas Styler adds to a table: its uuid, caption, CSS rules and
    the values it displays, as an Arrow stream."""
    import pandas as pd

    df = styler.data
    max_elements = int(pd.options.styler.render.max_elements)
    if df.size > max_elements:
        raise StreamlitAPIException(
            f"The dataframe has `{df.size}` cells, but the maximum number of cells "
            "allowed to be rendered by Pandas Styler is configured to "
            f"`{pd.options.styler.render.max_elements}`. To allow more cells to be "
            'styled, you can change the `"styler.render.max_elements"` config. For '
            f'example: `pd.set_option("styler.render.max_elements", {df.size})`'
        )
    if styler.uuid is None:
        styler.set_uuid(default_uuid)
    uuid = str(styler.uuid)
    styler._compute()
    styles = styler._translate(False, False)
    rules = [
        _css_rule("table_styles", style, uuid, " ")
        for style in _with_properties(styles.get("table_styles", []))
    ] + [
        _css_rule("cell_style", style, uuid, "_")
        for style in _with_properties(styles.get("cellstyle", []))
    ]
    return {
        "uuid": uuid,
        "caption": styler.caption if styler.caption is not None else "",
        "styles": "\n".join(rules),
        "display_values": pandas_to_arrow_bytes(_display_values(df, styles)),
    }


def _with_properties(styles: list[Any]) -> list[Any]:
    return [style for style in styles if any(any(prop) for prop in style["props"])]


def _css_rule(style_type: str, style: Any, uuid: str, separator: str) -> str:
    declarations = "; ".join(
        f"{str(name).strip()}: {str(value).strip()}" for name, value in style["props"]
    )
    cells = [style["selector"]] if style_type == "table_styles" else style["selectors"]
    selectors = ", ".join(f"#T_{uuid}{separator}{cell}" for cell in cells)
    return f"{selectors} {{ {declarations} }}"


def _display_values(df: Any, styles: Any) -> Any:
    """The data as the Styler formats it, as strings: every cell's
    `display_value`, and `str(value)` for a cell the Styler left out of its
    body (a hidden row or column, a trimmed table)."""
    import pandas as pd

    body = styles.get("body", [])
    rows, columns = df.shape
    if (
        rows
        and columns
        and len(body) == rows
        and _ordered_styler_cells(body, df.index.nlevels, columns)
    ):
        headers = df.index.nlevels
        return pd.DataFrame(
            [
                [_display_text(cell.get("display_value")) for cell in row[headers:]]
                for row in body
            ],
            index=df.index,
            columns=df.columns,
            dtype=str,
        )

    updates: defaultdict[int, dict[int, str]] = defaultdict(dict)
    for row in body:
        for cell in row:
            match = _CELL_ID.match(cell.get("id") or "")
            if not match:
                continue
            row_index, column_index = (int(group) for group in match.groups())
            updates[column_index][row_index] = _display_text(cell.get("display_value"))
    if (
        columns
        and len(updates) == columns
        and all(len(updates[column]) == rows for column in range(columns))
    ):
        # All overrides are present even when their ids were out of order.
        result = pd.DataFrame(
            {col: [updates[col][row] for row in range(rows)] for col in range(columns)},
            index=df.index,
            dtype=str,
        )
        result.columns = df.columns
        return result
    new_df = df.astype(str)
    for column_index, values in updates.items():
        new_df.iloc[list(values), column_index] = list(values.values())
    return new_df


def _ordered_styler_cells(body: Any, headers: int, columns: int) -> bool:
    """Do the cell ids describe exactly one complete row-major rectangle?"""
    suffixes = [str(column) for column in range(columns)]
    for position, row in enumerate(body):
        prefix = f"row{position}_col"
        if (
            len(row) != headers + columns
            or any(_CELL_ID.match(cell.get("id") or "") for cell in row[:headers])
            or any(
                cell.get("id") != prefix + suffix
                for cell, suffix in zip(row[headers:], suffixes, strict=True)
            )
        ):
            return False
    return True


def _display_text(value: Any) -> str:
    return (
        value
        if type(value) is str
        else str(value.value if isinstance(value, Enum) else value)
    )


def fix_arrow_incompatible_columns(
    df: Any,
    selected_columns: list[str] | None = None,
    *,
    trial_conversion: bool = True,
) -> Any:
    """`df` with the columns Arrow cannot take as strings or lists; only the
    `selected_columns`, if given, and then not the index.

    `trial_conversion` goes to `_arrow_column_fix`. A caller that serializes
    the frame through `pandas_to_arrow_table` right after can pass False,
    since that function's retry applies the remaining fixes.
    """
    import pandas as pd

    df_copy = None
    columns = df.columns
    unique = columns.is_unique
    for column in selected_columns or columns:
        if unique and _arrow_takes_dtype(
            _column_array(df, columns.get_loc(column)).dtype
        ):
            continue
        fix = _arrow_column_fix(df[column], trial_conversion=trial_conversion)
        if fix is not None:
            if df_copy is None:
                df_copy = df.copy()
            if fix == "list":
                df_copy[column] = df[column].map(
                    lambda x: (
                        list(x)
                        if isinstance(x, Iterable) and not isinstance(x, (str, bytes))
                        else x
                    )
                )
            else:
                df_copy[column] = df[column].astype("string")
    # `trial_conversion` changes nothing here: an index has no `iloc`, so a
    # mixed one is called incompatible before the trial conversion.
    if (
        not selected_columns
        and not isinstance(df.index, pd.MultiIndex)
        and _arrow_column_fix(df.index, trial_conversion=trial_conversion) is not None
    ):
        if df_copy is None:
            df_copy = df.copy()
        df_copy.index = df.index.astype("string")
    return df_copy if df_copy is not None else df


# The dtypes `_arrow_column_fix` turns into strings without looking at the
# values: pandas periods and GeoPandas geometry.
_STRINGIFIED_DTYPES = frozenset(
    {"period[B]", "period[N]", "period[ns]", "period[U]", "period[us]", "geometry"}
)


def _arrow_takes_dtype(dtype: Any) -> bool:
    """Whether `_arrow_column_fix` finds nothing to fix in a column of
    `dtype`, whatever its values: it looks at the values of a column of
    objects only."""
    return (
        dtype.kind != "c"
        and str(dtype) not in _STRINGIFIED_DTYPES
        and dtype != "object"
    )


def _column_array(df: Any, position: int) -> Any:
    """The values of a column as the frame stores them, without a Series
    around them."""
    get = getattr(df, "_get_column_array", None)
    if get is not None:
        return get(position)
    return df.iloc[:, position]._values


def _arrow_column_fix(column: Any, *, trial_conversion: bool = True) -> str | None:
    """How a column must change to become Arrow, if it must: "string" or "list".

    `trial_conversion` also finds the values only a PyArrow conversion can
    rule out, such as lists nested to different depths. Finding those means
    building the column as an Arrow array, which costs about as much as the
    serialization itself, so a caller that serializes the column right after
    and can recover from a failure passes False and relies on that failure.
    """
    from pandas.api.extensions import ExtensionArray
    from pandas.api.types import infer_dtype, is_dict_like
    from pandas.api.types import is_list_like as pandas_is_list_like

    if column.dtype.kind == "c":
        return "string"
    if str(column.dtype) in _STRINGIFIED_DTYPES:
        return "string"
    if column.dtype == "object":
        inferred = infer_dtype(column, skipna=True)
        if inferred in {"mixed-integer", "complex"}:
            return "string"
        if inferred == "mixed":
            if len(column) == 0 or not hasattr(column, "iloc"):
                return "string"
            import pandas as pd

            first = None
            found = False
            values = column._values if hasattr(column, "_values") else column
            for item in values:
                if (
                    item is None
                    or item is pd.NA
                    or item is pd.NaT
                    or (isinstance(item, float) and math.isnan(item))
                ):
                    continue
                first = item
                found = True
                break
            if not found:
                return "string"
            if not pandas_is_list_like(first) or is_dict_like(first):
                return "string"
            if isinstance(first, (frozenset, ExtensionArray)):
                return "list"

            if trial_conversion:
                import pyarrow as pa

                # A list-like first value does not make the column
                # serializable: PyArrow refuses a column that mixes nesting
                # levels, such as [1, 2] next to [[1, 2], [3, 4]], and one
                # whose values have no type in common.
                try:
                    pa.array(column, from_pandas=True)
                except Exception:  # noqa: BLE001
                    # A verdict, not an exception, whatever went wrong,
                    # OverflowError included.
                    return "string"
    return None


def _has_large_list(schema: Any) -> bool:
    import pyarrow as pa

    def large(arrow_type: Any) -> bool:
        if isinstance(arrow_type, pa.LargeListType):
            return True
        return hasattr(arrow_type, "value_type") and large(arrow_type.value_type)

    return any(large(field.type) for field in schema)


def _without_large_lists(schema: Any) -> Any:
    import pyarrow as pa

    def downcast(arrow_type: Any) -> Any:
        # Regular lists are rebuilt too, so that a large list nested in one is
        # downcast; the value field keeps its name and nullability.
        if isinstance(arrow_type, (pa.ListType, pa.LargeListType)):
            value_field = arrow_type.value_field
            return pa.list_(value_field.with_type(downcast(value_field.type)))
        return arrow_type

    fields = [field.with_type(downcast(field.type)) for field in schema]
    return pa.schema(fields, metadata=schema.metadata)


def _name_value_column(df: Any) -> Any:
    """A single column named 0, as pandas names it, becomes "value"."""
    if len(df.columns) == 1 and df.columns[0] == 0:
        df = df.rename(columns={0: "value"})
    return df


def _dict_to_pandas(data: dict[Any, Any]) -> Any:
    import pandas as pd

    return _name_value_column(pd.DataFrame.from_dict(data, orient="index"))


def _is_list_of_scalars(data: Iterable[Any]) -> bool:
    from pandas.api.types import infer_dtype

    return infer_dtype(data, skipna=True) not in {"mixed", "unknown-array"}


def _is_dataclass_instance(value: Any) -> bool:
    return dataclasses.is_dataclass(value) and not isinstance(value, type)


def _pyarrow_at_least(major: int) -> bool:
    import pyarrow as pa

    return int(pa.__version__.split(".")[0]) >= major  # ty: ignore[missing-union-attribute]


def _qualified_name(cls: type) -> str:
    return f"{cls.__module__}.{cls.__qualname__}"


def _show_truncation(rows: int, remedy: str) -> None:
    from blitnoi._delta_generator import main_dg  # noqa: PLC0415 (import cycle)

    shown = f"{rows // 1000}k" if rows % 1000 == 0 else str(rows)
    main_dg.caption(f"⚠️ Showing only {shown} rows. {remedy} to show more.")
