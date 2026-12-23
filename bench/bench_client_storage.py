# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Measure local-storage writes with a fixed session and an initial snapshot.

Includes encoding, quota accounting and queueing; excludes session lookup,
network and browser work. --baseline loads the module from a Git revision
to compare it with this checkout using the same Python and native extension.
"""

import argparse
import json
import statistics
import subprocess
import time
import types
from pathlib import Path
from unittest.mock import patch

from blitnoi import _client_storage


def measure(module, count, samples):
    durations = []
    for _ in range(samples):
        stores = module._Stores()
        stores.receive({"seq": 0, "local": {}})
        # The patch, and its function, end within the iteration.
        # pylint: disable-next=cell-var-from-loop
        with patch.object(module, "_session", lambda _: (None, stores)):  # noqa: B023
            start = time.perf_counter()
            for i in range(count):
                module.local_storage[str(i)] = i
            durations.append(time.perf_counter() - start)
        assert len(stores.local_items()) == count
    return statistics.median(durations) * 1000


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--keys", type=int, nargs="+", default=[1000, 5000])
    parser.add_argument(
        "--baseline", help="Git revision to compare (executes its module)"
    )
    args = parser.parse_args()
    if args.samples < 1 or any(count < 1 for count in args.keys):
        parser.error("samples and keys must be positive")
    modules = {"current": _client_storage}
    if args.baseline:
        module = types.ModuleType("baseline_client_storage")
        source = subprocess.check_output(
            ["git", "show", f"{args.baseline}:python/blitnoi/_client_storage.py"],
            cwd=Path(__file__).resolve().parents[1],
            text=True,
        )
        exec(compile(source, "<baseline_client_storage>", "exec"), module.__dict__)
        modules["baseline"] = module
    results = {}
    for count in args.keys:
        result = {
            name: measure(module, count, args.samples)
            for name, module in modules.items()
        }
        if "baseline" in result:
            result["speedup"] = result["baseline"] / result["current"]
        results[count] = result
    print(json.dumps({"samples": args.samples, "median_ms": results}, indent=2))


if __name__ == "__main__":
    main()
