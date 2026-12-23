# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A dashboard of nine tiles on a grid, which the viewer rearranges and finds
as they left it after a reload (Blitnoï extension,
docs/specs/speci_issue_11101.md).

    uv run blitnoi run examples/bn-ext/grid_dashboard.py

Each tile is placed once, by column and row, where nested `st.columns`
would guess proportions. Turn on "Rearrange" and drag a tile by the grip at
its top, or resize it from its bottom-right corner; the arrow keys do the
same once a handle has the focus. The headline stays where it is: it is
static. Each change reruns the app, `grid.layout` says where every tile is,
and the browser's local storage keeps it for the next visit. "Reset layout"
puts the tiles back where the script places them. Below 640 pixels of
width, the tiles stack in one column.
"""

import numpy as np
import pandas as pd

import blitnoi as bn

STORED = "dashboard-layout"

bn.set_page_config(layout="wide")
bn.title("Store operations")

rng = np.random.default_rng(11)
days = pd.date_range("2026-06-01", periods=90, freq="D")
sales = pd.DataFrame(
    {
        "Online": rng.gamma(8, 120, len(days)).round(0),
        "Stores": rng.gamma(10, 140, len(days)).round(0),
    },
    index=days,
)
regions = pd.DataFrame(
    {"Region": ["North", "South", "East", "West"], "Revenue": [412, 388, 295, 351]}
)
orders = pd.DataFrame(
    {
        "Order": [f"SO-{n:04d}" for n in range(1, 41)],
        "Region": rng.choice(regions["Region"], 40),
        "Amount": rng.uniform(40, 900, 40).round(2),
        "Status": rng.choice(["Paid", "Shipped", "Late"], 40, p=[0.5, 0.4, 0.1]),
    }
)

arrange = bn.toggle("Rearrange", key="arrange")
ls = bn.ext.local_storage
saved = ls.get(STORED)
try:
    # A layout stored by an earlier version of the page may no longer fit.
    saved = bn.ext.grid_layout(saved, columns=12) if saved else None
except bn.errors.StreamlitAPIException:
    saved = None


def keep() -> None:
    # The layout the viewer just left, every tile included.
    ls[STORED] = bn.session_state["dashboard"]


grid = bn.ext.grid(
    columns=12,
    row_height=70,
    key="dashboard",
    draggable=arrange,
    resizable=arrange,
    layout=saved,
    on_change=keep,
)

with grid.item("headline", x=0, y=0, w=12, h=1, static=True):
    bn.markdown(
        "**Week 35** · revenue up 6 % on the week before, "
        "four late orders in the North."
    )
for n, (label, value, delta) in enumerate(
    [
        ("Revenue", "1,446 k€", "6 %"),
        ("Orders", "3,904", "2 %"),
        ("Basket", "370 €", "4 %"),
        ("Late", "4", "-3"),
    ]
):
    with grid.item(f"kpi-{label.lower()}", x=3 * n, y=1, w=3, h=2, border=True):
        bn.metric(
            label, value, delta, delta_color="inverse" if label == "Late" else "normal"
        )
with grid.item("trend", x=0, y=3, w=8, h=5, border=True):
    bn.subheader("Daily revenue")
    bn.line_chart(sales, height=250)
with grid.item("regions", x=8, y=3, w=4, h=5, border=True):
    bn.subheader("By region")
    bn.bar_chart(regions, x="Region", y="Revenue", height=250, horizontal=True)
with grid.item("orders", x=0, y=8, w=8, h=5, border=True):
    bn.subheader("Latest orders")
    bn.dataframe(orders, hide_index=True, height=270)
with grid.item("notes", x=8, y=8, w=4, h=5, border=True):
    bn.subheader("Notes")
    bn.text_area("For the team", key="note", height=180)

if bn.button("Reset layout", icon=":material/restart_alt:", disabled=saved is None):
    grid.reset()
    del ls[STORED]
with bn.expander("The layout, as `grid.layout` gives it"):
    bn.json(grid.layout, expanded=False)
