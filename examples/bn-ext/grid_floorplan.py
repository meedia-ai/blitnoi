# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A warehouse floor plan: zones at given places, with the aisles between
them left empty, which the viewer can redraw (Blitnoï extension,
docs/specs/speci_issue_11101.md).

    uv run blitnoi run examples/bn-ext/grid_floorplan.py

Each zone sits at its column and row, as on the floor, not in reading
order: the aisles are cells no zone covers. `st.grid` places its cells one
after the other and has no coordinates, so a plan is `bn.ext.grid`'s. Turn
on "Redraw the plan" to move or resize a zone; two zones may not overlap,
and the plan the viewer leaves is in `grid.layout`, which the table below
shows. "Back to the plan" puts the zones where the script places them.
"""

import pandas as pd

import blitnoi as bn

bn.set_page_config(layout="wide")
bn.title("Warehouse floor")

# Name, column, row, width, height, fill rate.
ZONES = [
    ("Receiving", 0, 0, 3, 2, 0.62),
    ("Cold storage", 4, 0, 3, 3, 0.91),
    ("Bulk", 8, 0, 4, 4, 0.48),
    ("Picking", 0, 3, 3, 3, 0.77),
    ("Packing", 4, 4, 3, 2, 0.35),
    ("Shipping", 8, 5, 4, 1, 0.55),
]

redraw = bn.toggle("Redraw the plan", key="redraw")
plan = bn.ext.grid(
    columns=12,
    row_height=60,
    key="floor",
    draggable=redraw,
    resizable=redraw,
    border=True,
)
for name, x, y, w, h, fill in ZONES:
    with plan.item(name, x=x, y=y, w=w, h=h, border=True):
        bn.markdown(f"**{name}**")
        bn.progress(fill, text=f"{fill:.0%} full")

if bn.button("Back to the plan", icon=":material/restart_alt:"):
    plan.reset()
bn.dataframe(pd.DataFrame(plan.layout), hide_index=True)
