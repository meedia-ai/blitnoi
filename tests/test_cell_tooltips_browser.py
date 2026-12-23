# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Cell tooltips in a browser, on the patched bundle
(docs/specs/speci_issue_7564.md, section 8): the pointer on a cell shows
the value of the tooltip column in its row, as Markdown, in `st.dataframe`
and `st.data_editor`; an empty value and a column without a tooltip show
nothing."""

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from test_margins_browser import browser, open_app  # noqa: E402, F401

SCRIPT = """\
import pandas as pd
import pyarrow as pa

import blitnoi as bn

bn.text("first")
cars = pd.DataFrame(
    {
        "Car": ["Zoe", "Model 3", "e-208"],
        "Range": [390, 510, 362],
        "Notes": ["**Renault**, 52 kWh", "Tesla, 60 kWh", ""],
    }
)
bn.dataframe(
    cars,
    hide_index=True,
    column_config={
        "Car": bn.column_config.TextColumn(tooltip_field="Notes"),
        "Notes": None,
    },
)
bn.dataframe(
    pa.table({"Car": ["Zoe"], "Notes": ["From an Arrow table"]}),
    column_config={"Car": bn.column_config.Column(tooltip_field="Notes")},
)
bn.data_editor(
    cars.set_index("Car"),
    column_config={"Range": bn.column_config.NumberColumn(tooltip_field="Notes")},
)
"""

# The grids' rows are 35 pixels high, under a header of the same height.
ROW = 35


def tooltip(page, grid, x, row):
    """The tooltip of the cell at `x` pixels from the grid's left, in the
    row `row`, as text; None without one."""
    box = page.locator('[data-testid="stDataFrame"]').nth(grid).bounding_box()
    page.mouse.move(box["x"] + x, box["y"] + ROW + ROW // 2 + ROW * row)
    page.wait_for_timeout(900)
    content = page.locator('[data-testid="stDataFrameTooltipContent"]')
    text = content.inner_text() if content.count() else None
    bold = content.locator("strong").count() if content.count() else 0
    page.mouse.move(2, 2)
    page.wait_for_timeout(300)
    return text, bold


def test_the_cells_show_the_tooltip_column(open_app):  # noqa: F811 (test_margins_browser.open_app)
    page = open_app(SCRIPT)
    page.wait_for_timeout(1000)

    # The Markdown of the hidden column: bold text, not asterisks.
    assert tooltip(page, 0, 30, 0) == ("Renault, 52 kWh", 1)
    assert tooltip(page, 0, 30, 1) == ("Tesla, 60 kWh", 0)
    # An empty value shows nothing, nor does a column without a tooltip.
    assert tooltip(page, 0, 30, 2) == (None, 0)
    assert tooltip(page, 0, 500, 0) == (None, 0)
    # An Arrow table, whose first column is the data's.
    assert tooltip(page, 1, 30, 0)[0] == "From an Arrow table"
    # The data editor: its index first, then the column with tooltips.
    assert tooltip(page, 2, 30, 0) == (None, 0)
    assert tooltip(page, 2, 150, 1) == ("Tesla, 60 kWh", 0)
