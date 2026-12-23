# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The data of an app page as an Excel workbook, a Blitnoï extension
(docs/specs/speci_issue_12325.md): one sheet per dataframe, data editor and
static table, with the columns it showed and typed values, after a Contents
sheet that lists them and the page's metrics.

The workbook is written from the snapshot's messages (611) by XlsxWriter, in
`constant_memory` mode: rows go to the file as they are written, so that a
table of a million rows does not sit in memory as cells.
"""

from __future__ import annotations

import datetime
import io
import math
import re
from collections.abc import Iterator
from numbers import Integral
from pathlib import Path
from typing import Any

from blitnoi.errors import StreamlitAPIException
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsgList

# Excel's limits: rows below the header, columns, characters in a cell.
EXCEL_ROWS = 1_048_575
EXCEL_COLUMNS = 16_384
MAX_TEXT = 32_767
MAX_SHEET_NAME = 31
CONTENTS = "Contents"
MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
INSTALL = 'pip install "blitnoi[xlsx]"'
# The workbook's creation date, fixed so that one page gives the same bytes,
# as the zip's entries (611, FR-14).
_CREATED = datetime.datetime(1980, 1, 1)
_SAMPLE = 100
_WIDTHS = (8, 60)
_FORBIDDEN = re.compile(r"[\[\]:*?/\\]")
_KINDS = {"dataframe": "dataframe", "table": "table"}
_DATE = "yyyy-mm-dd"
_DATETIME = "yyyy-mm-dd hh:mm:ss"
_TIME = "hh:mm:ss"


def _no_writer() -> StreamlitAPIException:
    return StreamlitAPIException(
        f"The xlsx format needs XlsxWriter: {INSTALL}",
        error_id="export-no-xlsxwriter",
    )


def plain(markdown: str) -> str:
    """The text of a heading's Markdown."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", markdown)
    text = re.sub(r":material/[a-z0-9_]+:", "", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"(\*\*|__|~~|`)", "", text)
    return " ".join(text.split())


def sheet_name(heading: str | None, rank: int, taken: set[str]) -> str:
    """A sheet's name: its heading as Excel allows it, or "Table <rank>";
    made unique among `taken`, which it joins."""
    name = " ".join(_FORBIDDEN.sub(" ", heading or "").split()).strip("'").strip()
    name = name[:MAX_SHEET_NAME].strip() or f"Table {rank}"
    unique, count = name, 1
    # "History" is Excel's own.
    while unique.lower() in taken or unique.lower() == "history":
        count += 1
        suffix = f" ({count})"
        unique = name[: MAX_SHEET_NAME - len(suffix)].rstrip() + suffix
    taken.add(unique.lower())
    return unique


def number_format(type_config: dict[str, Any], *, integers: bool = False) -> str | None:
    """The Excel number format of a column's config, None for General
    (FR-5); a column of `integers` shows no decimals where the grid shows
    none."""
    from blitnoi._report import _precision  # noqa: PLC0415

    format = type_config.get("format")  # noqa: A001
    decimals = _precision(type_config.get("step"))

    def digits(default: int) -> str:
        count = default if decimals is None else decimals
        return "0" + ("." + "0" * count if count else "")

    if not isinstance(format, str) or not format:
        return None if decimals is None else digits(0)
    if format == "localized":
        return "#,##" + digits(0 if integers else 2)
    if format == "percent":
        count = 2 if decimals is None else max(decimals - 2, 0)
        return "0" + ("." + "0" * count if count else "") + "%"
    currencies = {"dollar": ("$", 2), "euro": ("€", 2), "yen": ("¥", 0)}
    if format in currencies:
        symbol, default = currencies[format]
        return f'"{symbol}"#,##' + digits(default)
    if format == "accounting":
        body = "#,##" + digits(2)
        return f"{body};({body})"
    if format == "scientific":
        return "0.00E+00"
    if format == "engineering":
        return "##0.00E+0"
    match = re.fullmatch(r"(.*?)%(?:\.(\d+))?([diuf])(.*)", format, re.DOTALL)
    if match and "%" not in match[1].replace("%%", "") + match[4].replace("%%", ""):
        before, precision, kind, after = match.groups()
        count = int(precision) if kind == "f" and precision else 0
        if kind == "f" and precision is None:
            count = 6
        body = "0" + ("." + "0" * count if count else "")

        def quoted(text: str) -> str:
            text = text.replace("%%", "%").replace('"', "")
            return f'"{text}"' if text else ""

        return quoted(before) + body + quoted(after)
    return None


