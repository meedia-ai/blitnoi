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
# Parts adapted from Streamlit 1.66's `streamlit.elements.arrow` and
# `streamlit.elements.lib.column_config_utils` for Blitnoï.
"""Data elements, with the signatures and rules of Streamlit 1.66:
`st.dataframe` and `st.table`.

As in Streamlit, the data becomes a pandas DataFrame, then an Arrow IPC
stream built with pyarrow, which the browser gets as is. Apps that show data
have pandas and pyarrow already; Blitnoï imports them only when data needs
them.
"""

from __future__ import annotations

import copy
import json  # what Streamlit also writes, byte for byte (see blitnoi._json)
import logging
from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any

from blitnoi import (
    _agent_spec,
    _alt,
    _blitnoi,
    _docs,
    _json,
    _lazy_dataframe,
    _sparsify,
)
from blitnoi import _dataframe_util as data_util
from blitnoi._commands import _check_height, _check_width
from blitnoi._extra_widgets import _check_policies
from blitnoi._state import element_id
from blitnoi._vega_charts import ReadOnlyAttributeDictionary
from blitnoi._widgets import _register
from blitnoi.column_config import ButtonColumnResult
from blitnoi.errors import (
    StreamlitAPIException,
    StreamlitIncompatibleParametersError,
    StreamlitInvalidParameterTypeError,
    StreamlitValueError,
)

if TYPE_CHECKING:
    from blitnoi._delta_generator import DeltaGenerator

_LOGGER = logging.getLogger(__name__)
# Column config keys: the index, and columns named by their position.
_INDEX = "_index"
_POSITION_PREFIX = "_pos:"
# Formats whose index means nothing, which Streamlit hides.
_INDEXLESS_FORMATS = {
    "SET_OF_VALUES", "TUPLE_OF_VALUES", "LIST_OF_VALUES", "NUMPY_LIST",
    "NUMPY_MATRIX", "LIST_OF_RECORDS", "LIST_OF_ROWS", "COLUMN_VALUE_MAPPING",
    "PANDAS_ARRAY", "PANDAS_INDEX", "POLARS_DATAFRAME", "POLARS_SERIES",
    "POLARS_LAZYFRAME", "PYARROW_ARRAY",
}  # fmt: skip
# Formats without meaningful column names, whose header st.table hides.
_HEADERLESS_FORMATS = {
    "KEY_VALUE_DICT", "LIST_OF_ROWS", "LIST_OF_VALUES", "NUMPY_LIST", "NUMPY_MATRIX",
    "SET_OF_VALUES", "TUPLE_OF_VALUES", "PANDAS_ARRAY", "PYARROW_ARRAY",
}  # fmt: skip
# Table.BorderMode numbers.
_ALL_BORDERS, _NO_BORDERS, _HORIZONTAL_BORDERS = 0, 1, 2


