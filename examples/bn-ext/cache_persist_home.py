# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""An app installed where it cannot write, whose persistent cache goes to a
folder of the user's own, set by the environment (Blitnoï extension,
docs/specs/speci_issue_3018.md).

    STREAMLIT_BLITNOI_CACHE_PERSIST_DIR='~/.cache/blitnoi-demo' \\
        uv run blitnoi run examples/bn-ext/cache_persist_home.py

An app under /opt or Program Files, or a container whose home is read-only,
cannot rely on ~/.streamlit/cache. The environment variable names a folder
per user, `~` is expanded, and the folder is created on the first write.
"""

import os
import time
from pathlib import Path

import numpy as np
import pandas as pd

import blitnoi as bn

DATASETS = {
    "Orders": ("orders", 1_500),
    "Returns": ("returns", 400),
    "Stock": ("stock", 900),
}


@bn.cache_data(persist="disk")
def load(name: str, rows: int) -> pd.DataFrame:
    """One dataset, slow to build, kept on disk between runs and restarts."""
    time.sleep(0.7)
    rng = np.random.default_rng(len(name))
    return pd.DataFrame(
        {
            "sku": rng.integers(1000, 1100, rows),
            "quantity": rng.integers(1, 20, rows),
            "value": rng.gamma(2.0, 15.0, rows).round(2),
        }
    )


bn.title("Datasets cached in the user's folder")

configured = bn.get_option("blitnoi.cache.persistDir")
if configured:
    resolved = Path(os.path.expanduser(configured)).resolve()
    bn.success(f"`{configured}` resolves to `{resolved}`")
else:
    bn.warning(
        "`blitnoi.cache.persistDir` is not set: the entries go to "
        "`~/.streamlit/cache`. Start the app as its docstring shows."
    )

for tab, (title, (name, rows)) in zip(
    bn.tabs(list(DATASETS)), DATASETS.items(), strict=True
):
    with tab:
        started = time.perf_counter()
        data = load(name, rows)
        elapsed = time.perf_counter() - started
        bn.caption(f"{title}: {len(data):,} rows, in {elapsed * 1000:,.0f} ms")
        bn.dataframe(data.describe().round(1), alt=f"Summary of {title}")

if hasattr(bn, "ext"):
    bn.caption(
        "Open the three tabs, then restart the server: each dataset comes "
        "back from disk. The value is read once, when the server starts: a "
        "relative path such as `cache` is taken from the working directory "
        "at that moment, and `st.set_option` cannot change it."
    )
