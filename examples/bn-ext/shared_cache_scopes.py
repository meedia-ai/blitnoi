# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""What a shared cache shares, and what stays in each replica or session
(Blitnoï extension, docs/specs/speci_issue_5849.md).

Two replicas sharing a folder as their store, one function excluded:

    export STREAMLIT_BLITNOI_CACHE_SIGNING_KEY=$(python -c \\
        "import secrets; print(secrets.token_urlsafe(48))")
    uv run blitnoi run examples/bn-ext/shared_cache_scopes.py \\
        --server.port 8501 --blitnoi.cache.backend custom \\
        --blitnoi.cache.storageManager cache_backends.folder:factory \\
        --blitnoi.cache.namespace scopes-demo \\
        --blitnoi.cache.exclude '*.draft_summary'
    # the same, with --server.port 8502, and the same signing key

Each of the four functions below records the process that computed it. On
the second replica, only the exchange rates name the first one: the model,
a live object, is loaded by each process, the basket belongs to the
session, and the excluded summary is computed by each replica.
"""

import fnmatch
import os
import time
from datetime import datetime

import pandas as pd

import blitnoi as bn


def stamp() -> dict:
    return {"process": os.getpid(), "at": datetime.now().strftime("%H:%M:%S")}


@bn.cache_data(ttl=60)
def rates() -> dict:
    """Shared: every replica reads it, until 60 s after it was written."""
    time.sleep(1)
    return {**stamp(), "EUR": 1.0, "USD": 1.08, "GBP": 0.84}


@bn.cache_resource
def model() -> dict:
    """In each process: a live object is handed as is, never pickled."""
    time.sleep(0.5)
    return {**stamp(), "weights": [0.2, 0.5, 0.3]}


@bn.cache_data(scope="session")
def basket() -> dict:
    """In each session: gone when the session ends."""
    return {**stamp(), "items": ["paper", "toner"]}


@bn.cache_data
def draft_summary() -> dict:
    """Shared, unless blitnoi.cache.exclude names it: '*.draft_summary'."""
    time.sleep(0.5)
    return {**stamp(), "words": 240}


backend = bn.get_option("blitnoi.cache.backend")
shared = backend != "memory"
excluded = any(
    fnmatch.fnmatchcase(f"{__name__}.draft_summary", pattern)
    for pattern in bn.get_option("blitnoi.cache.exclude") or []
)

bn.title("What the shared cache shares")
bn.write(
    f"This replica: process `{os.getpid()}`, port `{bn.get_option('server.port')}`. "
    f"`blitnoi.cache.backend` = `{backend}`."
)
if not shared:
    bn.info(
        "The local cache: nothing is shared. Run two replicas with the "
        "options in this script's docstring."
    )

rows = []
for name, decorator, function, where in (
    (
        "rates",
        "@st.cache_data(ttl=60)",
        rates,
        "the store" if shared else "this process",
    ),
    ("model", "@st.cache_resource", model, "this process"),
    ("basket", '@st.cache_data(scope="session")', basket, "this session"),
    (
        "draft_summary",
        "@st.cache_data",
        draft_summary,
        "the store" if shared and not excluded else "this process",
    ),
):
    value = function()
    by = "this replica" if value["process"] == os.getpid() else "another replica"
    rows.append(
        {
            "Function": name,
            "Decorator": decorator,
            "Kept in": where,
            "Computed by": f"{by} ({value['process']})",
            "At": value["at"],
        }
    )
bn.table(pd.DataFrame(rows))

if bn.button("Clear the rates on every replica"):
    rates.clear()
    bn.rerun()

bn.markdown(
    """
- **The store** keeps the global `st.cache_data` caches: a value computed
  on one replica is read by the others, and a clear reaches them all.
- **`st.cache_resource`** stays in each process: its contract is to hand
  every caller the same live object, a connection, a model or a lock.
- **`scope="session"`** caches die with their session.
- **`blitnoi.cache.exclude`** keeps the functions it names in each replica,
  by `module.qualname`, with `*` for any characters.
- **Changing a cached function's source** changes its key: the new code
  never reads the old code's entries. A change elsewhere, in a helper or a
  data file, does not: put a version in the namespace, or run
  `blitnoi cache clear`.
"""
)