class _Writer:
    """One workbook, sheet by sheet."""

    def __init__(self, workbook: Any) -> None:
        self.workbook = workbook
        self.formats: dict[str, Any] = {}
        self.header = workbook.add_format({"bold": True})
        self.cut_texts = 0

    def format(self, number_format: str | None) -> Any:
        if number_format is None:
            return None
        if number_format not in self.formats:
            self.formats[number_format] = self.workbook.add_format(
                {"num_format": number_format}
            )
        return self.formats[number_format]

    @staticmethod
    def number(sheet: Any, row: int, column: int, value: Any, form: Any) -> int:
        number = float(value)
        if math.isnan(number):
            return 0
        if math.isinf(number):
            text = "inf" if number > 0 else "-inf"
            sheet.write_string(row, column, text)
            return len(text)
        if abs(number) >= 2**53 and isinstance(value, Integral):
            # Beyond a double's precision: the digits as text.
            text = str(int(value))
            sheet.write_string(row, column, text)
            return len(text)
        sheet.write_number(row, column, number, form)
        return min(len(f"{number:g}"), 20) if row <= _SAMPLE else 0

    def cell(self, sheet: Any, row: int, column: int, value: Any, form: Any) -> int:
        """Write one value (FR-4) and measure its text within the width sample."""
        import numpy as np  # noqa: PLC0415
        import pandas as pd  # noqa: PLC0415

        if value is None or value is pd.NaT:
            return 0
        if isinstance(value, (bool, np.bool_)):
            sheet.write_boolean(row, column, bool(value))
            return 5
        if isinstance(value, (int, float, np.integer, np.floating)):
            return self.number(sheet, row, column, value, form)
        if isinstance(value, pd.Timestamp):
            if value.tzinfo is not None:
                value = value.tz_localize(None)
            value = value.to_pydatetime()
        if isinstance(value, datetime.datetime):
            if value.tzinfo is not None:
                value = value.replace(tzinfo=None)
            sheet.write_datetime(row, column, value, self.format(_DATETIME))
            return 19
        if isinstance(value, datetime.date):
            sheet.write_datetime(row, column, value, self.format(_DATE))
            return 10
        if isinstance(value, datetime.time):
            sheet.write_datetime(
                row, column, value.replace(tzinfo=None), self.format(_TIME)
            )
            return 8
        if isinstance(value, np.datetime64):
            return self.cell(sheet, row, column, pd.Timestamp(value), form)
        if isinstance(value, float) or (
            not isinstance(value, (str, list, dict, tuple, bytes))
            and _is_missing(value)
        ):
            return 0
        text = value if isinstance(value, str) else _text_of(value)
        if len(text) > MAX_TEXT:
            text = text[:MAX_TEXT]
            self.cut_texts += 1
        # Always text: never a formula, a number or a URL (N6).
        sheet.write_string(row, column, text)
        return len(text)


def _is_missing(value: Any) -> bool:
    import pandas as pd  # noqa: PLC0415

    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _text_of(value: Any) -> str:
    if isinstance(value, bytes):
        return value.hex()
    if hasattr(value, "tolist"):
        value = value.tolist()
    return str(value)


def _page(protos: bytes) -> tuple[list[tuple[tuple[int, ...], Any]], str]:
    """The page's elements in its order, each the last sent at its place,
    and the title its config gives."""
    placed: dict[tuple[int, ...], Any] = {}
    title = ""
    for message in ForwardMsgList.FromString(protos).messages:
        kind = message.WhichOneof("type")
        if kind == "page_config_changed" and message.page_config_changed.title:
            title = message.page_config_changed.title
        elif kind == "new_session":
            placed.clear()
        elif kind == "delta" and message.delta.HasField("new_element"):
            placed[tuple(message.metadata.delta_path)] = message.delta.new_element
    return sorted(placed.items()), title


def _labels(value: Any) -> str:
    if isinstance(value, tuple):
        return " / ".join(str(part) for part in value if str(part))
    return "" if value is None else str(value)


