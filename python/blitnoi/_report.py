# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The report layout of a PDF or PNG export, a Blitnoï extension
(docs/specs/speci_issue_11832.md, FR-4): the snapshot's messages rewritten
so that what a reader of paper cannot click to see is shown. Expanders are
open, tabs and popovers become open expanders one below the other, and
dataframes become static tables, cut to a number of rows.

Only fields of Streamlit's own messages are written (Tier 0), and every
block keeps its place, so that the delta paths of the elements in it stay
valid.
"""

from __future__ import annotations

import hashlib
import json
import math
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from blitnoi.proto.Block_pb2 import Block

# The column config's keys for the index, and for a column by its position.
_INDEX = "_index"
_POSITION = "_pos:"
CAPTION = "Showing the first {shown} of {total} rows."


def rewrite_block(block: Any) -> None:
    """An expander open; tabs, a tab or a popover as open expanders."""
    kind = block.WhichOneof("type")
    if kind == "expandable":
        block.expandable.expanded = True
    elif kind == "tab_container":
        block.ClearField("tab_container")
        block.flex_container.direction = Block.FlexContainer.VERTICAL
    elif kind == "tab":
        label = block.tab.label
        block.ClearField("tab")
        block.expandable.label = label
        block.expandable.expanded = True
    elif kind == "popover":
        label, icon = block.popover.label, block.popover.icon
        block.ClearField("popover")
        block.expandable.label = label
        block.expandable.icon = icon
        block.expandable.expanded = True


def caption(shown: int, total: int) -> str:
    """The caption below a cut table, in the session's language when
    `bn.ext.i18n` gives one."""
    from blitnoi import _i18n  # noqa: PLC0415

    try:
        text = _i18n.builtin(CAPTION) or CAPTION
    except Exception:  # noqa: BLE001 (no session: an export's own run)
        text = CAPTION
    return text.format(shown=f"{shown:,}", total=f"{total:,}")


def as_table(element: Any, max_rows: int, total: int | None = None) -> int:
    """Turns the dataframe of `element` into a static table with its rows,
    at most `max_rows` of them (0 for all), and the columns it showed;
    returns how many rows the dataframe had. `total` is that count when the
    Arrow data holds fewer rows, as for a lazy dataframe."""
    import pyarrow as pa  # noqa: PLC0415

    dataframe = element.dataframe
    arrow = dataframe.arrow_data
    table = pa.ipc.open_stream(arrow.data).read_all()
    total = table.num_rows if total is None else total
    shown = min(total, table.num_rows)
    if max_rows and shown > max_rows:
        shown = max_rows
    table = table.slice(0, shown)
    config = _config(dataframe.columns)
    styler = arrow.styler if arrow.HasField("styler") else None
    hide_index = bool(config.get(_INDEX, {}).get("hidden"))
    try:
        data, display = _columns(
            table, config, list(dataframe.column_order), styler is not None
        )
    except Exception:  # noqa: BLE001 (a frame pandas cannot rebuild)
        data, display = _bytes(table), None
    new = type(arrow)()
    new.data = data
    if styler is not None:
        new.styler.CopyFrom(styler)
        if styler.display_values:
            values = pa.ipc.open_stream(styler.display_values).read_all()
            new.styler.display_values = _bytes(values.slice(0, shown))
    elif display is not None:
        new.styler.uuid = _uuid(data)
        new.styler.display_values = display
    if shown < total:
        new.styler.uuid = new.styler.uuid or _uuid(data)
        text = caption(shown, total)
        new.styler.caption = (
            f"{new.styler.caption} {text}" if new.styler.caption else text
        )
        if not new.styler.display_values:
            new.styler.display_values = display or _display_bytes(data)
    element.ClearField("dataframe")
    element.ClearField("height_config")
    element.table.arrow_data.CopyFrom(new)
    element.table.hide_index = hide_index
    return total


def _uuid(data: bytes) -> str:
    """The Styler's ID, the same for the same table."""
    return "blitnoi" + hashlib.sha256(data).hexdigest()[:12]


def _config(columns: str) -> dict[str, Any]:
    try:
        config = json.loads(columns) if columns else {}
    except ValueError:
        return {}
    return config if isinstance(config, dict) else {}


def _bytes(table: Any) -> bytes:
    from blitnoi import _dataframe_util  # noqa: PLC0415

    return _dataframe_util.arrow_table_bytes(table)


def _display_bytes(data: bytes) -> bytes:
    """Display values that write every cell as the data holds it."""
    import pyarrow as pa  # noqa: PLC0415

    from blitnoi import _dataframe_util  # noqa: PLC0415

    frame = pa.ipc.open_stream(data).read_all().to_pandas()
    return _dataframe_util.pandas_to_arrow_bytes(frame.map(_text))