@_docs.extends(_docs.callback("on_select"))
def dataframe(
    self: DeltaGenerator,
    data: Any = None,
    width: int | str = "stretch",
    height: int | str = "auto",
    *,
    use_container_width: bool | None = None,
    hide_index: bool | None = None,
    column_order: Iterable[str] | None = None,
    column_config: Mapping[Any, Any] | None = None,
    key: str | int | None = None,
    on_select: str | Callable[..., Any] = "ignore",
    selection_mode: Any = "multi-row",
    selection_default: Any = None,
    row_height: int | None = None,
    placeholder: str | None = None,
    lazy: bool | None = None,
    alt: str | None = None,
    sparsify: bool | str | None = False,
) -> Any:
    import pyarrow as pa

    alt = _alt.normalize_alt(alt)
    sparse = _sparsify.normalize(sparsify)
    # Cell tooltips read their values from the rows the browser has: all of
    # them (Blitnoï extension, docs/specs/speci_issue_7564.md, FR-5).
    tooltips = _wants_tooltips(column_config)
    if tooltips and lazy is True:
        raise StreamlitAPIException(
            "`lazy=True` is not supported with `tooltip_field`. Set `lazy=False` "
            "or remove `tooltip_field` from `column_config`.",
            error_id="lazy-tooltip-unsupported",
        )
    if sparse and lazy is True:
        raise StreamlitAPIException(
            "`lazy=True` is not supported with `sparsify`. Set `lazy=False` or "
            "`sparsify=False`.",
            error_id="lazy-sparsify-unsupported",
        )
    if on_select not in {"ignore", "rerun"} and not callable(on_select):
        raise StreamlitValueError(
            "on_select", ["'rerun'", "'ignore'", "a callback function"]
        )
    selecting = on_select != "ignore"
    if selection_default is not None and not selecting:
        raise StreamlitIncompatibleParametersError(
            "selection_default",
            "on_select='ignore'",
            explanation=(
                "Set `on_select` to `'rerun'` or a callback to use `selection_default`."
            ),
        )
    key = None if key is None else str(key)
    selection_modes: set[str] = set()
    callback = None
    if selecting:
        callback = _check_policies(
            self, key, on_select if callable(on_select) else None
        )
        selection_modes = _normalize_selection_mode(selection_mode)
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
    _check_width(width, allow_content=True)
    _check_height(height, allow_content=True, also=("auto",))
    # Whether the rows go at once, or as the browser asks for them.
    # Sparsified labels need every row, in the order the grid shows them.
    resolved = _lazy_dataframe.resolve_lazy_source(
        data, False if sparse or tooltips else lazy, is_selection_activated=selecting
    )
    eager_data = data
    lazy_source = None
    if isinstance(resolved, _lazy_dataframe.EagerDataframeFallback):
        eager_data = resolved.data
    else:
        lazy_source = resolved
        if lazy_source is not None and _lazy_dataframe.is_source(data):
            # A source object has no rows of its own to send at once.
            eager_data = None

    column_config, button_columns = _extract_button_columns(column_config)
    config = _column_config(column_config)
    styler = None
    has_range_index = False
    lazy_fields = None
    if lazy_source is not None:
        # None outside a run, which sends all the rows.
        lazy_fields = _lazy_dataframe.lazy_fields(lazy_source, self)
    if lazy_source is not None and lazy_fields is None and eager_data is None:
        # Outside a run, a source object's rows go at once, as a table.
        eager_data = _lazy_dataframe.materialize(lazy_source)
    if lazy_source is not None and lazy_fields is not None:
        if data_util.data_format(data) in _INDEXLESS_FORMATS or (
            eager_data is None and _lazy_dataframe.indexless(lazy_source)
        ):
            _update(config, _INDEX, {"hidden": True})
        arrow = b""
        num_rows = lazy_source.row_count or 0
        column_names = list(lazy_source.schema.names)
    elif isinstance(eager_data, pa.Table):
        arrow = data_util.arrow_table_bytes(eager_data)
        num_rows, column_names = eager_data.num_rows, list(eager_data.column_names)
        if tooltips:
            index_count, data_names = _arrow_columns(eager_data.schema)
            _tooltip_fields(config, data_names, index_count)
    else:
        import pandas as pd

        data_format = data_util.data_format(data)
        if data_util.is_styler(data):
            styler = data_util.styler_output(data, _default_uuid(self))
        df = data_util.to_pandas(eager_data)
        has_range_index = isinstance(df.index, pd.RangeIndex)
        if data_format in _INDEXLESS_FORMATS:
            _update(config, _INDEX, {"hidden": True})
        arrow = data_util.pandas_to_arrow_bytes(df)
        num_rows, column_names = len(df), list(df.columns)
        if tooltips:
            _tooltip_fields(config, column_names, df.index.nlevels)
    if hide_index is not None:
        _update(config, _INDEX, {"hidden": hide_index})
    elif selecting and has_range_index and selection_modes & _ROW_SELECTION_MODES:
        # Row numbers of a range index mean nothing next to the checkboxes.
        _update(config, _INDEX, {"hidden": True})
    columns = _columns_json(config)
    button_widgets = _register_button_columns(self, button_columns)
    order = list(column_order) if column_order else []
    fields: dict[str, Any] = {
        "alt": alt,
        "sparsify": _sparsify.field(sparse),
        **_styler_fields(styler),
        "columns": columns,
        "column_order": order,
        "row_height": row_height or None,
        "placeholder": placeholder,
        "width": width,
        "height": None if height == "auto" else height,
        "form_id": self._current_form_id() if button_columns or selecting else "",
        "button_click_widgets": button_widgets,
        **(lazy_fields or {}),
    }
    lazy_marshalled = lazy_fields is not None

    def agent_props(delta: _blitnoi.Delta, widget_id: str | None) -> str | None:
        """Streamlit 1.67's description of the dataframe, built only while
        recording: a lazy table is previewed from its first chunk."""
        if not _agent_spec.is_recording():
            return None
        from blitnoi import _agent_data  # noqa: PLC0415

        return _agent_spec.element(
            "dataframe",
            key=widget_id or key,
            data_builder=(
                lambda: (
                    _agent_data.lazy_dataframe_data(
                        _agent_data.element_proto(delta).lazy_data
                    )
                    if lazy_marshalled
                    else _agent_data.arrow(
                        arrow, coordinates=self._get_delta_path_str()
                    )
                )
            ),
            support="action_unsupported" if selecting or button_columns else None,
            column_config=_agent_data.described_column_config(config),
            column_order=order or None,
            hide_index=_agent_data.described_hide_index(config),
            selection_mode=sorted(selection_modes) or None,
            on_select="rerun" if selecting else None,
            placeholder=placeholder,
            alt=alt,
        )

    if not selecting:
        delta = _blitnoi.dataframe(arrow, **fields)
        return self._enqueue(delta, agent_props=agent_props(delta, None))

    modes = sorted(_SELECTION_MODE_NUMBERS[mode] for mode in selection_modes)
    validated_default = None
    default_json = None
    if selection_default is not None:
        validated_default = _validate_selection_state(
            selection_default, num_rows, column_names, selection_modes
        )
        default_json = json.dumps(validated_default)
    widget_id = element_id(
        "dataframe",
        user_key=key,
        dg=self,
        key_as_main_identity=frozenset({"selection_mode", "is_selection_activated"}),
        data=arrow,
        width=width,
        height=height,
        use_container_width=use_container_width,
        column_order=order,
        column_config=columns,
        selection_mode=tuple(sorted(selection_modes)),
        is_selection_activated=selecting,
        selection_default=default_json,
        row_height=row_height,
        placeholder=placeholder,
        alt=alt,
    )
    serde = _DataframeSelectionSerde(
        validated_default, "single-row-required" in selection_modes, num_rows
    )
    state, changed = _register(
        widget_id,
        key,
        serde.deserialize,
        "string_value",
        callback,
        None,
        None,
        False,
        serde.serialize,
    )
    widget_fields: dict[str, Any] = {
        "id": widget_id,
        "selection_mode": modes,
        "selection_default": default_json,
    }
    if changed:
        # A selection set through st.session_state, kept to what fits.
        validated = _validate_selection_state(
            state, num_rows, column_names, selection_modes
        )
        delta = _blitnoi.dataframe(
            arrow,
            **fields,
            **widget_fields,
            selection_state=json.dumps(validated),
            set_value=True,
        )
        self._enqueue(delta, agent_props=agent_props(delta, widget_id))
        return DataframeState(
            {"selection": DataframeSelectionState(validated["selection"])}
        )
    delta = _blitnoi.dataframe(arrow, **fields, **widget_fields)
    self._enqueue(delta, agent_props=agent_props(delta, widget_id))
    return DataframeState(state)


