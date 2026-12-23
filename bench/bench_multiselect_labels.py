# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Multiselect label decoding with and without duplicate labels.

Run with .venv/bin/python bench/bench_multiselect_labels.py.
Uses the deserializer registered by a real widget; construction, protobuf
encoding and transport are outside the timed section.
"""

from __future__ import annotations

import statistics
import time

import blitnoi as st
from blitnoi._state import RunContext, SessionState, set_current


def main():
    for count in (100, 1000, 10_000):
        for duplicate in (False, True):
            options = [f"option-{i}" for i in range(count)]
            if duplicate:
                options.append(options[0])
            state = SessionState()
            set_current(RunContext(state, "bench"))
            try:
                st.multiselect("Choices", options, key="choices")
            finally:
                set_current(None)
            deserialize = next(iter(state._metadata.values())).deserializer
            selected = options[count // 2 : count]
            assert deserialize(selected) == selected
            samples = []
            for _ in range(7):
                started = time.perf_counter()
                result = deserialize(selected)
                samples.append(time.perf_counter() - started)
                assert result == selected
            print(
                f"{count} options, {len(selected)} selected, duplicate={duplicate}: {statistics.median(samples) * 1000:.3f} ms"
            )


if __name__ == "__main__":
    main()
