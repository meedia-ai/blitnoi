# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A grouped dataframe whose row labels show once per group, in the order the
grid shows: sort by a column, and the groups follow (Blitnoï extension,
docs/specs/speci_issue_5370.md).

    uv run blitnoi run examples/bn-ext/sparsify_dataframe.py

Inside a group, the index column has no horizontal grid line either. Sort
by Revenue, search for a city, or select rows: a selected or matching cell
shows its label, and the selection gives the rows with every label.
"""

import numpy as np
import pandas as pd

import blitnoi as bn

CITIES = {"France": ["Lyon", "Paris"], "Italy": ["Milan", "Rome"], "Spain": ["Madrid"]}
PRODUCTS = ["Chairs", "Desks", "Lamps"]

rng = np.random.default_rng(11)
orders = pd.DataFrame(
    [
        (country, city, product, int(rng.integers(5, 60)), int(rng.integers(40, 400)))
        for country, cities in CITIES.items()
        for city in cities
        for product in PRODUCTS
        for _ in range(3)
    ],
    columns=["Country", "City", "Product", "Units", "Price"],
)
orders["Revenue"] = orders["Units"] * orders["Price"]
summary = orders.groupby(["Country", "City", "Product"]).agg(
    Orders=("Units", "size"), Units=("Units", "sum"), Revenue=("Revenue", "sum")
)

bn.title("Orders by place and product")
event = bn.dataframe(
    summary,
    sparsify="index",
    on_select="rerun",
    selection_mode="multi-row",
    column_config={"Revenue": bn.column_config.NumberColumn(format="%d €")},
    alt="Orders, units and revenue by country, city and product",
)

rows = event.selection.rows
if rows:
    bn.write("Selected, with their full labels:")
    bn.table(summary.iloc[rows], sparsify="index")
else:
    bn.caption("Select rows to see them here.")