_docs.extend(dataframe, _sparsify.DATAFRAME_DOC)


def table(
    self: DeltaGenerator,
    data: Any = None,
    *,
    border: bool | str = True,
    width: int | str = "stretch",
    height: int | str = "content",
    hide_index: bool | None = None,
    hide_header: bool | None = None,
    alt: str | None = None,
    sparsify: bool | str | None = False,
) -> DeltaGenerator:
    sparse = _sparsify.normalize(sparsify)
    _check_width(width, allow_content=True)
    _check_height(height, allow_content=True)
    if isinstance(border, bool):
        border_mode = _ALL_BORDERS if border else _NO_BORDERS
    elif border == "horizontal":
        border_mode = _HORIZONTAL_BORDERS
    else:
        raise StreamlitValueError("border", ["True", "False", "'horizontal'"])
    data_format = data_util.data_format(data)
    if data_util.is_unevaluated(data):
        data = data_util.to_pandas(data, max_unevaluated_rows=100)
        index_hidden = hide_index if hide_index is not None else True
    else:
        # Keep the frame used to inspect the index for the IPC writer. For
        # one-shot inputs (e.g. map or a RecordBatchReader) this is also
        # the only opportunity to read the rows.
        if data_format not in {
            "PANDAS_DATAFRAME",
            "PANDAS_STYLER",
            "POLARS_DATAFRAME",
            "POLARS_SERIES",
            "PYARROW_TABLE",
        }:
            data = data_util.to_pandas(data)
        index_hidden = _index_hidden(data, hide_index, data_format)
    header_hidden = (
        hide_header if hide_header is not None else data_format in _HEADERLESS_FORMATS
    )
    default_uuid = _default_uuid(self)
    styler = (
        data_util.styler_output(data, default_uuid)
        if data_util.is_styler(data)
        else None
    )
    fields = _styler_fields(styler)
    if sparse:
        fields = _sparsify.styler_fields(
            _sparsify.displayed_frame(data),
            fields,
            default_uuid,
            sparse,
            rows=not index_hidden,
            columns=not header_hidden,
        )
    arrow = data_util.to_arrow_bytes(data)
    normalized_alt = _alt.normalize_alt(alt)
    agent_props = None
    if _agent_spec.is_recording():
        from blitnoi import _agent_data  # noqa: PLC0415

        # The schema and preview are derived facts; `border` is styling
        # (Streamlit 1.67).
        agent_props = (
            _agent_spec.element(
                "table",
                data_builder=lambda: _agent_data.arrow(
                    arrow, coordinates=self._get_delta_path_str()
                ),
                hide_index=index_hidden,
                hide_header=header_hidden,
                caption=fields["styler_caption"] or None,
                alt=normalized_alt,
            )
            if _agent_spec.ACTIVE
            else None
        )
    return self._enqueue(
        _blitnoi.table(
            arrow,
            **fields,
            border_mode=border_mode,
            hide_index=index_hidden,
            hide_header=header_hidden,
            width=width,
            height=height,
            alt=normalized_alt,
        ),
        agent_props=agent_props,
    )


