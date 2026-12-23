# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Measure warm AppTest runs: sync rendering and three native async fragments.

Run with the checkout's Python, or set PYTHONPATH to another checkout for a
before/after comparison. This measures the runner and AppTest, not browser or
network throughput. Use the same extension build profile for both checkouts.
"""

import argparse
import json
import statistics
import time

from blitnoi.testing.v1 import AppTest

SCRIPTS = {
    "sync_200_elements": """import blitnoi as bn
for i in range(200):
    bn.text(str(i))
""",
    "three_async_fragments_30ms": """import asyncio
import blitnoi as bn
@bn.fragment
async def panel(n):
    await asyncio.sleep(0.03)
    bn.text(str(n))
for n, col in enumerate(bn.columns(3)):
    with col:
        panel(n)
""",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=30)
    args = parser.parse_args()
    results = {}
    for name, script in SCRIPTS.items():
        app = AppTest.from_string(script)
        try:
            app.run()  # Imports and compilation are outside the measurement.
            samples = []
            cpu_samples = []
            for _ in range(args.samples):
                started = time.perf_counter()
                cpu_started = time.process_time()
                app.run()
                cpu_samples.append(1000 * (time.process_time() - cpu_started))
                samples.append(1000 * (time.perf_counter() - started))
                assert not app.exception
            results[name] = {
                "median_ms": statistics.median(samples),
                "median_cpu_ms": statistics.median(cpu_samples),
                "samples": len(samples),
            }
        finally:
            app._session.close()
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
