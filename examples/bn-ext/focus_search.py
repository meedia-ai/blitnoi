# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A search page whose box has the cursor as the page opens (Blitnoï
extension, docs/specs/speci_issue_3899.md): `focus=True` on the search
field, taken once, when the widget appears.

    uv run blitnoi run examples/bn-ext/focus_search.py

Type at once: the table narrows as you go. Then change the category in the
selectbox, which reruns the script: the cursor stays in the selectbox,
since a rerun that keeps the search field does not move the focus back to
it. "Clear" empties the query and gives the box a new key, so it appears
again and takes the cursor again.
"""

import numpy as np
import pandas as pd

import blitnoi as bn

CATEGORIES = ["Audio", "Cables", "Displays", "Keyboards", "Storage"]
ADJECTIVES = ["Compact", "Pro", "Silent", "Wireless", "Rugged", "Studio"]
NOUNS = {
    "Audio": ["headset", "speaker", "microphone"],
    "Cables": ["USB-C cable", "HDMI cable", "adapter"],
    "Displays": ["monitor", "projector", "tablet"],
    "Keyboards": ["keyboard", "keypad", "trackpad"],
    "Storage": ["SSD", "drive", "card"],
}

rng = np.random.default_rng(3)
rows = [
    {
        "Product": f"{adjective} {noun}",
        "Category": category,
        "Price": float(rng.integers(9, 400)),
        "Stock": int(rng.integers(0, 120)),
    }
    for category in CATEGORIES
    for noun in NOUNS[category]
    for adjective in rng.choice(ADJECTIVES, 3, replace=False)
]
PRODUCTS = pd.DataFrame(rows).sort_values("Product", ignore_index=True)

bn.session_state.setdefault("box", 0)


def clear() -> None:
    """A new key: the box appears again, empty, and takes the cursor again."""
    bn.session_state.box += 1


bn.title("Products")
query = bn.text_input(
    "Search",
    key=f"query-{bn.session_state.box}",
    placeholder="Start typing…",
    focus=True,
)
left, right = bn.columns([3, 1])
category = left.selectbox("Category", ["All", *CATEGORIES])
right.button("Clear", on_click=clear, width="stretch")

shown = PRODUCTS
if query:
    shown = shown[shown["Product"].str.contains(query, case=False, regex=False)]
if category != "All":
    shown = shown[shown["Category"] == category]

bn.dataframe(
    shown,
    hide_index=True,
    width="stretch",
    column_config={"Price": bn.column_config.NumberColumn(format="€%.0f")},
)
bn.caption(
    f"{len(shown)} of {len(PRODUCTS)} products. The cursor was in the search "
    "box when the page opened; changing the category reruns the script and "
    "leaves it where you put it."
)
