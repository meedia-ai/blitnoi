# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A search that keeps working while you type, and gives up on what you no
longer want (Blitnoï extension, docs/specs/speci_issue_6687.md).

    uv run blitnoi run examples/bn-ext/tasks_search.py

The work outlives the run that started it. The page renders at once, the
session reruns by itself when the answer lands, and nothing polls:

- `supersede=True` makes a new query cancel the one running for the old
  words, so a slow search does not pile up behind every keystroke;
- `task.latest` keeps the last rows on the page while the next ones are
  found, rather than blanking it at each change;
- `bn.ext.task_progress` moves the bar, and `bn.ext.task_cancelled` is what
  the function asks to stop — Python cannot interrupt a thread, so a
  function that never asks cannot be stopped;
- `timeout` bounds a search that would never end, and `task.timed_out` says
  that is what happened.

A task returns data. It draws nothing: `bn.write` and `st.session_state`
raise inside it, and the script renders what comes back.
"""

import random
import time

import pandas as pd

import blitnoi as bn

CATALOG = pd.DataFrame(
    {
        "Part": [f"P-{number:04d}" for number in range(400)],
        "Store": [
            ("North", "South", "East", "West")[number % 4] for number in range(400)
        ],
        "Stock": [random.Random(number).randrange(0, 90) for number in range(400)],
    }
)
STEPS = 20


def search(words: str, store: str) -> pd.DataFrame:
    """Stands in for a slow query: a database, a search API, a model.

    It reports where it is and asks whether it should stop, which is the
    whole of what a background task owes the page.
    """
    found = CATALOG[CATALOG["Store"] == store]
    if words:
        found = found[found["Part"].str.contains(words.upper(), regex=False)]
    for step in range(STEPS):
        if bn.ext.task_cancelled():  # the only way to stop a thread
            return found.head(0)
        bn.ext.task_progress((step + 1) / STEPS, f"Looking in {store}…")
        time.sleep(0.08)
    return found.head(20)


bn.title("Stock search")
bn.caption(
    "Type, and keep typing while it works: each change cancels the search "
    "running for what you typed before."
)

words = bn.text_input("Part number contains", key="words", placeholder="01")
store = bn.selectbox("Store", ["North", "South", "East", "West"], key="store")

# The same key across the reruns is the same task; different arguments
# supersede it.
task = bn.ext.background_task(
    search,
    args=(words, store),
    key="search",
    supersede=True,
    timeout=30,
)

if task.running:
    bn.progress(task.progress or 0.0, text=task.progress_text or "Starting…")
    if bn.button("Stop", type="primary"):
        task.cancel()
elif task.timed_out:
    bn.error("The search took too long and was stopped.", icon=":material/timer_off:")
elif task.cancelled:
    bn.warning("Stopped. Change what you look for to start another.")
elif task.failed:
    bn.error(str(task.exception))

# What is on the page while the next answer is computed: the last rows the
# search found, whatever it does now.
rows = task.result if task.done else task.latest
if rows is None:
    bn.info("The first search is running.")
else:
    bn.dataframe(
        rows,
        width="stretch",
        alt=f"{len(rows)} parts of the {store} store matching {words or 'anything'}",
    )
    bn.caption(f"{len(rows)} rows, found in {task.elapsed:.1f} s.")