_docs.extend(table, _sparsify.DOC)


def _index_hidden(data: Any, hide_index: bool | None, data_format: str) -> bool:
    """Whether st.table hides the index: by default, when it only numbers rows."""
    import pandas as pd

    if hide_index is not None:
        return hide_index
    if data_format == "PYARROW_TABLE" and b"pandas" not in (data.schema.metadata or {}):
        # Without pandas metadata Arrow supplies a default RangeIndex.
        return True
    if data_util.is_styler(data):
        data = data.data
    if not isinstance(data, pd.DataFrame):
        data = data_util.to_pandas(data)
    return isinstance(data.index, pd.RangeIndex)


def _default_uuid(dg: DeltaGenerator) -> str:
    """The uuid a Styler without one gets: from where the element goes, as in
    Streamlit."""
    cursor = dg._active_dg._cursor
    return str(hash(str(cursor.delta_path) if cursor is not None else "[]"))


def _styler_fields(styler: dict[str, Any] | None) -> dict[str, Any]:
    if styler is None:
        return {
            "styler_uuid": None,
            "styler_caption": "",
            "styler_styles": "",
            "styler_display_values": None,
        }
    return {
        "styler_uuid": styler["uuid"],
        "styler_caption": styler["caption"],
        "styler_styles": styler["styles"],
        "styler_display_values": styler["display_values"],
    }


# Selections.

_SELECTION_MODE_NUMBERS = {
    "single-row": 0,
    "multi-row": 1,
    "single-column": 2,
    "multi-column": 3,
    "single-cell": 4,
    "multi-cell": 5,
    "single-row-required": 6,
}
_ROW_SELECTION_MODES = {"single-row", "single-row-required", "multi-row"}


class DataframeSelectionState(ReadOnlyAttributeDictionary):
    """The rows, columns and cells selected."""


class DataframeState(ReadOnlyAttributeDictionary):
    """What a dataframe with selections returns: its `selection`."""

    def __getitem__(self, key: Any) -> Any:
        if key == "selection":
            item = dict.__getitem__(self, key)
            if not isinstance(item, DataframeSelectionState):
                item = DataframeSelectionState(item)
                dict.__setitem__(self, key, item)
            return item
        return super().__getitem__(key)


def _normalize_selection_mode(selection_mode: Any) -> set[str]:
    modes = {selection_mode} if isinstance(selection_mode, str) else set(selection_mode)
    if not modes <= set(_SELECTION_MODE_NUMBERS):
        raise StreamlitValueError(
            "selection_mode", [f"'{mode}'" for mode in sorted(_SELECTION_MODE_NUMBERS)]
        )
    row_modes = modes & _ROW_SELECTION_MODES
    if len(row_modes) > 1:
        raise StreamlitIncompatibleParametersError(
            *(f"selection_mode='{mode}'" for mode in sorted(row_modes)),
            explanation="Only one row selection mode can be specified.",
        )
    if modes >= {"single-column", "multi-column"}:
        raise StreamlitIncompatibleParametersError(
            "selection_mode='single-column'", "selection_mode='multi-column'"
        )
    if modes >= {"single-cell", "multi-cell"}:
        raise StreamlitIncompatibleParametersError(
            "selection_mode='single-cell'", "selection_mode='multi-cell'"
        )
    return modes


