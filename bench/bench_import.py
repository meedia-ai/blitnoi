# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Library load time: importing the package, then starting an app server.

Every import is measured in a fresh interpreter, and every server is a new
process; the frameworks alternate from one measurement to the next.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

import common

# Runs in a fresh interpreter: prints the import time, then the peak memory.
# On Linux, the peak comes from /proc: `ru_maxrss` would count the memory of
# the parent process the interpreter was forked from.
PROBE = """\
import resource, sys, time
start = time.perf_counter()
{statement}
elapsed = time.perf_counter() - start
try:
    with open("/proc/self/status") as status:
        line = next(line for line in status if line.startswith("VmHWM:"))
    peak = int(line.split()[1]) * 1024
except OSError:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
print(elapsed, peak)
"""


def measure_import(statement: str) -> tuple[float, int]:
    output = subprocess.run(
        [sys.executable, "-c", PROBE.format(statement=statement)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    seconds, peak = output.split()
    return float(seconds), int(peak)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runs", type=int, default=20, help="imports per framework")
    parser.add_argument(
        "--server-runs", type=int, default=5, help="server starts per framework"
    )
    parser.add_argument("--app", default="hello", choices=common.app_names())
    args = parser.parse_args()
    common.require_release_build()

    names = [f.name for f in common.FRAMEWORKS]
    import_seconds: dict[str, list[float]] = {name: [] for name in names}
    import_memory: dict[str, list[int]] = {name: [] for name in names}
    interpreter_memory = []
    for run in range(args.runs):
        interpreter_memory.append(measure_import("pass")[1])
        for name in common.alternate(names, run):
            seconds, peak = measure_import(f"import {name}")
            import_seconds[name].append(seconds)
            import_memory[name].append(peak)

    startup_seconds: dict[str, list[float]] = {name: [] for name in names}
    server_memory: dict[str, list[int]] = {name: [] for name in names}
    with tempfile.TemporaryDirectory() as directory:
        scripts = {
            f.name: common.write_app(args.app, f, Path(directory))
            for f in common.FRAMEWORKS
        }
        for run in range(args.server_runs):
            for framework in common.alternate(common.FRAMEWORKS, run):
                with common.run_server(framework, scripts[framework.name]) as server:
                    startup_seconds[framework.name].append(server.startup_seconds)
                    monitor = common.ProcessMonitor(server.process.pid)
                    server_memory[framework.name].append(monitor.rss())

    results = {
        "app": args.app,
        "import_seconds": {n: common.summarize(v) for n, v in import_seconds.items()},
        "import_peak_bytes": {n: common.summarize(v) for n, v in import_memory.items()},
        "interpreter_peak_bytes": common.summarize(interpreter_memory),
        "server_startup_seconds": {
            n: common.summarize(v) for n, v in startup_seconds.items()
        },
        "server_rss_bytes": {n: common.summarize(v) for n, v in server_memory.items()},
    }

    def row(label, key, unit, better):
        streamlit, blitnoi = (results[key][n]["median"] for n in names)
        return [
            label,
            unit(streamlit),
            unit(blitnoi),
            common.times(streamlit, blitnoi, better),
        ]

    common.print_table(
        f"Load time (median of {args.runs} imports, {args.server_runs} server starts)",
        ["", "streamlit", "Blitnoï", "Blitnoï vs streamlit"],
        [
            row("Import time", "import_seconds", common.ms, "faster"),
            row(
                "Process memory after import", "import_peak_bytes", common.mb, "smaller"
            ),
            row(
                f"Server ready ({args.app} app)",
                "server_startup_seconds",
                common.ms,
                "faster",
            ),
            row("Server memory when ready", "server_rss_bytes", common.mb, "smaller"),
        ],
    )
    interpreter = common.mb(results["interpreter_peak_bytes"]["median"])
    print(f"\nThe Python interpreter alone uses {interpreter}.")
    print(f"Results saved to {common.save('import', results)}")


if __name__ == "__main__":
    main()
