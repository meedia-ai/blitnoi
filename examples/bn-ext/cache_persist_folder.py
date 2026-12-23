# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A persistent cache kept in a folder of the app's choosing, and what is in
it (Blitnoï extension, docs/specs/speci_issue_3018.md).

    uv run blitnoi run examples/bn-ext/cache_persist_folder.py \\
        --blitnoi.cache.persistDir /tmp/blitnoi-cache-demo

The first run computes for two seconds and writes a .memo file in the
folder; the next runs, and the runs after a restart of the server, read it
back in a few milliseconds. Without the option, the file would be under
~/.streamlit/cache, with every other app's.
"""

import os
import time
from pathlib import Path

import numpy as np
import pandas as pd

import blitnoi as bn

REGIONS = ["North", "South", "East", "West"]


@bn.cache_data(persist="disk", show_spinner="Aggregating a year of orders…")
def yearly_totals(seed: int) -> pd.DataFrame:
    """A slow aggregation, simulated: two seconds, then a small frame."""
    time.sleep(2)
    rng = np.random.default_rng(seed)
    orders = pd.DataFrame(
        {
            "region": rng.choice(REGIONS, 5000),
            "month": rng.integers(1, 13, 5000),
            "amount": rng.gamma(2.0, 40.0, 5000).round(2),
        }
    )
    return orders.pivot_table(
        index="month", columns="region", values="amount", aggfunc="sum"
    ).round(0)


def cache_folder() -> Path:
    """The folder the option names, resolved as the server resolves it."""
    configured = bn.get_option("blitnoi.cache.persistDir")
    if not configured:
        return Path.home() / ".streamlit" / "cache"
    return Path(os.path.expanduser(configured)).resolve()


bn.title("A cache that survives restarts")
option = bn.get_option("blitnoi.cache.persistDir") or '"" (~/.streamlit/cache)'
bn.write(f"`blitnoi.cache.persistDir` = `{option}`, resolved to `{cache_folder()}`")

seed = bn.slider("Seed", 1, 5, 1)
started = time.perf_counter()
totals = yearly_totals(seed)
elapsed = time.perf_counter() - started
bn.metric(
    "This call took",
    f"{elapsed * 1000:,.0f} ms",
    "computed" if elapsed > 1 else "read from disk",
    delta_color="off",
)
bn.dataframe(totals, alt="Yearly totals by month and region")

bn.subheader("In the folder")
folder = cache_folder()
entries = sorted(folder.glob("*.memo")) if folder.is_dir() else []
if entries:
    bn.table(
        {
            "File": [entry.name for entry in entries],
            "Size": [f"{entry.stat().st_size:,} bytes" for entry in entries],
        }
    )
else:
    bn.info("No entry yet: the first computation writes one.")

if bn.button("Clear the persistent cache"):
    bn.cache_data.clear()
    bn.rerun()

if hasattr(bn, "ext"):
    bn.caption(
        "Move the slider: each seed is one file. Stop the server, start it "
        "again: the files are still there and the calls stay fast. From the "
        "shell, `blitnoi cache clear examples/bn-ext/cache_persist_folder.py "
        "--blitnoi.cache.persistDir /tmp/blitnoi-cache-demo` clears the same "
        "folder and says so."
    )
