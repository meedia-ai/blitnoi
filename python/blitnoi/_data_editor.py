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
# Parts adapted from Streamlit 1.66's `streamlit.elements.widgets.data_editor`
# and `streamlit.dataframe_util` for Blitnoï.
"""`st.data_editor`, with the signature and rules of Streamlit 1.66.

The editor is a dataframe the browser edits: its state is the edits, as
JSON, which apply to a copy of the data each run. The data goes back in the
format it came in.
"""

from __future__ import annotations

import hashlib
import json  # what Streamlit also writes, byte for byte (see blitnoi._json)
import logging
import math
import warnings
from collections.abc import Callable, Iterable, Sequence
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from blitnoi import _agent_data, _agent_spec, _alt, _blitnoi, _docs, _json
from blitnoi import _dataframe_util as data_util
from blitnoi._commands import _check_height, _check_width
from blitnoi._data import (
    _INDEX,
    _INDEXLESS_FORMATS,
    _column_config,
    _columns_json,
    _extract_button_columns,
    _register_button_columns,
    _styler_fields,
    _tooltip_fields,
    _update,
)
from blitnoi._extra_widgets import _check_policies
from blitnoi._state import element_id
from blitnoi._vega_charts import ReadOnlyAttributeDictionary
from blitnoi._widgets import _register
from blitnoi.errors import StreamlitAPIException, StreamlitDataframeConversionError

if TYPE_CHECKING:
    from blitnoi._delta_generator import DeltaGenerator

_LOGGER = logging.getLogger(__name__)
_INDEX_HASH_BLOCK_SIZE = 32_768
# Dataframe.EditingMode numbers.
_EDITING_MODES = {"fixed": 1, "dynamic": 2, "add": 3, "delete": 4}
# The kinds of data each editable column type can edit.
_EDITING_COMPATIBILITY = {
    "text": {"string", "empty"},
    "number": {"integer", "float", "decimal", "string", "timedelta", "empty"},
    "checkbox": {"boolean", "string", "integer", "empty"},
    "selectbox": {"string", "boolean", "integer", "float", "empty"},
    "date": {"date", "datetime", "empty"},
    "time": {"time", "datetime", "empty"},
    "datetime": {"datetime", "date", "time", "empty"},
    "link": {"string", "empty"},
    "list": {"list", "string", "empty"},
    "multiselect": {"list", "string", "empty"},
    "markdown": {"string", "empty"},
}
# Formats whose data comes back as the DataFrame itself.
_DATAFRAME_FORMATS = {
    "EMPTY",
    "DASK_OBJECT",
    "DBAPI_CURSOR",
    "DUCKDB_RELATION",
    "MODIN_OBJECT",
    "PANDAS_ARRAY",
    "PANDAS_DATAFRAME",
    "PANDAS_INDEX",
    "PANDAS_STYLER",
    "PYSPARK_OBJECT",
    "SNOWPANDAS_OBJECT",
    "SNOWPARK_OBJECT",
}


class DataEditorState(ReadOnlyAttributeDictionary):
    """The edits of a data editor: its edited, added and deleted rows."""


class _DataEditorSerde:
    def deserialize(self, ui_value: str | None) -> DataEditorState:
        state: dict[str, Any] = (
            {"edited_rows": {}, "added_rows": [], "deleted_rows": []}
            if ui_value is None
            else _json.loads(ui_value)
        )
        state.setdefault("edited_rows", {})
        state.setdefault("added_rows", [])
        state.setdefault("deleted_rows", [])
        state["edited_rows"] = {int(k): v for k, v in state["edited_rows"].items()}
        return DataEditorState(state)

    def serialize(self, editing_state: Any) -> str:
        return json.dumps(editing_state, default=str)


