# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Four views that drill down into one another, a slider that filters them
all, and the filters carried in the URL (Blitnoï extension,
docs/specs/speci_issue_12395.md).

    uv run blitnoi run examples/bn-ext/cross_filter_drilldown.py

Click a region, then a channel, then brush a fortnight on the days: each
selection narrows the three other views, and every view keeps showing what
its own selection left out, so a click can always be taken back. The slider
is a filter and not a view: it narrows everything and nothing narrows it.

The table sits in a fragment of its own with `scope="app"`: a selection made
there cannot be settled by rerunning that fragment alone, since the three
charts are outside it, so the cross-filter asks for a run of the page.

"Put the filters in the URL" writes them as query parameters, and the page
reads them back on arrival: a filtered dashboard travels as a link.
"""

import altair as alt
import numpy as np
import pandas as pd
import plotly.express as px

import blitnoi as bn

REGIONS = ["North", "South", "East", "West"]
CHANNELS = ["Store", "Online", "Partner"]

rng = np.random.default_rng(7)
size = 400
orders = pd.DataFrame(
    {
        "Order": [f"SO-{number:04d}" for number in range(1, size + 1)],
        "Region": rng.choice(REGIONS, size),
        "Channel": rng.choice(CHANNELS, size),
        "Day": pd.Timestamp("2026-01-01")
        + pd.to_timedelta(rng.integers(0, 120, size), unit="D"),
        "Revenue": np.round(rng.uniform(50, 1200, size), 2),
    }
)

bn.title("Sales, drilled down")

# Every view of the run, declared before the first frame goes out.
cf = bn.ext.cross_filter(orders, key="sales")
cf.view("by_region", column="Region")
cf.view("by_channel", column="Channel")
cf.view("by_day", column="Day", mode="range")
cf.view("orders", column="Order", scope="app")

# The filters a link carries, which hold until the viewer selects something
# in that view.
cf.from_query_params()

# A widget filters every view and is filtered by none. Read before the first
# `cf.data()`, its value filters this run.
floor, ceiling = float(orders["Revenue"].min()), float(orders["Revenue"].max())
window = bn.slider("Revenue (€)", floor, ceiling, (floor, ceiling), key="window")
# A widget that holds every row is no filter: `None` keeps it out of the
# report, and out of the frames.
cf.widget(
    "window",
    None if window == (floor, ceiling) else window,
    column="Revenue",
    mode="range",
)

regions, channels = bn.columns(2)

# Region: a bar per region, filtered by the channel, the days and the table.
pick_region = alt.selection_point(fields=["Region"], name="region")
by_region = cf.data("by_region").groupby("Region", as_index=False)["Revenue"].sum()
regions.altair_chart(
    alt.Chart(by_region)
    .mark_bar()
    .encode(
        x=alt.X("Region:N", sort=REGIONS, title=None),
        y=alt.Y("Revenue:Q", title="Revenue (€)"),
        color=alt.condition(pick_region, alt.value("#2b6cb0"), alt.value("#d7dde5")),
        tooltip=["Region", "Revenue"],
    )
    .add_params(pick_region)
    .properties(height=240),
    on_select="rerun",
    key="by_region",
    alt="Revenue by region",
)

# Channel: a Plotly chart, whose points carry the value they filter on in
# `custom_data` — the one shape a cross-filter reads without a transform.
by_channel = cf.data("by_channel").groupby("Channel", as_index=False)["Revenue"].sum()
channels.plotly_chart(
    px.bar(
        by_channel,
        x="Channel",
        y="Revenue",
        custom_data=["Channel"],
        height=240,
        labels={"Revenue": "Revenue (€)"},
    ),
    on_select="rerun",
    selection_mode=("points", "box"),
    key="by_channel",
    alt="Revenue by channel",
)

# Days: brushing the axis gives an interval, in milliseconds, which the
# cross-filter reads in the column's own terms.
brush = alt.selection_interval(name="window", encodings=["x"])
by_day = (
    cf.data("by_day")
    .groupby(pd.Grouper(key="Day", freq="W"), as_index=False)["Revenue"]
    .sum()
)
bn.altair_chart(
    alt.Chart(by_day)
    .mark_area(line=True, opacity=0.4)
    .encode(x=alt.X("Day:T", title=None), y=alt.Y("Revenue:Q", title="Revenue (€)"))
    .add_params(brush)
    .properties(height=200),
    on_select="rerun",
    key="by_day",
    alt="Revenue by week",
)


@bn.fragment
def order_table() -> None:
    """A fragment of its own: a selection here reruns the page, because the
    three charts it filters are drawn outside this fragment."""
    bn.dataframe(
        cf.data("orders"),
        on_select="rerun",
        selection_mode="multi-row",
        hide_index=True,
        width="stretch",
        height=240,
        column_config={
            "Day": bn.column_config.DateColumn(format="DD/MM/YYYY"),
            "Revenue": bn.column_config.NumberColumn(format="%.2f €"),
        },
        alt="The orders the charts are drawn from",
        key="orders",
    )


order_table()

cf.report()

kept = cf.filtered
totals, share, link = bn.columns([1, 1, 2])
totals.metric("Revenue", f"{kept['Revenue'].sum():,.0f} €")
share.metric("Orders", f"{len(kept):,} of {len(orders):,}")
if link.button("Put the filters in the URL", width="stretch"):
    bn.query_params.update(cf.to_query_params())

with bn.expander("What each view selects"):
    bn.write(cf.selections or "Nothing yet: click a bar, or brush the weeks.")