def _column_selection(
    columns: Any, levels: int, config: dict[str, Any], order: list[str]
) -> tuple[list[int], list[Any], list[dict[str, Any]]]:
    """Resolve positions, display labels and formats against the original axes."""

    def settings(position: int, name: Any) -> dict[str, Any]:
        found: dict[str, Any] = {}
        for key in (f"{_POSITION}{levels + position}", str(name)):
            value = config.get(key)
            if isinstance(value, dict):
                found.update(value)
        return found

    kept = []
    for position, name in enumerate(columns):
        column_config = settings(position, name)
        if not column_config.get("hidden"):
            kept.append((position, name, column_config))
    if order:
        by_name = {str(column[1]): column for column in kept}
        kept = [by_name[name] for name in order if name in by_name]
    positions = [position for position, _, _ in kept]
    labels = [
        cfg["label"] if isinstance(cfg.get("label"), str) and cfg["label"] else name
        for _, name, cfg in kept
    ]
    return positions, labels, [cfg for _, _, cfg in kept]


def shown_columns(
    frame: Any, config: dict[str, Any], order: list[str]
) -> tuple[Any, list[dict[str, Any]]]:
    """The visible pandas columns with their display labels and configurations."""
    positions, labels, configs = _column_selection(
        frame.columns, frame.index.nlevels, config, order
    )
    frame = frame.iloc[:, positions]
    frame.columns = labels
    return frame, configs


def shown_arrow_columns(
    table: Any, config: dict[str, Any], order: list[str]
) -> tuple[Any, list[dict[str, Any]]]:
    """Convert only the visible fields and the fields backing the pandas index."""
    if order or any(
        key != _INDEX and isinstance(cfg, dict) and cfg.get("hidden")
        for key, cfg in config.items()
    ):
        try:
            projected = _projected_columns(table, config, order)
        except (TypeError, ValueError, IndexError, KeyError, NotImplementedError):
            # Fall back when pandas can only reconstruct the complete schema.
            projected = None
        if projected is not None:
            return projected
    return shown_columns(table.to_pandas(), config, order)


def _projected_columns(
    table: Any, config: dict[str, Any], order: list[str]
) -> tuple[Any, list[dict[str, Any]]] | None:
    schema = table.schema
    names = schema.names
    metadata = schema.pandas_metadata or {}
    row_index = metadata.get("index_columns", [])
    index_names = [name for name in row_index if isinstance(name, str)]
    indices = set(index_names)
    if (
        len(set(names)) != len(names)
        or not indices.issubset(names)
        or (len(row_index) > 1 and len(index_names) != len(row_index))
    ):
        return None

    fields = [name for name in names if name not in indices]
    columns = fields
    # Plain string column labels already match the Arrow fields. Only ask
    # pandas to reconstruct the empty axes for typed, renamed or nested labels.
    axis = metadata.get("column_indexes", [])
    if (
        axis
        and not (
            len(axis) == 1
            and axis[0].get("pandas_type") == "unicode"
            and axis[0].get("numpy_type") in {"str", "string", "object"}
        )
    ) or any(
        col.get("field_name") != col.get("name")
        and col.get("field_name") not in indices
        for col in metadata.get("columns", [])
    ):
        columns = schema.empty_table().to_pandas().columns
        if len(columns) != len(fields):
            return None
    levels = max(1, len(index_names))
    positions, labels, configs = _column_selection(columns, levels, config, order)
    unique = list(dict.fromkeys(positions))
    selected = table.select([fields[p] for p in unique] + index_names)
    frame = selected.to_pandas()
    if len(unique) != len(positions):
        offsets = {position: offset for offset, position in enumerate(unique)}
        frame = frame.iloc[:, [offsets[p] for p in positions]]
    frame.columns = labels
    return frame, configs


def _columns(
    table: Any, config: dict[str, Any], order: list[str], styled: bool
) -> tuple[bytes, bytes | None]:
    """The columns the dataframe showed, in its order, under its labels, and
    the text of their cells as the grid writes them; no text when the
    dataframe had a Styler, whose own display values stand."""
    from blitnoi import _dataframe_util  # noqa: PLC0415

    frame, configs = shown_arrow_columns(table, config, order)
    data = _dataframe_util.pandas_to_arrow_bytes(frame)
    if styled:
        return data, None
    display = frame.copy()
    for column, settings in enumerate(configs):
        type_config = settings.get("type_config") or {}
        display.isetitem(
            column,
            [
                _text(value, type_config.get("format"), type_config.get("step"))
                for value in frame.iloc[:, column]
            ],
        )
    return data, _dataframe_util.pandas_to_arrow_bytes(display.astype(object))


