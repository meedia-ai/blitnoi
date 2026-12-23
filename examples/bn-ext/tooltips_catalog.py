# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A product catalog whose short names show their full description on hover,
from a column the grid hides, and whose prices show where they come from
(Blitnoï extension, docs/specs/speci_issue_7564.md).

    uv run blitnoi run examples/bn-ext/tooltips_catalog.py

Rest the pointer on a product, then on a price: the tooltips are Markdown,
so the description's bold and the supplier's link render as such. Products
without a note show nothing.
"""

import pandas as pd

import blitnoi as bn

bn.title("Catalog")

catalog = pd.DataFrame(
    {
        "Product": ["Kettle K2", "Toaster T4", "Blender B9", "Grinder G1"],
        "Price": [39.0, 54.5, 89.0, 24.9],
        "Stock": [120, 8, 42, 0],
        "Description": [
            "**1.7 l** stainless steel kettle, keep-warm function.",
            "**4 slots**, six browning levels, defrost.",
            "**1200 W** blender, glass jar, three speeds.",
            "",
        ],
        "Source": [
            "Supplier list, [Acme](https://example.org/acme), 2026-09",
            "Supplier list, Acme, 2026-09",
            "Promotion until **2026-10-15**",
            "Clearance price",
        ],
    }
)

bn.dataframe(
    catalog,
    hide_index=True,
    column_order=["Product", "Price", "Stock"],
    column_config={
        "Product": bn.column_config.TextColumn(tooltip_field="Description"),
        "Price": bn.column_config.NumberColumn(format="%.2f €", tooltip_field="Source"),
        "Stock": bn.column_config.ProgressColumn(min_value=0, max_value=150),
    },
)
bn.caption(
    "The descriptions and the sources are columns of the data: "
    "`column_order` keeps them out of the grid, and the tooltips read them."
)
