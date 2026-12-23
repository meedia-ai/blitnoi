# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A pivot table whose repeated labels show once per group, as pandas prints
it (Blitnoï extension, docs/specs/speci_issue_5370.md).

    uv run blitnoi run examples/bn-ext/sparsify_pivot_table.py

Select the table and copy it: every label comes along, since they are only
hidden.
"""

import numpy as np
import pandas as pd

import blitnoi as bn

STORES = {"North": ["Lille", "Rouen"], "South": ["Marseille", "Nice", "Toulon"]}
QUARTERS = {"Q1": "H1", "Q2": "H1", "Q3": "H2", "Q4": "H2"}

rng = np.random.default_rng(3)
sales = pd.DataFrame(
    [
        (region, store, half, quarter, int(rng.integers(80, 160)))
        for region, stores in STORES.items()
        for store in stores
        for quarter, half in QUARTERS.items()
    ],
    columns=["Region", "Store", "Half", "Quarter", "Sales"],
)
pivot = pd.pivot_table(
    sales, values="Sales", index=["Region", "Store"], columns=["Half", "Quarter"]
)

bn.title("Sales by store and quarter")
mode = bn.radio(
    "sparsify",
    [True, "index", "columns", False],
    format_func=repr,
    horizontal=True,
    help='True: rows and headers. "index": rows. "columns": headers. False: Streamlit.',
)
bn.table(pivot.style.format("{:,.0f} k€"), sparsify=mode)
bn.code(f'st.table(pivot.style.format("{{:,.0f}} k€"), sparsify={mode!r})')