def _frame(element: Any) -> tuple[Any, list[dict[str, Any]], bool]:
    """The table an element showed: its columns, their configs, and whether
    its index is hidden."""
    import pyarrow as pa  # noqa: PLC0415

    from blitnoi import _report  # noqa: PLC0415

    kind = element.WhichOneof("type")
    data = (
        element.dataframe.arrow_data
        if kind == "dataframe"
        else element.table.arrow_data
    )
    payload = data.data
    if not payload:
        import pandas as pd  # noqa: PLC0415

        return pd.DataFrame(), [], True
    table = pa.ipc.open_stream(payload).read_all()
    if kind == "table":
        frame = table.to_pandas()
        return frame, [{} for _ in frame.columns], bool(element.table.hide_index)
    config = _report._config(element.dataframe.columns)
    frame, configs = _report.shown_arrow_columns(
        table, config, list(element.dataframe.column_order)
    )
    hidden = bool((config.get("_index") or {}).get("hidden"))
    return frame, configs, hidden


def _integers(series: Any) -> bool:
    import pandas as pd  # noqa: PLC0415

    return pd.api.types.is_integer_dtype(series.dtype) and not (
        pd.api.types.is_bool_dtype(series.dtype)
    )


def _date_values(series: Any, block_rows: int) -> Iterator[Any]:
    """Use dates if every exported timestamp is local midnight."""
    import pandas as pd  # noqa: PLC0415

    stamps = pd.Series(series, copy=False)
    zoned = stamps.dt.tz is not None

    def blocks() -> Iterator[Any]:
        for start in range(0, len(stamps), block_rows):
            block = stamps.iloc[start : start + block_rows]
            yield block.dt.tz_localize(None) if zoned else block

    dates_only = all(
        (block.isna() | (block == block.dt.normalize())).all() for block in blocks()
    )
    for block in blocks():
        if dates_only:
            yield from block.dt.date
        elif (
            isinstance(block.array, pd.arrays.DatetimeArray)
            and not block.dt.nanosecond.any()
        ):
            yield from block.array.to_pydatetime()
        else:
            # Individual Timestamp conversions report sub-microsecond truncation.
            yield from block


