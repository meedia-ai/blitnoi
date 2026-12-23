# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""An internal tool that search engines must not index, though its address
leaks, and whose link previews in the team's chat with its name and purpose
only (Blitnoï extension, docs/specs/speci_issue_7648.md).

    uv run blitnoi run examples/bn-ext/meta_internal.py \\
        --blitnoi.meta.title "Refund desk" \\
        --blitnoi.meta.description "Approve and track customer refunds." \\
        --blitnoi.meta.robots "noindex, nofollow"

No image and no address: the preview is a small card, and nothing points to
a canonical copy. `robots` asks crawlers to keep the page out of their index
and not to follow its links; it is a request, not a lock: put the tool behind
a sign-in for that (`blitnoi.auth.required`).
"""

import pandas as pd

import blitnoi as bn

bn.set_page_config(page_title="Refund desk")

bn.title("Refund desk")
requests = pd.DataFrame(
    {
        "Order": ["A-1042", "A-1043", "A-1047"],
        "Customer": ["Nadia B.", "Tom R.", "Ines K."],
        "Amount": [49.90, 129.00, 15.50],
        "Reason": ["Damaged", "Late delivery", "Wrong size"],
    }
)
chosen = bn.dataframe(
    requests,
    hide_index=True,
    on_select="rerun",
    selection_mode="single-row",
    column_config={"Amount": bn.column_config.NumberColumn(format="%.2f €")},
)
rows = chosen.selection.rows
if rows:
    order = requests.iloc[rows[0]]
    if bn.button(f"Approve the refund of {order['Order']}", type="primary"):
        bn.success(f"Refund of {order['Amount']:.2f} € approved.")

robots = bn.get_option("blitnoi.meta.robots")
bn.caption(
    f"Robots: {robots}."
    if robots
    else "Robots: no instruction; this page may be indexed."
)
