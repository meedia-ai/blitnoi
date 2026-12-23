# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Sparsified multi-level labels in `st.table`, a Blitnoï extension
(docs/specs/speci_issue_5370.md): a label that repeats the one above it, or
to its left, shows once, at the start of its group, as pandas prints it.

The table keeps every label, for screen readers and for copying: rules
added to its Styler CSS, which Streamlit's frontend applies as it is, make
the repeated ones transparent and remove the borders inside each group. A
plain DataFrame gets a Styler payload for them, whose display values are
empty, so that its cells keep their own formatting.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from blitnoi import _dataframe_util as data_util
from blitnoi.errors import StreamlitValueError

_VALID = ["True", "False", "None", "'index'", "'columns'"]
# Tells AppTest what the table was asked for.
_MARKER = "/* blitnoi sparsify: {} */"
_TRANSPARENT = "color: transparent !important;"
_TOP = "vertical-align: top;"
_NO_BOTTOM = "border-bottom: none;"
_SPREAD = (
    "overflow: visible !important; white-space: nowrap; text-align: left !important;"
)
_NO_RIGHT = "border-right: none;"

DOC = """
sparsify : bool, "index", "columns", or None
    Whether a label of a multi-level index or header that repeats the one
    above it, or to its left, shows once, at the start of its group, as
    pandas prints it: True for both, "index" for the rows, "columns" for the
    headers, False or None for Streamlit's table. Every label stays in the
    table, for screen readers and for copying."""

DATAFRAME_DOC = """
sparsify : bool, "index", "columns", or None
    Whether a label of a multi-level row index that repeats the one above it
    shows once, at the start of its group, as pandas prints it, in the order
    the grid shows, sorted or not: True or "index" for the rows, False or
    None for Streamlit's grid. "columns" adds nothing: the grid already
    groups the upper header levels. Inside a run, the index column has no
    horizontal grid line, and the data keeps every label, for copying, CSV
    and screen readers. It cannot be used with lazy=True; with lazy=None,
    the rows load at once."""

# What a normalized value sends in st.dataframe's Blitnoï field 1001.
_FIELD: dict[str, bool | str] = {"all": True, "index": "index", "columns": "columns"}


def field(value: bool | str) -> str | None:
    """The field st.dataframe sends for a normalized value: None for False."""
    if value is True:
        return "all"
    return value or None


def of_field(text: str | None) -> bool | str:
    """The normalized value that st.dataframe's field tells."""
    return _FIELD.get(text or "", False)


def normalize(value: Any) -> bool | str:
    """False, True, "index" or "columns"."""
    if value is None or value is False:
        return False
    if value is True or (isinstance(value, str) and value in {"index", "columns"}):
        return value
    error = StreamlitValueError("sparsify", _VALID)
    error.error_id = "sparsify-invalid-value"
    raise error


def _same(first: Any, second: Any) -> bool:
    import pandas as pd

    try:
        if pd.isna(first) and pd.isna(second):
            return True
    except (TypeError, ValueError):
        pass
    try:
        return bool(first == second)
    except Exception:  # noqa: BLE001
        return False


def suppressed(labels: list[Any]) -> list[list[bool]]:
    """For each position and level, whether its label is hidden, as pandas
    decides: when it and every level above it repeat the previous position's,
    but for the innermost level, which always shows."""
    levels = len(labels[0]) if labels else 0
    hidden = []
    for position, label in enumerate(labels):
        same = position > 0
        row = []
        for level in range(levels):
            same = same and _same(label[level], labels[position - 1][level])
            row.append(same and level < levels - 1)
        hidden.append(row)
    return hidden


def _suppressed_index(index: Any) -> Any:
    """Hidden outer labels, plus an all-visible sentinel after the last row.

    MultiIndex codes compare adjacent labels without materializing tuples
    or retaining a Python list of booleans for every position. A level is
    hidden only when every outer level also repeats. Noncanonical levels
    made with verify_integrity=False keep the label-comparison path.
    """
    import numpy as np
    import pandas as pd

    levels = index.nlevels - 1
    hidden = np.zeros((len(index) + 1, levels), dtype=bool)
    if len(index) == 0 or not levels:
        return hidden
    if type(index) is not pd.MultiIndex or any(
        not level.is_unique or level.hasnans for level in index.levels[:-1]
    ):
        hidden[:-1] = np.asarray(suppressed(list(index)), dtype=bool)[:, :-1]
        return hidden
    for level, codes in enumerate(index.codes[:-1]):
        repeated = hidden[1:-1, level]
        np.equal(codes[1:], codes[:-1], out=repeated)
        if level:
            np.logical_and(repeated, hidden[1:-1, level - 1], out=repeated)
    return hidden


