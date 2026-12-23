# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Viewers download the page they look at, with the values they chose, as a
zip file or as one HTML file (Blitnoï extension, docs/specs/speci_issue_611.md),
as a PDF (docs/specs/speci_issue_11832.md), or its schedule as an Excel
workbook (docs/specs/speci_issue_12325.md). The deployment turns it on,
since each session then keeps its page:

    uv run blitnoi run examples/bn-ext/export_download.py \
        --blitnoi.export.inAppSnapshots true

The PDF needs `pip install "blitnoi[pdf]" && playwright install chromium`
on the server; where Chromium has no sandbox (Ubuntu 23.10 and later, a
container run as root), add --blitnoi.export.browserSandbox false.
"""

import functools

import numpy as np
import pandas as pd

import blitnoi as bn

bn.title("Loan simulator")
amount = bn.slider("Amount (€)", 10_000, 400_000, 200_000, step=10_000)
rate = bn.slider("Yearly rate (%)", 0.5, 8.0, 3.5, step=0.1)
years = bn.slider("Years", 5, 30, 20)

monthly_rate, months = rate / 1200, years * 12
payment = amount * monthly_rate / (1 - (1 + monthly_rate) ** -months)
balance = amount * (1 + monthly_rate) ** np.arange(months + 1) - payment * (
    ((1 + monthly_rate) ** np.arange(months + 1) - 1) / monthly_rate
)

first, second = bn.columns(2)
first.metric("Monthly payment", f"{payment:,.0f} €")
second.metric("Total interest", f"{payment * months - amount:,.0f} €")
bn.area_chart(
    pd.Series(balance.clip(min=0), name="Balance (€)"),
    alt=f"Balance left each month, from {amount:,} € down to 0 over {years} years",
)

enabled = bn.get_option("blitnoi.export.inAppSnapshots")
if not enabled:
    bn.info(
        "Start the app with --blitnoi.export.inAppSnapshots true to download this page."
    )
bn.subheader("Schedule")
years_left = np.arange(0, months + 1, 12)
bn.dataframe(
    pd.DataFrame(
        {"Year": years_left // 12, "Balance (€)": balance[years_left].clip(min=0)}
    ),
    hide_index=True,
    column_config={"Balance (€)": bn.column_config.NumberColumn(format="euro")},
)

zip_column, html_column, pdf_column, xlsx_column = bn.columns(4)
# The page is taken at the click, with the values above.
zip_column.download_button(
    "Download as a zip file",
    data=bn.ext.export.snapshot,
    file_name="loan.zip",
    mime="application/zip",
    on_click="ignore",
    disabled=not enabled,
)
html_column.download_button(
    "Download as one HTML file",
    data=lambda: bn.ext.export.snapshot(format="html"),
    file_name="loan.html",
    mime="text/html",
    on_click="ignore",
    disabled=not enabled,
)
# Rendered by a headless browser on the server, on A4 sheets.
pdf_column.download_button(
    "Download as PDF",
    data=functools.partial(bn.ext.export.snapshot, format="pdf"),
    file_name="loan.pdf",
    mime="application/pdf",
    on_click="ignore",
    disabled=not enabled,
)
# The schedule above as a sheet of a workbook, its balances in euros.
xlsx_column.download_button(
    "Download the data",
    data=functools.partial(bn.ext.export.snapshot, format="xlsx"),
    file_name="loan.xlsx",
    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    on_click="ignore",
    disabled=not enabled,
)
