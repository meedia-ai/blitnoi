# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Time and peak Python allocations for complete keyed pills widget calls."""

import gc
import statistics
import time
import tracemalloc

import blitnoi as st
from blitnoi._state import RunContext, SessionState, set_current


def measure(options, selected):
    def run():
        set_current(RunContext(SessionState(), "bench"))
        try:
            assert (
                st.pills(
                    "Options",
                    options,
                    selection_mode="multi",
                    default=selected,
                    key="k",
                )
                == selected
            )
        finally:
            set_current(None)

    run()
    samples = []
    for _ in range(7):
        gc.collect()
        start = time.perf_counter()
        run()
        samples.append(time.perf_counter() - start)
    gc.collect()
    tracemalloc.start()
    run()
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    print(
        f"{len(options)} options, {len(selected)} selected: "
        f"{statistics.median(samples) * 1000:.2f} ms, {peak / 2**20:.2f} MiB"
    )


if __name__ == "__main__":
    for count, repeats, step in ((20, 1, 5), (8000, 1, 2), (8000, 20, 800)):
        labels = [f"{'Product description ' * repeats}{i}" for i in range(count)]
        measure(labels, labels[::step])