def _rule_positions(hidden: Any) -> Iterable[int]:
    """Skip positions outside repeated groups without scanning them in Python.

    Every hidden label also has a hidden outermost label. Include both that
    row and its predecessor, which may start the group. Dense axes keep the
    cheap range iterator instead of allocating and unboxing row indices.
    """
    import numpy as np

    outer = hidden[:, 0]
    if not outer.any():
        return ()
    active = outer[:-1] | outer[1:]
    count = np.count_nonzero(active)
    if count > len(active) // 2:
        return range(len(active))
    return (int(position) for position in np.flatnonzero(active))


def rules(frame: Any, uuid: str, *, rows: bool, columns: bool) -> str:
    """The CSS that sparsifies the table of that Styler uuid."""
    selectors: dict[str, list[str]] = {
        _TRANSPARENT: [],
        _TOP: [],
        _NO_BOTTOM: [],
        _SPREAD: [],
        _NO_RIGHT: [],
    }

    def axis(index: Any, cell: Any, shown: str, inside: str) -> None:
        hidden = _suppressed_index(index)
        for position in _rule_positions(hidden):
            for level in range(index.nlevels - 1):
                repeated = hidden[position, level]
                continues = hidden[position + 1, level]
                if not repeated and not continues:
                    continue
                selector = cell(level, position)
                if repeated:
                    selectors[_TRANSPARENT] += [selector, f"{selector} *"]
                elif continues:
                    selectors[shown] += (
                        [selector] if shown == _TOP else [selector, f"{selector} *"]
                    )
                if continues:
                    selectors[inside].append(selector)

    if rows and frame.index.nlevels > 1:
        axis(
            frame.index,
            lambda level, row: f"#T_{uuid}_level{level}_row{row}",
            _TOP,
            _NO_BOTTOM,
        )
    if columns and frame.columns.nlevels > 1:
        axis(
            frame.columns,
            lambda level, column: f"#T_{uuid} .col_heading.level{level}.col{column}",
            _SPREAD,
            _NO_RIGHT,
        )
    return "\n".join(
        f"{', '.join(cells)} {{ {declaration} }}"
        for declaration, cells in selectors.items()
        if cells
    )


def displayed_frame(data: Any) -> Any:
    """The DataFrame whose labels `st.table` shows."""
    import pandas as pd

    if data_util.is_styler(data):
        return data.data
    if isinstance(data, pd.DataFrame):
        return data
    return data_util.to_pandas(data)


def styler_fields(
    frame: Any,
    fields: dict[str, Any],
    default_uuid: str,
    value: bool | str,
    *,
    rows: bool,
    columns: bool,
) -> dict[str, Any]:
    """The Styler fields of a sparsified table: the Styler's own, or an
    empty one, with the rules after its own."""
    if fields["styler_uuid"] is None:
        import pandas as pd
        import pyarrow as pa

        # A CSS-only Styler needs an absent override at every data position.
        # Arrow's null type stores the length without a per-row value buffer.
        missing = pd.Series(
            pa.nulls(len(frame)), dtype=pd.ArrowDtype(pa.null()), index=frame.index
        )
        empty = pd.DataFrame(
            dict.fromkeys(range(len(frame.columns)), missing),
            index=frame.index,
            copy=False,
        )
        empty.columns = frame.columns
        fields = {
            "styler_uuid": default_uuid,
            "styler_caption": "",
            "styler_styles": "",
            "styler_display_values": data_util.pandas_to_arrow_bytes(empty),
        }
    css = rules(
        frame,
        fields["styler_uuid"],
        rows=rows and value in {True, "index"},
        columns=columns and value in {True, "columns"},
    )
    marker = _MARKER.format("True" if value is True else value)
    styles = "\n".join(part for part in (fields["styler_styles"], marker, css) if part)
    return {**fields, "styler_styles": styles}


def of_styles(styles: str) -> bool | str:
    """What a table's Styler CSS says it was asked for."""
    start = styles.find("/* blitnoi sparsify: ")
    if start < 0:
        return False
    value = styles[start + len("/* blitnoi sparsify: ") :].split(" ", 1)[0]
    return True if value == "True" else value