# The text of a cell, as the grid of `st.dataframe` writes it
# (formatNumber in the bundle), where the browser's own formatting does not
# enter, or enters with the renderer's locale, en-US.


def _text(value: Any, format: Any = None, step: Any = None) -> str:  # noqa: A002
    import numpy as np  # noqa: PLC0415

    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "None"
    if isinstance(value, (bool, np.bool_)):
        return str(bool(value))
    if isinstance(value, (int, np.integer)) and not format:
        return str(int(value))
    if isinstance(value, (int, float, np.integer, np.floating)):
        number = float(value)
        if not math.isfinite(number):
            return ""
        return _number(number, format if isinstance(format, str) else "", step)
    try:
        import pandas as pd  # noqa: PLC0415

        if value is pd.NaT or (not isinstance(value, (list, dict)) and pd.isna(value)):
            return "None"
    except (TypeError, ValueError):
        pass
    return str(value)


def _precision(step: Any) -> int | None:
    """The decimals a column's step allows, as the grid reads them."""
    if not isinstance(step, (int, float)) or isinstance(step, bool) or step <= 0:
        return None
    exponent = Decimal(repr(float(step))).normalize().as_tuple().exponent
    return max(-int(exponent), 0)


def _fixed(number: float, decimals: int, *, grouped: bool = False) -> str:
    """`number` with `decimals` decimals, rounded half away from zero on its
    shortest decimal writing, as numbro and Intl round."""
    try:
        quantized = Decimal(repr(number)).quantize(
            Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP
        )
    except InvalidOperation:
        return repr(number)
    if quantized == 0:
        quantized = abs(quantized)
    return f"{quantized:,.{decimals}f}" if grouped else f"{quantized:.{decimals}f}"


def _trimmed(text: str) -> str:
    return text.rstrip("0").rstrip(".") if "." in text else text


def _intl(number: float, low: int, high: int) -> str:
    """Intl.NumberFormat("en-US") of a decimal: grouped, with between `low`
    and `high` decimals."""
    text = _fixed(number, high, grouped=True)
    if high > low and "." in text:
        whole, decimals = text.split(".")
        decimals = decimals.rstrip("0").ljust(low, "0")
        text = f"{whole}.{decimals}" if decimals else whole
    return text


def _currency(number: float, symbol: str, decimals: int) -> str:
    text = _intl(abs(number), decimals, decimals)
    sign = "-" if number < 0 and float(text.replace(",", "")) != 0 else ""  # noqa: RUF069 (the text is rounded: zero is exactly zero)
    return f"{sign}{symbol}{text}"


def _number(number: float, format: str, step: Any) -> str:  # noqa: A002
    precision = _precision(step)
    if format == "":
        if precision is not None:
            if precision == 0:
                # JavaScript's Math.round: halves go up.
                number = float(math.floor(number + 0.5))
            return _fixed(number, precision)
        if number == 0 or abs(number) >= 1e-4:
            mantissa = 4
        else:
            mantissa = abs(int(f"{number:e}".split("e")[1]))
        return _trimmed(_fixed(number, mantissa))
    if format == "plain":
        return _trimmed(_fixed(number, 20))
    if format == "localized":
        return _intl(number, precision or 0, 3 if precision is None else precision)
    if format == "percent":
        digits = None if precision is None else max(precision - 2, 0)
        return _intl(number * 100, digits or 0, 2 if digits is None else digits) + "%"
    if format == "dollar":
        return _currency(number, "$", 2 if precision is None else precision)
    if format == "euro":
        return _currency(number, "€", 2 if precision is None else precision)
    if format == "yen":
        return _currency(number, "¥", 0 if precision is None else precision)
    if format == "accounting":
        text = _fixed(abs(number), 2 if precision is None else precision, grouped=True)
        return f"({text})" if number < 0 else text
    if format in {"compact", "scientific", "engineering", "bytes"}:
        # Intl's notations, which Python does not write alike.
        return _number(number, "", step)
    return _printf(format, number) or _number(number, "", step)


def _printf(format: str, number: float) -> str | None:  # noqa: A002
    """sprintf-js's writing of a printf-style format, for the conversions
    Python's `%` writes alike; None for the others."""
    import re  # noqa: PLC0415

    conversions = re.findall(r"%[-+ 0#]*\d*(?:\.\d+)?([a-zA-Z%])", format)
    if not conversions or set(conversions) - set("difsuxXo%"):
        return None
    try:
        values = tuple(
            int(number) if kind in "diuxXo" else number
            for kind in conversions
            if kind != "%"
        )
        return re.sub(r"%([-+ 0#]*\d*(?:\.\d+)?)u", r"%\1d", format) % values
    except (TypeError, ValueError, OverflowError):
        return None
