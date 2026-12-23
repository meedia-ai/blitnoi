# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A dashboard whose panels load at the same time, on the loop the session keeps
(Blitnoï extension, docs/specs/speci_issue_8488.md).

    uv run blitnoi run examples/bn-ext/async_dashboard.py

The script awaits at top level: no `asyncio.run()`, no worker thread, and one
event loop that survives the reruns, so the client held by
`bn.cache_resource(scope="session")` is still usable at the next run.

One run does all of this at once:

- three services, each an async fragment, which reserves its column when it is
  called and fills it when its own answer arrives, so the slowest service sets
  the wait rather than the sum of the three;
- four metrics whose places are reserved up front and filled as the values
  come back, in whatever order they come back;
- a blocking function moved off the loop with `asyncio.to_thread`, which
  nothing else waits for.

Each panel is a fragment, so its "Reload" button calls that one service again
and leaves the rest of the page as it is.
The sidebar button's callback is `async def`: it is awaited to completion
before the script body, in the usual callback order.

On Streamlit this file is a syntax error. The portable form puts the awaits
inside `async def main()` and calls `asyncio.run(main())`, which builds a loop
per run and cannot keep a client across reruns (docs/async-apps.md).
"""

import asyncio
import random
import time

import pandas as pd

import blitnoi as bn

SERVICES = {"Sales": 0.9, "Stock": 0.6, "Returns": 1.2}  # seconds each waits
KPIS = {"Revenue": 0.4, "Orders": 0.8, "Refunds": 0.5, "Margin": 0.7}
AUDIT_SECONDS = 0.7
WEEKS = [f"W{week}" for week in range(1, 7)]


class Api:
    """Stands in for an async client: `httpx.AsyncClient`, a database driver,
    an LLM SDK. Such a client is bound to the loop it was built on, which is
    why it belongs to the session's cache and not to the global one."""

    def __init__(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.calls = 0

    async def series(self, name: str, seconds: float) -> pd.DataFrame:
        self.calls += 1
        await asyncio.sleep(seconds)  # the network, not the CPU
        rows = random.Random(name).sample(range(40, 100), len(WEEKS))
        return pd.DataFrame({name: rows}, index=WEEKS)

    async def value(self, name: str, seconds: float) -> tuple[int, int]:
        self.calls += 1
        await asyncio.sleep(seconds)
        numbers = random.Random(name)
        return numbers.randrange(100, 999), numbers.randrange(-9, 10)


@bn.cache_resource(scope="session")
def api() -> Api:
    """One client per session, built on the loop this session keeps."""
    return Api()


def audit(seconds: float) -> int:
    """Blocking on purpose: a parser, a report, a driver with no async API.
    Called directly it would stall every other task of this session."""
    time.sleep(seconds)
    return sum(number * number for number in range(200_000))


async def forget() -> None:
    """An async widget callback. It is awaited before the script body, so the
    page below is rendered with what it leaves behind."""
    await asyncio.sleep(0.2)  # e.g. await store.invalidate("dashboard")
    api().calls = 0


@bn.fragment
async def panel(name: str, seconds: float) -> float:
    """One service, in the column the call reserved. The button reruns this
    fragment alone: the two other services are not called again."""
    started = time.perf_counter()
    bn.subheader(name)
    slot = bn.empty()
    slot.markdown(":gray[Waiting for the service…]")
    bn.button("Reload", key=f"reload {name}", width="stretch")
    frame = await api().series(name, seconds)
    slot.bar_chart(frame, height=180)  # takes the placeholder's place
    return time.perf_counter() - started


async def fill(slot, name: str, seconds: float) -> None:
    """A plain task, writing where it was told to. Tasks keep their own
    container stack, so this metric lands in its slot whenever it arrives."""
    slot.markdown(f":gray[{name}…]")
    value, delta = await api().value(name, seconds)
    slot.metric(name, value, delta)


bn.title("Operations")
bn.session_state.runs = bn.session_state.get("runs", 0) + 1

with bn.sidebar:
    scale = bn.slider("Latency ×", 0.0, 2.0, 1.0, 0.25, key="scale")
    bn.button("Forget what was fetched", on_click=forget, width="stretch")
    bn.caption(
        "The callback is `async def`; the slider stretches the delays every "
        "service waits."
    )

started = time.perf_counter()

# A fragment call returns a Task here, because the script itself is async.
# The column is taken now; the body fills it later.
panels = []
for column, (name, seconds) in zip(
    bn.columns(len(SERVICES)), SERVICES.items(), strict=True
):
    with column:
        panels.append(panel(name, seconds * scale))

slots = [column.empty() for column in bn.columns(len(KPIS))]
metrics = [
    fill(slot, name, seconds * scale)
    for slot, (name, seconds) in zip(slots, KPIS.items(), strict=True)
]

results = await asyncio.gather(
    asyncio.gather(*panels),  # what each panel waited for
    *metrics,
    asyncio.to_thread(audit, AUDIT_SECONDS),  # blocking, on a worker thread
)

elapsed = time.perf_counter() - started
sequential = (sum(SERVICES.values()) + sum(KPIS.values())) * scale + AUDIT_SECONDS
bn.caption(
    f"{api().calls} calls and one blocking audit: {sequential:.1f} s of "
    f"waiting, {elapsed:.1f} s in the page, the slowest panel "
    f"{max(results[0]):.1f} s."
)
kept = api().loop is asyncio.get_running_loop()
bn.caption(
    f"Run {bn.session_state.runs}. The client was built "
    f"{'on this very loop' if kept else 'elsewhere'}: one loop per session, "
    "kept across the reruns."
)
