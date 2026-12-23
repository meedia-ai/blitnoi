# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A dense dashboard: the side margins cut to 16 pixels (Blitnoï extension,
docs/specs/speci_issue_6336.md), and the space above and below the page cut
by Streamlit's theme paddings.

    uv run blitnoi run examples/bn-ext/margins_dashboard.py \\
        --client.toolbarMode minimal --theme.paddingTop 16 --theme.paddingBottom 16

`theme.paddingTop` is the gap below the header when one shows; the minimal
toolbar hides it.
"""

import numpy as np
import pandas as pd

import blitnoi as bn

bn.set_page_config(
    page_title="Dense dashboard",
    page_icon="📈",
    layout="wide",
    margin_left=16,
    margin_right=16,
)

REGIONS = ["North", "South", "East", "West"]

rng = np.random.default_rng(7)
days = pd.date_range("2026-01-01", periods=90, freq="D")
sales = pd.DataFrame(
    {region: 100 + rng.normal(0.4, 3, len(days)).cumsum() for region in REGIONS},
    index=days,
).round(1)

bn.title("Sales, last 90 days")
for column, region in zip(bn.columns(len(REGIONS), gap="small"), REGIONS, strict=True):
    last, week_ago = sales[region].iloc[-1], sales[region].iloc[-8]
    column.metric(region, f"{last:,.1f}", f"{last - week_ago:+,.1f} in a week")

left, right = bn.columns([2, 1], gap="small")
with left:
    bn.line_chart(sales, height=280)
with right:
    bn.dataframe(sales.tail(8).sort_index(ascending=False), row_height=28, height=280)

with bn.container(gap="small"):
    bn.caption(
        "Without the margins, wide pages lose their sides; without the theme's "
        "paddings, Streamlit keeps 6rem above this page and 10rem below it."
    )
