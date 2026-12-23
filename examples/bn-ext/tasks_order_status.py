# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Following an order's status three ways, and what each costs: a fragment
that polls every second, a background task that waits for a change with a
growing delay, and one poller shared by every viewer (Blitnoï extensions,
docs/specs/speci_issue_6687.md and docs/specs/speci_issue_10067.md; guide:
docs/polling.md).

    uv run blitnoi run examples/bn-ext/tasks_order_status.py

Open it in two or three tabs, each on a method, and press "Advance the
order" in any of them: every tab follows, and the counters say how many
calls each method made to the service and how many runs it cost.
"""

import logging
import threading
import time

import blitnoi as bn

STAGES = ["Received", "Packed", "Shipped", "Out for delivery", "Delivered"]
POLL = "Polling every second (run_every)"
TASK = "A background task that waits for a change"
SHARED = "One poller for every viewer (server_state)"


class OrderService:
    """A stand-in for a slow remote API: each call is counted."""

    def __init__(self) -> None:
        self.stage = 0
        self.calls = dict.fromkeys((POLL, TASK, SHARED), 0)
        self.lock = threading.Lock()

    def status(self, caller: str) -> str:
        with self.lock:
            self.calls[caller] += 1
            return STAGES[self.stage]

    def advance(self) -> None:
        with self.lock:
            self.stage = (self.stage + 1) % len(STAGES)


@bn.cache_resource
def service() -> OrderService:
    return OrderService()


def backoff(first: float = 1.0, longest: float = 30.0):
    """1, 2, 4... seconds, up to `longest`: quick after a change, cheap when
    nothing moves."""
    delay = first
    while True:
        yield delay
        delay = min(delay * 2, longest)


def wait_for_change(known: str) -> str | None:
    """A background task: asks the service, less and less often, until the
    status is not `known` any more, and returns it. The session reruns when
    it does, and not before."""
    for delay in backoff():
        deadline = time.monotonic() + delay
        while time.monotonic() < deadline:
            if bn.ext.task_cancelled():
                return None
            time.sleep(0.1)
        status = service().status(TASK)
        if status != known:
            return status
    return None


def stop_polling(poller: tuple[threading.Thread, threading.Event]) -> None:
    """What `bn.cache_resource.clear()` does to the poller it drops: tells
    it to stop, rather than leave it running beside the next one."""
    poller[1].set()


@bn.cache_resource(on_release=stop_polling)
def shared_poller() -> tuple[threading.Thread, threading.Event]:
    """One thread for the process, whatever the number of viewers: it asks
    the service with the same backoff, and writes the status to the shared
    state, which reruns the sessions that show it, only when it changes."""
    stopped = threading.Event()

    def poll() -> None:
        state = bn.ext.server_state
        delays = backoff()
        delay = 0.0
        while not stopped.wait(delay):
            try:
                status = service().status(SHARED)
                if status != state.get("order_status"):
                    state["order_status"] = status
                    delays = backoff()  # quick again after a change
            except Exception:
                # A service or a shared store that fails now and then must
                # not end the thread: the pages would show the last status
                # for good. It tries again, after the next delay.
                logging.getLogger(__name__).warning(
                    "The order poller failed, and tries again.", exc_info=True
                )
            delay = next(delays)

    thread = threading.Thread(target=poll, name="order-poller", daemon=True)
    thread.start()
    return thread, stopped


bn.title("Order A-1042")
method = bn.radio("Follow it with", [POLL, TASK, SHARED], key="method")
bn.session_state.runs = bn.session_state.get("runs", 0) + 1

if method == POLL:

    @bn.fragment(run_every=1)
    def polled() -> None:
        bn.session_state.runs += 1
        bn.metric("Status", service().status(POLL))

    polled()
elif method == TASK:
    if "known" not in bn.session_state:
        bn.session_state.known = service().status(TASK)
        bn.session_state.changes = 0
    known, changes = bn.session_state.known, bn.session_state.changes
    task = bn.ext.background_task(
        wait_for_change, args=(known,), key=f"watch:{changes}"
    )
    if task.done and task.result is not None:
        # The change landed: show it, and wait for the next one.
        bn.session_state.known = known = task.result
        bn.session_state.changes = changes = changes + 1
        bn.ext.background_task(wait_for_change, args=(known,), key=f"watch:{changes}")
    bn.metric("Status", known)
else:
    shared_poller()
    bn.metric("Status", bn.ext.server_state.get("order_status", "…"))

left, right = bn.columns(2)
left.button("Advance the order", on_click=service().advance)
# The counters below are drawn by a full run, which polling's fragment runs
# are not: a click is one.
right.button("Refresh the counters")

calls = service().calls
left, right = bn.columns(2)
left.metric("Calls to the service, this method, all tabs", calls[method])
right.metric("Runs of this tab", bn.session_state.runs)
bn.caption(
    "Polling costs a run and a call per second and per tab, whether the "
    "status moves or not. The task costs calls only, fewer and fewer while "
    "nothing moves, and a run when the status changes. The shared poller "
    "costs the same calls once for every tab."
)