@_docs.extends(_docs.callback("on_change"))
def data_editor(
    self: DeltaGenerator,
    data: Any,
    *,
    width: int | str = "stretch",
    height: int | str = "auto",
    use_container_width: bool | None = None,
    hide_index: bool | None = None,
    column_order: Iterable[str] | None = None,
    column_config: Any = None,
    num_rows: str = "fixed",
    disabled: bool | Iterable[str | int] = False,
    key: str | int | None = None,
    on_change: Callable[..., Any] | str | None = "rerun",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    row_height: int | None = None,
    placeholder: str | None = None,
    alt: str | None = None,
) -> Any:
    import pandas as pd
    import pyarrow as pa

    alt = _alt.normalize_alt(alt)
    key = None if key is None else str(key)
    _check_width(width, allow_content=True)
    _check_height(height, allow_content=True, also=("auto",))
    callback = _check_policies(self, key, on_change, writes_allowed=False, modes=True)
    if use_container_width is not None:
        _LOGGER.warning(
            "`use_container_width` will be removed after 2025-12-31. For "
            "`use_container_width=True`, use `width='stretch'`. For "
            "`use_container_width=False`, use `width='content'`."
        )
        if use_container_width:
            width = "stretch"
        elif not isinstance(width, int):
            width = "content"
    if column_order is not None:
        column_order = list(column_order)
    data_format = data_util.data_format(data)
    if data_format == "UNKNOWN":
        raise StreamlitDataframeConversionError(
            f"The data type ({type(data).__name__}) or format is not supported by the "
            "data editor. Please convert your data into a Pandas Dataframe or another "
            "supported data format."
        )
    df = data_util.to_pandas(data, ensure_copy=True)
    if not _is_supported_index(df.index):
        raise StreamlitAPIException(
            f"The type of the dataframe index - {type(df.index).__name__} - is not yet "
            "supported by the data editor.",
            error_id="data-editor-unsupported-index-type",
        )
    _check_column_names(df)
    column_config, button_columns = _extract_button_columns(column_config)
    config = _column_config(column_config)
    if data_format in _INDEXLESS_FORMATS:
        _update(config, _INDEX, {"hidden": True})
    _fix_column_headers(df)
    # Columns Arrow cannot hold become text, which cannot be edited. This
    # comes after the headers are fixed, so that the column config is keyed
    # by the names the browser gets. The columns only a trial conversion
    # finds are left to the serialization below, which fails on them anyway:
    # a frame that serializes never pays for a trial conversion.
    _stringify_arrow_incompatible_columns(df, config, trial_conversion=False)
    has_range_index = isinstance(df.index, pd.RangeIndex)
    if not has_range_index:
        _update(config, _INDEX, {"required": True})
        if num_rows in {"dynamic", "add"} and hide_index is True:
            _LOGGER.warning(
                "Setting `hide_index=True` in data editor with a non-range index will "
                "not have any effect when `num_rows` is '%s'. It is required for the "
                "user to fill in index values for adding new rows. To hide the index, "
                "make sure to set the DataFrame index to a range index.",
                num_rows,
            )
    if hide_index is None and has_range_index and num_rows in {"dynamic", "add"}:
        hide_index = True
    if hide_index is not None:
        _update(config, _INDEX, {"hidden": hide_index})
    if not isinstance(disabled, bool):
        disabled = list(disabled)
        for column in disabled:
            _update(config, column, {"disabled": True})
    conversion_errors = data_util.arrow_conversion_errors()
    try:
        arrow_table = data_util.arrow_table_of_pandas(df)
        if arrow_table is None:
            arrow_table = pa.Table.from_pandas(df)
    except conversion_errors as error:
        # The traceback at debug level only: this expected fallback can run
        # on every rerun.
        _LOGGER.info(
            "The dataframe is not Arrow-compatible, so Arrow-incompatible "
            "columns are converted to read-only strings in the data editor. "
            "Conversion error: %s",
            error,
            exc_info=_LOGGER.isEnabledFor(logging.DEBUG),
        )
        _stringify_arrow_incompatible_columns(df, config, trial_conversion=True)
        try:
            arrow_table = pa.Table.from_pandas(df)
        except conversion_errors as retry_error:
            # The retry turns columns into text, never the index: the data
            # editor tells its rows apart by their index values.
            raise StreamlitDataframeConversionError(
                f"Unable to convert dataframe to Arrow table.\n{retry_error}"
            ) from retry_error
    schema = _dataframe_schema(df, arrow_table.schema)
    _check_type_compatibilities(df, config, schema)
    arrow_bytes = data_util.arrow_table_bytes(arrow_table)

    # A keyed editor of fixed rows keeps its ID, and edits, while the data
    # keeps its shape.
    signature: dict[str, str] = {}
    key_as_main_identity: bool | frozenset[str] = False
    if key is not None and num_rows == "fixed":
        key_as_main_identity = frozenset({"data_signature", "num_rows"})
        disabled_columns = [
            column
            for column, settings in config.items()
            if settings.get("disabled") is True
        ]
        signature["data_signature"] = _data_signature(
            df, data_format, arrow_table.schema, schema, disabled, disabled_columns
        )
    widget_id = element_id(
        "data_editor",
        user_key=key,
        dg=self,
        key_as_main_identity=key_as_main_identity,
        data=arrow_bytes,
        width=width,
        height=height,
        use_container_width=use_container_width,
        column_order=column_order,
        column_config_mapping=str(config),
        num_rows=num_rows,
        row_height=row_height,
        placeholder=placeholder,
        alt=alt,
        **signature,
    )
    # Cell tooltips (Blitnoï extension, docs/specs/speci_issue_7564.md).
    _tooltip_fields(config, list(df.columns), df.index.nlevels)
    styler = None
    if data_util.is_styler(data):
        uuid_source = key or self._get_delta_path_str()
        styler_uuid = hashlib.blake2b(uuid_source.encode(), digest_size=16).hexdigest()[
            :10
        ]
        data.set_uuid(styler_uuid)
        styler = data_util.styler_output(data, styler_uuid)
    columns = _columns_json(config)
    button_widgets = (
        _register_button_columns(self, button_columns) if disabled is not True else {}
    )
    edits, _ = _register(
        widget_id,
        key,
        _DataEditorSerde().deserialize,
        "string_value",
        callback,
        args,
        kwargs,
        disabled is True,
        _DataEditorSerde().serialize,
    )
    has_edits = bool(
        edits.get("edited_rows") or edits.get("deleted_rows") or edits.get("added_rows")
    )
    if has_edits:
        df = _apply_dataframe_edits(df, edits, schema)
    else:
        data_util.remember_pandas_arrow_bytes(df, arrow_bytes)
    self._enqueue(
        _blitnoi.dataframe(
            arrow_bytes,
            **_styler_fields(styler),
            alt=alt,
            columns=columns,
            column_order=column_order or [],
            row_height=row_height or None,
            placeholder=placeholder,
            width=width,
            height=None if height == "auto" else height,
            id=widget_id,
            editing_mode=_EDITING_MODES.get(num_rows, 1),
            disabled=disabled is True,
            form_id=self._current_form_id(),
            button_click_widgets=button_widgets,
            ignore_rerun=on_change == "ignore",
        ),
        # st.dataframe and st.data_editor share this proto. The schema and
        # row preview are derived facts about the payload, not parameters.
        agent_props=(
            _agent_spec.element(
                "data_editor",
                key=widget_id or None,
                data_builder=lambda: _agent_data.arrow(
                    arrow_bytes, coordinates=self._get_delta_path_str()
                ),
                # A browser user can edit the table; the agent API only reports
                # it, even when the app locks the editor.
                support="action_unsupported",
                column_config=_agent_data.described_column_config(config),
                column_order=list(column_order or []) or None,
                hide_index=_agent_data.described_hide_index(config),
                num_rows=num_rows,
                # A bool locks or unlocks the whole editor; a column list is
                # already applied to column_config.
                disabled=disabled if isinstance(disabled, bool) else None,
                on_change="ignore" if on_change == "ignore" else "rerun",
                # The text shown for missing values, which the preview reports
                # as null.
                placeholder=placeholder,
                alt=alt,
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    return _to_data_format(df, data_format)


# The data: its columns, and the kind of data each holds.


def _is_supported_index(index: Any) -> bool:
    import pandas as pd

    return type(index) in {
        pd.RangeIndex,
        pd.Index,
        pd.DatetimeIndex,
        pd.CategoricalIndex,
    } or f"{type(index).__module__}.{type(index).__qualname__}" in {
        "pandas.core.indexes.numeric.Int64Index",
        "pandas.core.indexes.numeric.Float64Index",
        "pandas.core.indexes.numeric.UInt64Index",
    }


def _fix_column_headers(df: Any) -> None:
    import pandas as pd

    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [
            "_".join(str(part) for part in header)
            for header in df.columns.to_flat_index()
        ]
    elif isinstance(df.columns.dtype, pd.StringDtype):
        return
    elif pd.api.types.infer_dtype(df.columns) != "string":
        df.columns = [str(column) for column in df.columns]


def _stringify_arrow_incompatible_columns(
    df: Any, config: Any, *, trial_conversion: bool
) -> None:
    """Turns the columns Arrow cannot hold into text, in place, and stops
    them being edited: the browser sends an edit back in the column's own
    type, which the text no longer is.

    Without `trial_conversion`, only the checks that need no conversion of
    the column apply.
    """
    for position, column_name in enumerate(df.columns):
        # The dtype tells for most columns, without a Series around them.
        if data_util._arrow_takes_dtype(data_util._column_array(df, position).dtype):
            continue
        column_data = df[column_name]
        if (
            data_util._arrow_column_fix(column_data, trial_conversion=trial_conversion)
            is not None
        ):
            _update(config, str(column_name), {"disabled": True})
            # Every fix becomes text here, the ones
            # `fix_arrow_incompatible_columns` would turn into lists
            # included: the editor cannot take a converted value back, so
            # the column is disabled either way and text reads better.
            df[column_name] = column_data.astype("string")


def _check_column_names(df: Any) -> None:
    if df.columns.empty:
        return
    if not df.columns.is_unique:
        duplicated = df.columns[df.columns.duplicated()]
        raise StreamlitAPIException(
            "All column names are required to be unique for usage with data editor. "
            f"The following column names are duplicated: {list(duplicated)}. Please "
            "rename the duplicated columns in the provided data.",
            error_id="data-editor-duplicate-column-names",
        )
    if _INDEX in df.columns:
        raise StreamlitAPIException(
            f"The column name '{_INDEX}' is reserved for the index column and can't "
            "be used for data columns. Please rename the column in the provided data.",
            error_id="data-editor-reserved-index-column-name",
        )


def _kind_via_arrow(field: Any) -> str:
    import pyarrow as pa

    kind = field.type
    checks = (
        (pa.types.is_integer, "integer"),
        (pa.types.is_floating, "float"),
        (pa.types.is_boolean, "boolean"),
        (lambda t: pa.types.is_string(t) or pa.types.is_large_string(t), "string"),
        (pa.types.is_date, "date"),
        (pa.types.is_time, "time"),
        (pa.types.is_timestamp, "datetime"),
        (pa.types.is_duration, "timedelta"),
        (pa.types.is_list, "list"),
        (pa.types.is_decimal, "decimal"),
        (pa.types.is_null, "empty"),
        (pa.types.is_binary, "bytes"),
        (pa.types.is_struct, "dict"),
    )
    return next((name for check, name in checks if check(kind)), "unknown")


def _kind_via_pandas_dtype(column: Any) -> str:
    import pandas as pd

    dtype = column.dtype
    types = pd.api.types
    if types.is_bool_dtype(dtype):
        return "boolean"
    if types.is_integer_dtype(dtype):
        return "integer"
    if types.is_float_dtype(dtype):
        return "float"
    if types.is_datetime64_any_dtype(dtype):
        return "datetime"
    if types.is_timedelta64_dtype(dtype):
        return "timedelta"
    if isinstance(dtype, pd.PeriodDtype):
        return "period"
    if isinstance(dtype, pd.IntervalDtype):
        return "interval"
    if types.is_complex_dtype(dtype):
        return "complex"
    if types.is_object_dtype(dtype) is False and types.is_string_dtype(dtype):
        return "string"
    return "unknown"


_INFERRED_KINDS = {
    "string": "string",
    "bytes": "bytes",
    "floating": "float",
    "mixed-integer-float": "float",
    "integer": "integer",
    "decimal": "decimal",
    "complex": "complex",
    "boolean": "boolean",
    "datetime64": "datetime",
    "datetime": "datetime",
    "date": "date",
    "timedelta64": "timedelta",
    "timedelta": "timedelta",
    "time": "time",
    "period": "period",
    "interval": "interval",
    "empty": "empty",
}


def _kind_via_inferred_type(column: Any) -> str:
    from pandas.api.types import infer_dtype

    return _INFERRED_KINDS.get(infer_dtype(column), "unknown")


def _data_kind(column: Any, field: Any = None) -> str:
    """The kind of data of a column, an index, or the values of a column
    as the frame stores them."""
    import pandas as pd

    if isinstance(column.dtype, pd.CategoricalDtype):
        return _kind_via_inferred_type(column.dtype.categories)
    if field is not None:
        kind = _kind_via_arrow(field)
        if kind != "unknown":
            return kind
    if column.dtype.name == "object":
        return _kind_via_inferred_type(column)
    return _kind_via_pandas_dtype(column)


def _dataframe_schema(df: Any, arrow_schema: Any) -> dict[str, str]:
    """The kind of data of the index and of each column, by name."""
    schema = {_INDEX: _data_kind(df.index)}
    for position, name in enumerate(df.columns):
        schema[str(name)] = _data_kind(
            data_util._column_array(df, position), arrow_schema.field(position)
        )
    return schema


def _check_type_compatibilities(
    df: Any, config: dict[Any, Any], schema: dict[str, str]
) -> None:
    for name in (_INDEX, *(str(column) for column in df.columns)):
        settings = config.get(name)
        if settings is None or settings.get("disabled") is True:
            continue
        type_config = settings.get("type_config")
        column_type = None if type_config is None else type_config.get("type")
        if column_type in _EDITING_COMPATIBILITY and (
            schema[name] not in _EDITING_COMPATIBILITY[column_type]
        ):
            raise StreamlitAPIException(
                f"The configured column type `{column_type}` for column `{name}` is not "
                "compatible for editing the underlying data type "
                f"`{schema[name]}`.\n\nYou have following options to "
                "fix this: 1) choose a compatible type 2) disable the column 3) convert "
                "the column into a compatible data type.",
                error_id="data-editor-incompatible-column-type",
            )


def _range_fits_int64(index: Any) -> bool:
    # Chunk boundaries can become new starts, which NumPy must be able to cast.
    # pandas can also construct RangeIndexes outside the signed 64-bit domain.
    return all(-(2**63) <= n < 2**63 for n in (index.start, index.stop, index.step))


def _data_signature(
    df: Any,
    data_format: str,
    arrow_schema: Any,
    schema: dict[str, str],
    disabled: bool | list[Any],
    disabled_columns: list[Any],
) -> str:
    """What the editor's ID keeps from the data: its shape, not its values."""
    import pandas as pd

    hasher = hashlib.blake2b(digest_size=16)

    def add(label: str, value: object) -> None:
        hasher.update(f"{label}:".encode())
        hasher.update(repr(value).encode("utf-8"))
        hasher.update(b"\x00")

    add("format", data_format)
    add("columns", tuple(df.columns))
    add("index_type", type(df.index).__name__)
    add("index_names", tuple((name is None, name) for name in df.index.names))
    index = df.index
    if not isinstance(index, pd.RangeIndex) or (
        index.start != 0 or index.stop != len(index) or index.step != 1
    ):
        hasher.update(b"index_values:")
        # pandas hashes each fixed-width numeric or string label independently.
        # Mixed object indexes need the whole index for factorization.
        import numpy as np

        block_size = _INDEX_HASH_BLOCK_SIZE
        chunkable = (
            type(index) is pd.Index
            or (type(index) is pd.RangeIndex and _range_fits_int64(index))
        ) and (
            isinstance(index.dtype, pd.StringDtype)
            or (isinstance(index.dtype, np.dtype) and index.dtype.kind in "iufb")
        )
        chunks: Iterable[Any] = (index,)
        if chunkable and len(index) > block_size:
            chunks = (
                index[start : start + block_size]
                for start in range(0, len(index), block_size)
            )
        digest = hasher.copy()
        try:
            for chunk in chunks:
                # pylint: disable-next=no-member
                hashes = pd.util.hash_pandas_object(chunk, index=False).to_numpy()  # ty: ignore[not-callable]
                digest.update(np.ascontiguousarray(hashes))
        except TypeError:
            hasher.update(str(index.tolist()).encode("utf-8"))
        else:
            hasher = digest
        hasher.update(b"\x00")
    for field in arrow_schema:
        add("field", (field.name, str(field.type), field.nullable))
    for name, kind in sorted(schema.items()):
        add("kind", (name, kind))
    add("rows", len(df))
    if disabled is True:
        add("disabled", "all")
    elif disabled is False:
        add("disabled", "none")
    else:
        add("disabled", tuple(sorted(disabled, key=repr)) or "none")
    add("disabled_columns", tuple(sorted(disabled_columns, key=repr)))
    return hasher.hexdigest()


# The edits.


def _parse_value(value: Any, kind: str) -> Any:
    """A value from the browser, as the column's kind of data holds it."""
    if value is None:
        return None
    import pandas as pd

    if kind == "timedelta" and isinstance(value, (int, float)):
        # The browser edits durations as seconds (Streamlit 1.67, #16722).
        # `unit="s"` rounds to the nearest nanosecond; an invalid value raises,
        # so that the caller skips the edit rather than store NaT.
        if not math.isfinite(value):
            raise ValueError("Duration seconds must be finite.")
        return pd.Timedelta(value, unit="s")
    try:
        if kind == "list":
            return list(value) if data_util.is_list_like(value) else [value]
        if kind == "empty":
            return list(value) if data_util.is_list_like(value) else value
        if kind == "string":
            return str(value)
        if isinstance(value, list):
            raise TypeError(  # noqa: TRY301 (reported as the cast errors are)
                "List values are only supported by list, string and empty columns."
            )
        if kind == "integer":
            return int(value)
        if kind == "float":
            return float(value)
        if kind == "boolean":
            return bool(value)
        if kind == "decimal":
            return Decimal(str(value))
        if kind == "timedelta":
            return pd.Timedelta(value)
        if kind in {"datetime", "date", "time"}:
            moment = pd.Timestamp(value)
            if pd.isna(moment):
                return None
            if kind == "datetime":
                return moment
            return moment.date() if kind == "date" else moment.time()  # ty: ignore[missing-union-attribute]
    except (ValueError, TypeError, OverflowError) as error:  # ParserError too
        _LOGGER.warning("Failed to parse value %s as %s.", value, kind, exc_info=error)
        return None
    return value


def _apply_dataframe_edits(df: Any, edits: Any, schema: dict[str, str]) -> Any:
    """`df` with the edits applied: cell edits and added rows in place, but
    deleted rows in a new frame, which is returned (Streamlit 1.67, #17795).
    The browser's edits that pandas refuses are skipped, with a warning."""
    if edits.get("edited_rows") and not _apply_numeric_edits(
        df, edits["edited_rows"], schema
    ):
        for row, changes in edits["edited_rows"].items():
            position = int(row)
            for column, value in changes.items():
                try:
                    if column == _INDEX:
                        new = _parse_value(value, schema[_INDEX])
                        # Only the edited row is relabeled, even if others
                        # share its label; no column data is copied.
                        df.index = df.index.delete(position).insert(position, new)
                    else:
                        df.iat[position, df.columns.get_loc(column)] = _parse_value(
                            value, schema[column]
                        )
                except (TypeError, ValueError, OverflowError) as error:
                    _LOGGER.warning(
                        "Failed to apply edit %r to row %s, column %s (%s). "
                        "Edit ignored.",
                        value,
                        position,
                        column,
                        schema.get(column),
                        exc_info=error,
                    )
    if edits.get("deleted_rows"):
        df = df.drop(df.index[edits["deleted_rows"]])
    if edits.get("added_rows"):
        _apply_row_additions(df, edits["added_rows"], schema)
    return df


def _apply_numeric_edits(df: Any, rows: dict[Any, Any], schema: dict[str, str]) -> bool:
    """Apply large numeric pastes by column, without changing dtype coercion.

    Validate the entire batch before writing anything. Unsupported indexes, nullable
    dtypes, conversions and invalid inputs retain the scalar path, including
    its exceptions and the edits made before an exception. Small edits avoid
    the cost of preparing a batch.
    """
    if len(rows) < 32:
        return False
    import numpy as np
    import pandas as pd

    if type(df) is not pd.DataFrame or not df.columns.is_unique:
        return False
    # Per column: its location, dtype and bounds, and the rows and values set.
    columns: dict[Any, tuple[Any, Any, Any, list[Any], list[Any]]] = {}
    dtypes = df.dtypes
    length = len(df)
    for row, changes in rows.items():
        if type(row) not in (int, str):
            return False
        try:
            position = int(row)
        except ValueError:
            return False
        if not -length <= position < length:
            return False
        for column, value in changes.items():
            if column == _INDEX and position < 0:
                # delete(-1).insert(-1, value) also moves a row label.
                return False
            if column not in columns:
                if column == _INDEX:
                    index = df.index
                    if type(index) not in (pd.Index, pd.RangeIndex):
                        return False
                    location, dtype = None, index.dtype
                else:
                    if column not in df.columns:
                        return False
                    location = df.columns.get_loc(column)
                    dtype = dtypes.iloc[location]
                if not isinstance(dtype, np.dtype):
                    return False
                kind = schema.get(column)
                if dtype.kind in "iu" and kind == "integer":
                    limits = np.iinfo(dtype)
                    bounds = (limits.min, limits.max)
                elif (dtype == np.dtype("float64") and kind == "float") or (
                    dtype == np.dtype("bool") and kind == "boolean"
                ):
                    bounds = None
                else:
                    return False
                columns[column] = (location, dtype, bounds, [], [])
            _, dtype, bounds, positions, values = columns[column]
            if bounds is not None:
                if type(value) is not int or not bounds[0] <= value <= bounds[1]:
                    return False
            elif dtype.kind == "b":
                if type(value) is not bool:
                    return False
            elif type(value) is not float and not (
                type(value) is int and -(2**53) <= value <= 2**53
            ):
                return False
            if column == _INDEX and type(value) is float and math.isnan(value):
                return False  # Index.insert normalizes floating-point NaNs.
            positions.append(position)
            values.append(value)
    index_edits = columns.pop(_INDEX, None)
    if index_edits is not None:
        _, dtype, _, positions, values = index_edits
        index = df.index
        if isinstance(index, pd.RangeIndex):
            # With at least three rows, changing any one label breaks the
            # arithmetic progression. pandas then uses a regular Index.
            # No-op edits can retain RangeIndex depending on their position.
            if (
                length < 3
                or not _range_fits_int64(index)
                or all(index[p] == v for p, v in zip(positions, values, strict=True))
            ):
                return False
            labels = np.arange(index.start, index.stop, index.step, dtype=dtype)
        else:
            labels = index.to_numpy(copy=True)
        labels[positions] = values
        df.index = pd.Index(labels, dtype=dtype, name=index.name, copy=False)
    for location, dtype, _, positions, values in columns.values():
        df.iloc[positions, location] = np.asarray(values, dtype=dtype)
    return True


def _apply_row_additions(
    df: Any, added_rows: list[dict[str, Any]], schema: dict[str, str]
) -> None:
    if _append_numeric_rows(df, added_rows, schema):
        return
    import pandas as pd

    index_type = "other"
    index_stop: Any = None
    index_step: Any = None
    if isinstance(df.index, pd.RangeIndex):
        index_type, index_stop, index_step = "range", df.index.stop, df.index.step
    elif isinstance(df.index, pd.Index) and pd.api.types.is_integer_dtype(
        df.index.dtype
    ):
        index_type = "integer"
        index_stop = 0 if df.index.empty else df.index.max() + 1
        index_step = 1
    for added_row in added_rows:
        index_value = None
        values: list[Any] = [None] * df.shape[1]
        try:
            for column, value in added_row.items():
                if column == _INDEX:
                    index_value = _parse_value(value, schema[_INDEX])
                else:
                    values[df.columns.get_loc(column)] = _parse_value(
                        value, schema[column]
                    )
        except (TypeError, ValueError, OverflowError) as error:
            # A value that cannot be parsed, such as an out-of-range duration.
            _LOGGER.warning(
                "Failed to parse added row. Row addition skipped.", exc_info=error
            )
            continue
        if index_value is not None and index_type != "range":
            if index_value in df.index:
                _LOGGER.warning(
                    "Cannot add row because its index value already exists. Row "
                    "addition skipped."
                )
                continue
            _assign_row_values(df, index_value, values)
            continue
        if index_stop is not None and index_step is not None:
            if _assign_row_values(df, index_stop, values):
                index_stop += index_step
            continue
        _LOGGER.warning(
            "Cannot automatically add row for the index of type %s without an "
            "explicit index value. Row addition skipped.",
            type(df.index).__name__,
        )


def _append_numeric_rows(
    df: Any, rows: list[dict[str, Any]], schema: dict[str, str]
) -> bool:
    """Append complete numeric rows without copying the whole frame per row.

    Only fixed-width types whose parsed values preserve their dtype qualify.
    Validate on a separate frame first, so a fallback keeps the scalar path's
    errors and partial updates. A first scalar append also preserves pandas'
    version-dependent handling of RangeIndex concatenation.
    """
    if len(rows) < 32:
        return False
    import numpy as np
    import pandas as pd

    if (
        type(df) is not pd.DataFrame
        or type(df.index) is not pd.RangeIndex
        or df.empty
        or not df.columns.is_unique
    ):
        return False
    dtypes = df.dtypes
    if any(
        dtype not in (np.dtype("int64"), np.dtype("float64"), np.dtype("bool"))
        for dtype in dtypes
    ):
        return False
    columns = set(df.columns)
    if any(row.keys() != columns for row in rows):
        return False
    start, step = df.index.stop, df.index.step
    stop = start + len(rows) * step
    if not all(-(2**63) <= value < 2**63 for value in (start, stop)):
        return False
    added = pd.DataFrame(
        {name: np.empty(len(rows), dtype=dtype) for name, dtype in dtypes.items()},
        columns=df.columns,
    )
    if not _apply_numeric_edits(added, dict(enumerate(rows)), schema):
        return False
    added.index = pd.RangeIndex(start, stop, step, name=df.index.name)
    _assign_row_values(
        df, start, [_parse_value(rows[0][name], schema[name]) for name in df.columns]
    )
    df._update_inplace(pd.concat([df, added.iloc[1:]]))
    return True


def _assign_row_values(df: Any, label: Any, values: list[Any]) -> bool:
    """Assigns a row; False when pandas refuses its values, which the browser
    sent, such as a duration finer than the column's unit."""
    try:
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore",
                message="The behavior of DataFrame concatenation with empty or all-NA "
                "entries is deprecated",
                category=FutureWarning,
            )
            # A value the column's dtype cannot hold widens it, as Streamlit's
            # `df.loc` does: a missing value makes a boolean column `object`,
            # an integer out of range makes an int64 one `float64`. pandas 3
            # warns (Pandas4Warning); pandas 4 will refuse, and the row is
            # then skipped below, as any value pandas refuses.
            warnings.filterwarnings(
                "ignore",
                message="Setting an item of incompatible dtype is deprecated",
                category=DeprecationWarning,
            )
            df.loc[label] = dict(zip(df.columns, values, strict=True))
    except (TypeError, ValueError, OverflowError) as error:
        _LOGGER.warning("Failed to add row. Row addition skipped.", exc_info=error)
        return False
    return True


# The data, in its own format again.


def _unify_missing_values(df: Any) -> Any:
    import numpy as np
    import pandas as pd

    result = df.replace([pd.NA, pd.NaT, np.nan], None)
    if int(pd.__version__.split(".", maxsplit=1)[0]) < 3:
        result = result.infer_objects()
    return result


def _single_column(df: Any) -> Any:
    if len(df.columns) != 1:
        raise StreamlitDataframeConversionError(
            f"DataFrame is expected to have a single column but has {len(df.columns)}."
        )
    return df.iloc[:, 0]


def _to_data_format(df: Any, data_format: str) -> Any:
    if data_format in _DATAFRAME_FORMATS:
        return df
    if data_format == "NUMPY_LIST":
        import numpy as np

        return np.ndarray(0) if df.empty else df.iloc[:, 0].to_numpy()
    if data_format == "NUMPY_MATRIX":
        import numpy as np

        return np.ndarray(0) if df.empty else df.to_numpy()
    if data_format == "PYARROW_TABLE":
        import pyarrow as pa

        return pa.Table.from_pandas(df)
    if data_format == "PYARROW_ARRAY":
        import pyarrow as pa

        return pa.Array.from_pandas(_single_column(df))
    if data_format == "PANDAS_SERIES":
        return _single_column(df)
    if data_format in {"POLARS_DATAFRAME", "POLARS_LAZYFRAME"}:
        import polars as pl

        return pl.from_pandas(df)
    if data_format == "POLARS_SERIES":
        import polars as pl

        return pl.from_pandas(_single_column(df))
    if data_format == "LIST_OF_RECORDS":
        return _unify_missing_values(df).to_dict(orient="records")
    if data_format == "LIST_OF_ROWS":
        return _unify_missing_values(df).to_numpy().tolist()
    if data_format == "COLUMN_INDEX_MAPPING":
        return _unify_missing_values(df).to_dict(orient="dict")
    if data_format == "COLUMN_VALUE_MAPPING":
        return _unify_missing_values(df).to_dict(orient="list")
    if data_format == "COLUMN_SERIES_MAPPING":
        return df.to_dict(orient="series")
    if data_format in {"LIST_OF_VALUES", "TUPLE_OF_VALUES", "SET_OF_VALUES"}:
        df = _unify_missing_values(df)
        values: list[Any] = []
        if len(df.columns) == 1:
            values = df.iloc[:, 0].tolist()
        elif len(df.columns) >= 1:
            raise StreamlitDataframeConversionError(
                f"DataFrame is expected to have a single column but has {len(df.columns)}."
            )
        if data_format == "TUPLE_OF_VALUES":
            return tuple(values)
        if data_format == "SET_OF_VALUES":
            return set(values)
        return values
    if data_format == "KEY_VALUE_DICT":
        df = _unify_missing_values(df)
        return {} if df.empty else df.iloc[:, 0].to_dict()
    raise StreamlitDataframeConversionError(
        f"Unsupported input data format: {data_format}"
    )
