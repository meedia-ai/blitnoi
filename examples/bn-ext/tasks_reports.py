# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Four reports built at once, each in its own fragment, each with its own
button (Blitnoï extension, docs/specs/speci_issue_6687.md).

    uv run blitnoi run examples/bn-ext/tasks_reports.py

What a page gains from tasks that outlive the run:

- four reports are built at the same time, and each panel fills in when its
  own is ready — a task started inside a fragment reruns that fragment
  alone, so the other three are left as they are;
- the decorator form, `@bn.ext.background_task()`, names its task by the
  call site, so a panel needs no key of its own;
- a report that raises leaves `task.failed` and its exception, rather than a
  thread that died in silence;
- `bn.ext.background_tasks()` reaches every task of the session, to call
  them all off at once;
- the caps refuse a fifth task rather than queueing it, so the app decides
  what to do about it.

Run it with `--blitnoi.tasks.maxPerSession 2` to see the refusal: the two
panels left over say what the server told them.
"""

import random
import time
from collections import Counter

import pandas as pd

import blitnoi as bn

REGIONS = ["North", "South", "East", "West"]
SECONDS = {"North": 1.2, "South": 2.0, "East": 0.8, "West": 3.0}
STEPS = 12


@bn.ext.background_task()
def build(region: str) -> pd.DataFrame:
    """A report that takes its time, reports where it is, and stops when it
    is asked to. `West` fails on purpose, to show what the page does then."""
    seconds = SECONDS[region]
    for step in range(STEPS):
        if bn.ext.task_cancelled():
            return pd.DataFrame()
        bn.ext.task_progress((step + 1) / STEPS, f"{region}: {step + 1} of {STEPS}")
        time.sleep(seconds / STEPS)
    if region == "West":
        raise RuntimeError("the West warehouse did not answer")
    numbers = random.Random(region)
    return pd.DataFrame(
        {
            "Month": ["Jan", "Feb", "Mar", "Apr", "May", "Jun"],
            "Sales": [numbers.randrange(40, 100) for _ in range(6)],
        }
    ).set_index("Month")


@bn.fragment
def panel(region: str) -> None:
    """One report. The task is started here, so what it lands with reruns
    this fragment and nothing else."""
    bn.subheader(region)
    try:
        task = build(region)
    except bn.errors.StreamlitAPIException as refused:
        # Over blitnoi.tasks.maxPerSession or maxTotal: the app decides.
        bn.warning(str(refused), icon=":material/pending_actions:")
        return
    if task.running:
        bn.progress(task.progress or 0.0, text=task.progress_text or "Starting…")
        if bn.button("Stop", key=f"stop {region}", width="stretch"):
            task.cancel()
    elif task.failed:
        bn.error(str(task.exception), icon=":material/error:")
    elif task.cancelled:
        bn.info("Stopped.")
    else:
        bn.bar_chart(task.result, height=160, alt=f"Monthly sales of {region}")
        bn.caption(f"Built in {task.elapsed:.1f} s.")


bn.title("Regional reports")
bn.caption(
    "Four reports, four threads, one run: the page renders now and each "
    "panel fills in when its own report lands."
)

for column, region in zip(bn.columns(len(REGIONS)), REGIONS, strict=True):
    with column:
        panel(region)

tasks = bn.ext.background_tasks()
running = [task for task in tasks.values() if task.running]
if running and bn.button(f"Stop all {len(running)} of them"):
    for task in running:
        task.cancel()
    bn.rerun()

# The keys here are the call sites, since the decorated function is called
# without one: a panel needs no name of its own.
held = Counter(task.status for task in tasks.values())
bn.caption(
    "Tasks this session holds: "
    + (
        ", ".join(f"{count} {status}" for status, count in sorted(held.items()))
        or "none"
    )
)
