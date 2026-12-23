# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""One chart and one table that filter each other, the chart drawn first
(Blitnoï extension, docs/specs/speci_issue_12395.md).

    uv run blitnoi run examples/bn-ext/cross_filter_dashboard.py

Click a bar: the table below shows that region's orders, and the bar chart
still shows every region, because a view is filtered by the others and never
by its own selection. Select rows in the table: the chart above them shows
those regions only, in the same run — a selection made at the bottom of the
script is in `st.session_state` before the top of the next run draws
anything, which is what declaring the views up front makes usable.

The metrics and the download are `cf.filtered`: everything filtered,
including what the view they sit next to selected.
"""

import altair as alt
import numpy as np
import pandas as pd

import blitnoi as bn

REGIONS = {"North": ["Lille", "Rouen"], "South": ["Marseille", "Nice"]}
CHANNELS = ["Store", "Online"]

rng = np.random.default_rng(12)
orders = pd.DataFrame(
    [
        (
            f"SO-{number:04d}",
            region,
            rng.choice(cities),
            rng.choice(CHANNELS),
            pd.Timestamp("2026-01-01") + pd.Timedelta(days=int(rng.integers(0, 90))),
            int(rng.integers(1, 40)),
            round(float(rng.uniform(80, 900)), 2),
        )
        for number, (region, cities) in enumerate(
            [(region, cities) for region, cities in REGIONS.items() for _ in range(60)],
            start=1,
        )
    ],
    columns=["Order", "Region", "City", "Channel", "Day", "Units", "Revenue"],
)

bn.title("Orders")

# Both views are declared before the first frame goes out: the chart, drawn
# first, has to know what the table below it filters.
cf = bn.ext.cross_filter(orders, key="orders")
cf.view("by_city", column="City")
cf.view("orders", column="Order")

# The chart. Its data is filtered by the table's selection, never by its own.
by_city = (
    cf.data("by_city").groupby(["Region", "City"], as_index=False)["Revenue"].sum()
)
pick = alt.selection_point(fields=["City"], name="pick")
chart = (
    alt.Chart(by_city)
    .mark_bar()
    .encode(
        x=alt.X("City:N", sort="-y", title=None),
        y=alt.Y("Revenue:Q", title="Revenue (€)"),
        color=alt.condition(pick, "Region:N", alt.value("#d7dde5")),
        tooltip=["City", "Region", "Revenue"],
    )
    .add_params(pick)
    .properties(height=260)
)
bn.altair_chart(
    chart,
    on_select="rerun",
    key="by_city",
    alt=f"Revenue by city, {cf.report(clear=False)}",
)

# The table, filtered by the chart's selection, never by its own rows.
bn.dataframe(
    cf.data("orders"),
    on_select="rerun",
    selection_mode="multi-row",
    hide_index=True,
    width="stretch",
    height=260,
    column_config={
        "Day": bn.column_config.DateColumn(format="DD/MM/YYYY"),
        "Revenue": bn.column_config.NumberColumn(format="%.2f €"),
    },
    alt="The orders behind the chart, with their city, day and revenue",
    key="orders",
)

# One line saying what is filtered, and a button that clears it.
cf.report()

# Everything below reads `cf.filtered`: every selection, the two views' own
# included, so the totals match what a viewer has narrowed down to.
kept = cf.filtered
revenue, units, count = bn.columns(3)
revenue.metric("Revenue", f"{kept['Revenue'].sum():,.0f} €")
units.metric("Units", f"{kept['Units'].sum():,}")
count.metric("Orders", f"{len(kept):,} of {len(orders):,}")
bn.download_button(
    "Download these orders",
    kept.to_csv(index=False),
    file_name="orders.csv",
    mime="text/csv",
)
