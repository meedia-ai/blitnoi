# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A wide operations dashboard on the compact density (Blitnoï extension,
docs/specs/speci_issue_6867.md), with the side margins of 6336 and
Streamlit's own compact settings, its theme paddings among them.

    uv run blitnoi run examples/bn-ext/density_dashboard.py \\
        --blitnoi.layout.density compact --client.toolbarMode minimal \\
        --theme.paddingTop 16 --theme.paddingBottom 16

Compact halves the gaps between elements and columns, the space under the
widgets' labels, the sidebar's padding, and the inner padding of expanders,
tabs, forms and chat messages. Run it without the flag to compare: the same
page, a third taller.
"""

import numpy as np
import pandas as pd

import blitnoi as bn

bn.set_page_config(
    page_title="Operations",
    page_icon="📊",
    layout="wide",
    margin_left=16,
    margin_right=16,
)

SITES = ["Lyon", "Nantes", "Lille", "Toulouse"]
rng = np.random.default_rng(11)
hours = pd.date_range("2026-03-02 06:00", periods=48, freq="30min")
throughput = pd.DataFrame(
    {site: 300 + rng.normal(0, 25, len(hours)).cumsum() for site in SITES},
    index=hours,
).round()
queue = pd.DataFrame(
    {site: np.abs(rng.normal(40, 12, len(hours))).round() for site in SITES},
    index=hours,
)
orders = pd.DataFrame(
    {
        "Order": [f"A{n:04d}" for n in rng.integers(1000, 9999, 12)],
        "Site": rng.choice(SITES, 12),
        "Lines": rng.integers(1, 40, 12),
        "Status": rng.choice(["Picking", "Packed", "Shipped", "Held"], 12),
        "Age (min)": rng.integers(2, 240, 12),
    }
)

with bn.sidebar:
    bn.header("Filters")
    bn.multiselect("Sites", SITES, default=SITES)
    bn.date_input("Day")
    bn.slider("Window (hours)", 1, 24, 8)
    bn.selectbox("Shift", ["Morning", "Afternoon", "Night"])
    bn.toggle("Held orders only")
    bn.text_input("Order number")

bn.title("Operations, today")
metrics = [
    ("Orders", "1,284", "+6%"),
    ("Lines picked", "18,930", "+2%"),
    ("On time", "97.2%", "+0.4"),
    ("Held", "23", "-5"),
    ("Pickers", "42", "0"),
    ("Queue", "38", "-11"),
    ("Returns", "17", "+3"),
    ("Incidents", "1", "-2"),
]
for column, (label, value, delta) in zip(
    bn.columns(len(metrics)), metrics, strict=True
):
    column.metric(label, value, delta)

left, right = bn.columns(2)
left.subheader("Throughput")
left.line_chart(throughput, height=220)
right.subheader("Queue")
right.area_chart(queue, height=220)

bn.subheader("Oldest open orders")
bn.dataframe(orders.sort_values("Age (min)", ascending=False), hide_index=True)

density = bn.get_option("blitnoi.layout.density")
bn.caption(
    f"Density: **{density}**. "
    + (
        "Compact halves the gaps between elements, the labels' space, the "
        "sidebar's padding and the insides of expanders, tabs, forms and chat "
        "messages."
        if density == "compact"
        else "Run with `--blitnoi.layout.density compact` to see the same page "
        "with its gaps halved."
    )
)
