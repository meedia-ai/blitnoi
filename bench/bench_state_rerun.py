# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Time and peak Python allocations for a rerun with retained session keys."""

import statistics
import time
import tracemalloc

from blitnoi._state import SessionState


def measure(count):
    state = SessionState()
    for i in range(count):
        state[str(i)] = i

    def rerun():
        state["changed"] = 1
        state.on_script_will_rerun(None)
        state.on_script_finished(set())

    rerun()
    samples = []
    for _ in range(11):
        start = time.perf_counter()
        rerun()
        samples.append(time.perf_counter() - start)
    tracemalloc.start()
    rerun()
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert state["changed"] == 1
    assert state[str(count - 1)] == count - 1
    print(
        f"{count} keys: {statistics.median(samples) * 1000:.3f} ms, "
        f"{peak / 1024:.2f} KiB"
    )


if __name__ == "__main__":
    for count in (10, 1000, 50000):
        measure(count)
