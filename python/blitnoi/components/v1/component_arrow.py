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
# Parts adapted from Streamlit's
# `streamlit.dataframe_util` for Blitnoï.
"""Dataframes a custom component gets or sends, as Arrow tables, as
Streamlit 1.66 converts them."""

from __future__ import annotations

from typing import Any

from blitnoi import _dataframe_util


def _maybe_tuple_to_list(item: Any) -> Any:
    return list(item) if isinstance(item, tuple) else item


def _downcast_large_type(arrow_type: Any) -> Any:
    """`large_string`, `large_binary` and `large_list` as their standard
    counterparts, which the Arrow libraries of old components read."""
    import pyarrow as pa  # noqa: PLC0415

    large_type_map = {pa.large_string(): pa.string(), pa.large_binary(): pa.binary()}
    if isinstance(arrow_type, pa.LargeListType):
        return pa.list_(_downcast_large_type(arrow_type.value_type))
    if arrow_type in large_type_map:
        return large_type_map[arrow_type]
    return arrow_type


def _downcast_large_arrow_types(table: Any) -> Any:
    import pyarrow as pa  # noqa: PLC0415

    new_fields = []
    needs_cast = False
    for field in table.schema:
        downcast = _downcast_large_type(field.type)
        if downcast != field.type:
            new_fields.append(field.with_type(downcast))
            needs_cast = True
        else:
            new_fields.append(field)
    if not needs_cast:
        return table
    return table.cast(pa.schema(new_fields, metadata=table.schema.metadata))


def _is_pandas_version_less_than(version: str) -> bool:
    import pandas as pd  # noqa: PLC0415
    from packaging.version import Version  # noqa: PLC0415

    return Version(pd.__version__) < Version(version)


def _to_component_arrow_bytes(df: Any) -> bytes:
    """`df` as an Arrow stream, with large types downcast from pandas 3 on."""
    table = _dataframe_util.pandas_to_arrow_table(df)
    if not _is_pandas_version_less_than("3.0.0"):
        table = _downcast_large_arrow_types(table)
    return _dataframe_util.arrow_table_bytes(table)


def marshall(data: Any, default_uuid: str | None = None) -> tuple[Any, ...]:
    """`data` as the `(data, index, columns, styler)` of an ArrowTable,
    where styler is `(uuid, caption, styles, display_values)` or None."""
    import pandas as pd  # noqa: PLC0415

    styler = None
    if _dataframe_util.is_styler(data):
        output = _dataframe_util.styler_output(data, default_uuid or "")
        styler = (
            output["uuid"],
            output["caption"],
            output["styles"],
            output["display_values"],
        )
    df = _dataframe_util.to_pandas(data)
    index = pd.DataFrame([_maybe_tuple_to_list(value) for value in df.index.values])
    columns = pd.DataFrame([_maybe_tuple_to_list(value) for value in df.columns.values])
    return (
        _to_component_arrow_bytes(df),
        _to_component_arrow_bytes(index),
        _to_component_arrow_bytes(columns),
        styler,
    )


def arrow_proto_to_dataframe(table: tuple[bytes, bytes, bytes]) -> Any:
    """The dataframe a component sent, from its data, index and columns."""
    import pandas as pd  # noqa: PLC0415
    import pyarrow as pa  # noqa: PLC0415

    def read(source: bytes) -> Any:
        return pa.RecordBatchStreamReader(source).read_pandas()

    data_bytes, index_bytes, columns_bytes = table
    data = read(data_bytes)
    index = read(index_bytes)
    columns = read(columns_bytes)
    return pd.DataFrame(
        data.to_numpy(),
        index=index.to_numpy().T.tolist(),
        columns=columns.to_numpy().T.tolist(),
    )