def _validate_selection_state(
    value: Any, num_rows: int, column_names: list[Any], modes: set[str]
) -> dict[str, Any]:
    """The selection, without what the data or the modes do not allow."""
    if not isinstance(value, dict) or not isinstance(value.get("selection"), dict):
        raise StreamlitAPIException(
            "Selection state must be a dictionary with a 'selection' key containing "
            "'rows', 'columns', and 'cells' arrays.",
            error_id="dataframe-invalid-selection-state",
        )
    selection = value["selection"]
    validated: dict[str, Any] = {"rows": [], "columns": [], "cells": []}
    names = set(column_names)
    rows = selection.get("rows")
    if isinstance(rows, list) and modes & _ROW_SELECTION_MODES:
        valid_rows = list(
            dict.fromkeys(
                row for row in rows if isinstance(row, int) and 0 <= row < num_rows
            )
        )
        validated["rows"] = valid_rows if "multi-row" in modes else valid_rows[:1]
    if "single-row-required" in modes and num_rows > 0 and not validated["rows"]:
        validated["rows"] = [0]
    columns = selection.get("columns")
    if isinstance(columns, list) and modes & {"single-column", "multi-column"}:
        valid_columns = list(
            dict.fromkeys(
                name for name in columns if isinstance(name, str) and name in names
            )
        )
        validated["columns"] = (
            valid_columns if "multi-column" in modes else valid_columns[:1]
        )
    cells = selection.get("cells")
    if isinstance(cells, list) and "single-cell" in modes:
        valid_cells = list(
            dict.fromkeys(
                (cell[0], cell[1])
                for cell in cells
                if isinstance(cell, (list, tuple))
                and len(cell) == 2
                and isinstance(cell[0], int)
                and 0 <= cell[0] < num_rows
                and isinstance(cell[1], str)
                and cell[1] in names
            )
        )
        validated["cells"] = valid_cells[:1]
    return {"selection": validated}


class _DataframeSelectionSerde:
    def __init__(
        self, selection_default: Any, is_required_row_mode: bool, num_rows: int
    ) -> None:
        self.selection_default = selection_default
        self.is_required_row_mode = is_required_row_mode
        self.num_rows = num_rows

    def deserialize(self, ui_value: str | None) -> DataframeState:
        empty: dict[str, Any] = {"selection": {"rows": [], "columns": [], "cells": []}}
        if ui_value is not None:
            state: Any = _json.loads(ui_value)
        elif self.selection_default is not None:
            state = {"selection": dict(self.selection_default["selection"])}
        else:
            state = empty
        if "selection" not in state:
            state = empty
        selection = state["selection"]
        selection.setdefault("rows", [])
        selection.setdefault("columns", [])
        selection["cells"] = [tuple(cell) for cell in selection.get("cells", [])]
        if self.is_required_row_mode and self.num_rows > 0 and not selection["rows"]:
            selection["rows"] = [0]
        state["selection"] = DataframeSelectionState(selection)
        return DataframeState(state)

    def serialize(self, state: Any) -> str:
        return json.dumps(state)


# Button columns.


def _extract_button_columns(
    column_config: Mapping[Any, Any] | None,
) -> tuple[dict[Any, Any] | None, dict[str, ButtonColumnResult]]:
    """The column config with the config of each button column, and the
    button columns with a key, by column."""
    buttons: dict[str, ButtonColumnResult] = {}
    if column_config is None:
        return None, buttons
    processed: dict[Any, Any] = {}
    for column, config in column_config.items():
        if isinstance(config, ButtonColumnResult):
            name = (
                f"{_POSITION_PREFIX}{column}"
                if isinstance(column, int)
                else str(column)
            )
            buttons[name] = config
            processed[column] = config.config
        else:
            processed[column] = config
    return processed, buttons


def _register_button_columns(
    dg: DeltaGenerator, buttons: dict[str, ButtonColumnResult]
) -> dict[str, str]:
    """Registers the buttons of each button column as a widget, whose value
    is the click: its row and label."""
    widgets = {}
    for column, button in buttons.items():
        callback = _check_policies(
            dg,
            button.key,
            button.on_click,
            writes_allowed=False,
            param_name="on_click",
        )
        widget_id = element_id(
            "dataframe_button", user_key=button.key, dg=dg, key_as_main_identity=True
        )
        _register(
            widget_id,
            button.key,
            _button_click,
            "string_trigger_value",
            callback,
            button.args,
            button.kwargs,
            False,
            lambda value: None if value is None else json.dumps(value),
        )
        widgets[column] = widget_id
    return widgets


