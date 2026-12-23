# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A public report that previews well: shared in a chat or on a social
network, its link shows the report's title, a description and a chart, and
search engines index it under its own name (Blitnoï extension,
docs/specs/speci_issue_7648.md).

    uv run blitnoi run examples/bn-ext/meta_report.py \\
        --blitnoi.meta.title "Electricity prices in Europe" \\
        --blitnoi.meta.description "Day-ahead prices by country, updated daily." \\
        --blitnoi.meta.url "https://reports.example.org/prices" \\
        --blitnoi.meta.image meta_preview.png \\
        --blitnoi.meta.siteName "Example Energy"

View the page's source: the title and the `og:` and `twitter:` elements are
in the HTML the server sends, which is what crawlers read; the image is
served at `/_blitnoi/preview.png`. Deployed at the address of `url`, a
link previewer such as opengraph.xyz draws the card.
"""

import numpy as np
import pandas as pd

import blitnoi as bn

bn.set_page_config(page_title="Electricity prices", layout="wide")

bn.title("Electricity prices in Europe")
bn.caption("Day-ahead prices, in €/MWh, for the last 30 days.")

rng = np.random.default_rng(7)
days = pd.date_range("2026-09-01", periods=30, freq="D")
prices = pd.DataFrame(
    {
        country: base + rng.normal(0, 12, len(days)).cumsum() / 4
        for country, base in (("France", 72), ("Germany", 95), ("Spain", 61))
    },
    index=days,
)
bn.line_chart(prices, y_label="€/MWh")
bn.dataframe(prices.describe().T.round(1))

meta = {
    name: bn.get_option(f"blitnoi.meta.{name}")
    for name in ("title", "description", "url", "image")
}
with bn.expander("What crawlers read"):
    if any(meta.values()):
        bn.json(meta)
    else:
        bn.info("Start the app with the flags at the top of this file.")
