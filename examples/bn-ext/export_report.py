# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A report meant to be handed over as a static snapshot, which any web
server serves, with no Python and no app server (Blitnoï extension,
docs/specs/speci_issue_611.md), or as a PDF or an image
(docs/specs/speci_issue_11832.md).

    uv run blitnoi export examples/bn-ext/export_report.py -o report.html
    uv run blitnoi export examples/bn-ext/export_report.py \
        --query-string region=South -o south.zip
    uv run blitnoi export examples/bn-ext/export_report.py -o report.pdf
    uv run blitnoi export examples/bn-ext/export_report.py -o report.png
    uv run blitnoi export examples/bn-ext/export_report.py -o report.xlsx

report.html opens from disk, or from an email. The region comes from the
query string, so that one command exports each region's report. The PDF
and the PNG need `pip install "blitnoi[pdf]" && playwright install
chromium`; they show both tabs and the method, which the page keeps behind
a click, and the table's twelve months as text. The workbook
(docs/specs/speci_issue_12325.md, `pip install "blitnoi[xlsx]"`) has the
table as a sheet named after the region's title, its months as dates.
"""

import numpy as np
import pandas as pd

import blitnoi as bn

REGIONS = ["North", "South", "East", "West"]

wanted = bn.query_params.get("region", REGIONS[0])
region = bn.selectbox(
    "Region",
    REGIONS,
    index=REGIONS.index(wanted) if wanted in REGIONS else 0,
    key="region",
)

rng = np.random.default_rng(REGIONS.index(region))
months = pd.date_range("2025-01-01", periods=12, freq="MS")
sales = pd.DataFrame(
    {
        "Widgets": 100 + rng.normal(4, 10, 12).cumsum(),
        "Gadgets": 80 + rng.normal(6, 8, 12).cumsum(),
    },
    index=months,
).round(0)

bn.title(f"{region}: sales in 2025")
total, best = sales.sum().sum(), sales.sum(axis=1).idxmax()
first, second = bn.columns(2)
first.metric("Units sold", f"{total:,.0f}")
second.metric("Best month", f"{best:%B}")

# pylint: disable-next=unbalanced-tuple-unpacking
chart, table = bn.tabs(["Chart", "Table"])
with chart:
    bn.line_chart(sales, alt=f"Monthly units of widgets and gadgets in {region}, 2025")
with table:
    bn.dataframe(
        sales.astype(int),
        column_config={
            name: bn.column_config.NumberColumn(format="localized")
            for name in sales.columns
        },
    )
with bn.expander("Method"):
    bn.write("Made-up figures, one series per product, drawn from a seeded generator.")
