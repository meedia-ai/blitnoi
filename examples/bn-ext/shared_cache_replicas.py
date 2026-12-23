# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A forecast computed once for every replica of an app, through a shared
st.cache_data (Blitnoï extension, docs/specs/speci_issue_5849.md).

Two replicas, each in its own terminal, sharing a folder as their store:

    export STREAMLIT_BLITNOI_CACHE_SIGNING_KEY=$(python -c \\
        "import secrets; print(secrets.token_urlsafe(48))")
    uv run blitnoi run examples/bn-ext/shared_cache_replicas.py \\
        --server.port 8501 --blitnoi.cache.backend custom \\
        --blitnoi.cache.storageManager cache_backends.folder:factory \\
        --blitnoi.cache.namespace replicas-demo
    # the same, with --server.port 8502, and the same signing key

Open both. A region the first computed in three seconds is read by the
second in a few milliseconds, and the page names the process that computed
it. "Clear this region" on one replica makes the other compute it again.
The store is the folder of cache_backends/folder.py; a deployment names
Redis or a bucket instead (docs/shared-cache.md), and the script does not
change. Without the options, each replica keeps its own cache.
"""

import os
import time
from datetime import datetime

import numpy as np
import pandas as pd

import blitnoi as bn

REGIONS = ["North", "South", "East", "West"]


@bn.cache_data(show_spinner="Forecasting twelve months of orders…")
def forecast(region: str) -> dict:
    """A slow forecast, simulated: three seconds, then twelve months. The
    value carries who computed it, which every replica reads back."""
    time.sleep(3)
    rng = np.random.default_rng(REGIONS.index(region))
    months = pd.period_range("2027-01", periods=12, freq="M").astype(str)
    orders = (1_000 + rng.normal(0, 60, 12).cumsum()).round(0)
    return {
        "frame": pd.DataFrame({"month": months, "orders": orders}),
        "process": os.getpid(),
        "port": bn.get_option("server.port"),
        "at": datetime.now().strftime("%H:%M:%S"),
    }


backend = bn.get_option("blitnoi.cache.backend")
namespace = bn.get_option("blitnoi.cache.namespace")

bn.title("One forecast for every replica")
bn.write(
    f"This replica: process `{os.getpid()}`, port `{bn.get_option('server.port')}`. "
    f"`blitnoi.cache.backend` = `{backend}`"
    + (f", namespace `{namespace}`." if backend != "memory" else ".")
)
if backend == "memory":
    bn.info(
        "The local cache: each replica computes for itself. Run two replicas "
        "with the options in this script's docstring to share it."
    )

region = bn.radio("Region", REGIONS, horizontal=True, key="region")
started = time.perf_counter()
result = forecast(region)
elapsed = time.perf_counter() - started

if elapsed > 1:
    origin = "computed by this call"
elif result["process"] == os.getpid():
    origin = "computed earlier by this replica"
else:
    origin = f"computed by the replica on port {result['port']}"
left, right = bn.columns(2)
left.metric("This call took", f"{elapsed * 1000:,.0f} ms", origin, delta_color="off")
right.metric(
    "Computed at", result["at"], f"process {result['process']}", delta_color="off"
)
bn.line_chart(
    result["frame"],
    x="month",
    y="orders",
    alt=f"Forecast of monthly orders for the {region} region",
)

bn.subheader("In the store")
if backend == "custom" and bn.get_option("blitnoi.cache.storageManager").startswith(
    "cache_backends.folder"
):
    # The store's own module, importable from the script's folder as it runs.
    from cache_backends import folder  # pylint: disable=import-error

    rows = folder.entries(namespace)
    if rows:
        bn.table(pd.DataFrame(rows))
    else:
        bn.info("No entry yet: the first forecast writes one.")
    bn.caption(f"The entries are files under `{folder.root() / namespace}`.")
else:
    bn.caption("This store is not the examples' folder: its entries are not listed.")

clear_one, clear_all = bn.columns(2)
if clear_one.button("Clear this region", width="stretch"):
    forecast.clear(region)  # on every replica: none reads it after this
    bn.rerun()
if clear_all.button("Clear everything", width="stretch"):
    bn.cache_data.clear()
    bn.rerun()

bn.caption(
    "Pick a region here, then the same region on the other replica: it is "
    "read in milliseconds and names this process. The entries are signed "
    "with the signing key, so a replica with another key reads none of them "
    "and computes its own."
)
