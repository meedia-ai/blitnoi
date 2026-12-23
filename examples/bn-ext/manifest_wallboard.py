# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A wallboard for the warehouse's screen, installed as an app that opens
full screen on a dark splash, with a vector icon, and refreshes itself every
ten seconds (Blitnoï extension, docs/specs/speci_issue_16157.md).

    uv run blitnoi run examples/bn-ext/manifest_wallboard.py \\
        --blitnoi.manifest.name "Warehouse wallboard" \\
        --blitnoi.manifest.shortName "Wallboard" \\
        --blitnoi.manifest.icon manifest_icon.svg \\
        --blitnoi.manifest.display fullscreen \\
        --blitnoi.manifest.backgroundColor "#0e1117" \\
        --blitnoi.manifest.themeColor "#0e1117" \\
        --theme.base dark

Install it from Chrome's menu on the screen's computer, then open it from the
desktop or the start menu: no address bar, no tabs. An SVG icon fits every
size; iOS, which wants a PNG, falls back to a screenshot.
"""

import numpy as np
import pandas as pd

import blitnoi as bn

bn.set_page_config(page_title="Wallboard", layout="wide")


@bn.fragment(run_every=10)
def board() -> None:
    rng = np.random.default_rng()
    shipped, waiting, late = (
        rng.integers(180, 240),
        rng.integers(20, 60),
        rng.integers(0, 8),
    )
    left, middle, right = bn.columns(3)
    left.metric("Shipped today", shipped)
    middle.metric("Waiting to ship", waiting)
    right.metric("Late", late, delta=int(late) - 3, delta_color="inverse")
    hours = pd.Index(range(6, 18), name="Hour")
    bn.bar_chart(
        pd.DataFrame({"Orders": rng.poisson(20, len(hours))}, index=hours),
        height=320,
    )


bn.title("Warehouse")
board()
bn.caption(
    f"Display: {bn.get_option('blitnoi.manifest.display')}. "
    "The board refreshes every ten seconds."
)