def _write_sheet(
    writer: _Writer, sheet: Any, frame: Any, configs: list[Any], index_hidden: bool
) -> tuple[int, int, bool]:
    """Write a table and return its exported dimensions and column truncation."""
    import numpy as np  # noqa: PLC0415
    import pandas as pd  # noqa: PLC0415

    rows = min(len(frame), EXCEL_ROWS)
    index = frame.index
    index_columns = 0 if index_hidden else index.nlevels
    total_columns = index_columns + len(frame.columns)
    count = min(total_columns, EXCEL_COLUMNS)
    # Bound simultaneous Python date/timestamp objects across a wide sheet.
    block_rows = max(1, min(2048, 32_768 // max(1, count)))
    widths = []
    sources = []
    active = []
    for column in range(count):
        form = None
        if column < index_columns:
            header = _labels(index.names[column])
            series = index.get_level_values(column)[:rows]
        else:
            position = column - index_columns
            header = _labels(frame.columns[position])
            series = frame.iloc[:rows, position]
            config = configs[position] if position < len(configs) else {}
            type_config = config.get("type_config") or {}
            if type_config:
                form = writer.format(
                    number_format(type_config, integers=_integers(series))
                )
        widths.append(len(header))
        sheet.write_string(0, column, header, writer.header)

        write_cell = writer.cell
        if isinstance(series.dtype, np.dtype) and series.dtype.kind in "iuf":
            write_cell = writer.number
            if series.dtype.kind == "f" and rows:
                array = series.to_numpy(copy=False)
                if np.isnan(array[0]) and np.isnan(array).all():
                    continue  # The header and filter still include this blank column.
        if pd.api.types.is_datetime64_any_dtype(series.dtype):
            sources.append(_date_values(series, block_rows))
        else:
            sources.append(iter(series))
        active.append((column, form, write_cell))

    for row, values in enumerate(zip(*sources, strict=True), start=1):
        for (column, form, write_cell), value in zip(active, values, strict=True):
            width = write_cell(sheet, row, column, value, form)
            if row <= _SAMPLE and width > widths[column]:
                widths[column] = width
    for column, width in enumerate(widths):
        sheet.set_column(column, column, max(_WIDTHS[0], min(width + 2, _WIDTHS[1])))
    if count:
        sheet.freeze_panes(1, 0)
        sheet.autofilter(0, 0, rows, count - 1)
    return rows, count, total_columns > count


def write(page: Any) -> bytes:
    """The workbook of the page a snapshot holds; its sheets and what it
    could not hold go on `page`."""
    buffer = io.BytesIO()
    write_to(page, buffer)
    return buffer.getvalue()


def write_to(page: Any, target: Path | io.BytesIO) -> None:
    """Write an XLSX archive directly to disk or to an in-memory snapshot."""
    try:
        import xlsxwriter  # noqa: PLC0415
    except ModuleNotFoundError as error:
        raise _no_writer() from error

    elements, config_title = _page(page.protos)
    workbook = xlsxwriter.Workbook(
        target,
        {
            "constant_memory": True,
            "strings_to_formulas": False,
            "strings_to_urls": False,
            "strings_to_numbers": False,
        },
    )
    workbook.set_properties({"created": _CREATED})
    writer = _Writer(workbook)
    contents = workbook.add_worksheet(CONTENTS)
    taken: set[str] = {CONTENTS.lower()}
    heading: str | None = None
    title = ""
    metrics: list[tuple[str, str, str]] = []
    listed: list[tuple[str, str, int, int, str]] = []
    warnings: list[str] = []
    for path, element in elements:
        kind = element.WhichOneof("type")
        if kind == "heading":
            heading = plain(element.heading.body)
            if element.heading.tag == "h1" and not title:
                title = heading
        elif kind == "metric":
            metric = element.metric
            metrics.append((plain(metric.label), metric.body, metric.delta))
        elif kind in _KINDS:
            frame, configs, index_hidden = _frame(element)
            what = kind
            if kind == "dataframe" and element.dataframe.editing_mode:
                what = "data editor"
            rank = len(listed) + 1
            name = sheet_name(heading, rank, taken)
            sheet = workbook.add_worksheet(name)
            rows, columns, cut_columns = _write_sheet(
                writer, sheet, frame, configs, index_hidden
            )
            total = page.row_counts.get(path, len(frame))
            notes = []
            if total > rows:
                notes.append(f"Cut to {rows:,} of {total:,} rows (Excel's limit).")
                warnings.append(
                    f'Table "{name}" was cut to {rows:,} of {total:,} rows '
                    "(Excel's limit)."
                )
            if cut_columns:
                notes.append(f"Cut to {EXCEL_COLUMNS:,} columns (Excel's limit).")
                warnings.append(
                    f'Table "{name}" was cut to {EXCEL_COLUMNS:,} columns '
                    "(Excel's limit)."
                )
            listed.append((name, what, total, columns, " ".join(notes)))
    _write_contents(
        writer, contents, title or config_title or page.page_name, listed, metrics
    )
    workbook.close()
    if writer.cut_texts:
        warnings.append(
            f"{writer.cut_texts} text{'s were' if writer.cut_texts != 1 else ' was'} "
            f"cut to Excel's {MAX_TEXT:,} characters."
        )
    if not listed:
        warnings.append(
            "The page has no table: the workbook holds its Contents sheet only."
        )
    page.sheets = len(listed) + 1
    page.workbook_warnings = warnings


def _write_contents(
    writer: _Writer,
    sheet: Any,
    title: str,
    listed: list[tuple[str, str, int, int, str]],
    metrics: list[tuple[str, str, str]],
) -> None:
    """The first sheet (FR-7)."""
    big = writer.workbook.add_format({"bold": True, "font_size": 14})
    sheet.write_string(0, 0, title, big)
    row = 2
    if listed:
        for column, header in enumerate(
            ("Sheet", "Element", "Rows", "Columns", "Note")
        ):
            sheet.write_string(row, column, header, writer.header)
        for name, what, rows, columns, note in listed:
            row += 1
            reference = name.replace("'", "''")
            sheet.write_url(row, 0, f"internal:'{reference}'!A1", string=name)
            sheet.write_string(row, 1, what)
            sheet.write_number(row, 2, rows)
            sheet.write_number(row, 3, columns)
            if note:
                sheet.write_string(row, 4, note)
    else:
        sheet.write_string(row, 0, "This page has no table.")
    if metrics:
        row += 2
        for column, header in enumerate(("Metric", "Value", "Delta")):
            sheet.write_string(row, column, header, writer.header)
        for label, value, delta in metrics:
            row += 1
            sheet.write_string(row, 0, label)
            sheet.write_string(row, 1, value)
            if delta:
                sheet.write_string(row, 2, delta)
    widths = [len("Sheet"), 12, 10, 10, 20]
    for name, _, _, _, note in listed:
        widths[0] = max(widths[0], len(name))
        widths[4] = max(widths[4], len(note))
    for label, value, _ in metrics:
        widths[0] = max(widths[0], len(label))
        widths[1] = max(widths[1], len(value))
    for column, width in enumerate(widths):
        sheet.set_column(column, column, max(_WIDTHS[0], min(width + 2, _WIDTHS[1])))