class ButtonColumnClickState(ReadOnlyAttributeDictionary):
    """The click of a button column: its row and label."""


def _button_click(ui_value: str | None) -> ButtonColumnClickState | None:
    if not ui_value:
        return None
    parsed = _json.loads(ui_value)
    row = parsed.get("row") if isinstance(parsed, dict) else None
    if (
        not isinstance(row, int)
        or isinstance(row, bool)
        or not isinstance(parsed.get("label"), str)
    ):
        raise StreamlitAPIException(
            "Invalid button click state: expected {row: int, label: str}.",
            error_id="button-column-invalid-click-state",
        )
    if row < 0:
        raise StreamlitAPIException(
            f"Invalid button click row index: {row}. Row must be >= 0.",
            error_id="button-column-invalid-click-row",
        )
    return ButtonColumnClickState(parsed)


def _column_config(column_config: Mapping[Any, Any] | None) -> dict[Any, Any]:
    """The column config as the browser takes it: None hides a column, and a
    string labels it."""
    if column_config is None:
        return {}
    mapping: dict[Any, Any] = {}
    for column, config in column_config.items():
        if config is None:
            mapping[column] = {"hidden": True}
        elif isinstance(config, str):
            mapping[column] = {"label": config}
        elif isinstance(config, ButtonColumnResult):
            mapping[column] = copy.deepcopy(config.config)
        elif isinstance(config, dict):
            mapping[column] = copy.deepcopy(config)
        else:
            raise StreamlitInvalidParameterTypeError(
                "column_config",
                type(config).__name__,
                ["None", "str", "dict"],
                detail=f"Invalid configuration for column `{column}`.",
            )
    return mapping


def _wants_tooltips(column_config: Mapping[Any, Any] | None) -> bool:
    """Whether a column of the config shows tooltips from another column
    (Blitnoï extension, docs/specs/speci_issue_7564.md)."""
    for value in (column_config or {}).values():
        config = value.config if isinstance(value, ButtonColumnResult) else value
        if isinstance(config, dict) and config.get("tooltip_field") is not None:
            return True
    return False


def _arrow_columns(schema: Any) -> tuple[int, list[Any]]:
    """How many index columns the browser finds in an Arrow table, and the
    names of the others, in their order: as it reads pandas' metadata."""
    metadata = (schema.metadata or {}).get(b"pandas")
    index_columns = json.loads(metadata).get("index_columns", []) if metadata else []
    physical = {column for column in index_columns if isinstance(column, str)}
    return len(index_columns), [name for name in schema.names if name not in physical]


def _tooltip_fields(
    mapping: dict[Any, Any], column_names: list[Any], index_count: int
) -> None:
    """Replaces each column's `tooltip_field`, a name, by the position the
    browser reads the tooltips at: after the index columns, among the data
    columns, hidden ones included (docs/specs/speci_issue_7564.md, FR-2)."""
    for column, config in mapping.items():
        if not isinstance(config, dict):
            continue
        field = config.pop("tooltip_field", None)
        if field is None:
            continue
        if field not in column_names:
            raise StreamlitAPIException(
                f"The `tooltip_field` of the column `{column}`, `{field}`, is not "
                "a column of the data.",
                error_id="tooltip-field-unknown",
            )
        config["blitnoi_tooltip"] = index_count + column_names.index(field)


def _update(mapping: dict[Any, Any], column: Any, config: dict[str, Any]) -> None:
    mapping.setdefault(column, {}).update(config)


def _columns_json(mapping: dict[Any, Any]) -> str:
    try:
        return json.dumps(
            {
                f"{_POSITION_PREFIX}{column!s}"
                if isinstance(column, int)
                else column: (config)
                for column, config in _without_none(mapping).items()
            },
            allow_nan=False,
        )
    except ValueError as error:
        raise StreamlitAPIException(
            f"The provided column config cannot be serialized into JSON: {error}"
        ) from error


def _without_none(values: Mapping[Any, Any]) -> dict[Any, Any]:
    return {
        key: _without_none(value) if isinstance(value, dict) else value
        for key, value in values.items()
        if value is not None
    }
