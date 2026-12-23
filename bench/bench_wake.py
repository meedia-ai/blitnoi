# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Time to wake an app: from `blitnoi run` to its first page in a browser.

The measurement that decides `blitnoi.server.preload`
(docs/specs/gateway_contract.md, §6 and D-2). A supervisor that puts idle
processes to sleep starts one again on the next request: the viewer waits
for Python, Blitnoï, the page and the first run's imports. Three variants of
one app that imports Altair, NumPy, pandas and Plotly (bench/apps/charts.py):

- `today`: `blitnoi run`, as it is;
- `before`: the libraries imported before the server listens, as a
  launcher that imports them first would;
- `overlap`: a thread that imports them while the server starts and the
  browser loads the page, as the `blitnoi.server.preload` the spec
  proposed would.

Each sample starts the server, waits for its health check as a gateway
would, then opens the page in headless Chrome: the wait is the time from
the launch to the app's last element. `cold` clears the browser's cache
first, as a first visit; `warm` keeps the frontend in it. The variants
alternate, on one port, so that the warm cache serves them all.

  .venv/bin/python bench/bench_wake.py --runs 9 --output bench/results/wake.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import common
from chrome import Chrome

LIBRARIES = ("altair", "numpy", "pandas", "plotly.express")
VARIANTS = ("today", "before", "overlap")
MODES = ("cold", "warm")


def command(variant: str, script: Path, port: int) -> list[str]:
    options = [
        "run", str(script),
        "--server.port", str(port),
        "--server.headless", "true",
        "--server.fileWatcherType", "none",
    ]  # fmt: skip
    imports = f"import {', '.join(LIBRARIES)}\n"
    run = (
        "import runpy, sys\n"
        f"sys.argv = ['blitnoi', *{options!r}]\n"
        "runpy.run_module('blitnoi', run_name='__main__')\n"
    )
    if variant == "before":
        return [sys.executable, "-c", imports + run]
    if variant == "overlap":
        thread = (
            "import threading\n"
            "def preload():\n"
            + "".join(f"    import {library}\n" for library in LIBRARIES)
            + "threading.Thread(target=preload, daemon=True).start()\n"
        )
        return [sys.executable, "-c", thread + run]
    return [sys.executable, "-m", "blitnoi", *options]


def write_variant(directory: Path, variant: str) -> Path:
    """The app, in a folder of its own."""
    framework = next(f for f in common.FRAMEWORKS if f.name == "blitnoi")
    return common.write_app("charts", framework, directory / variant)


def healthy(port: int) -> bool:
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/_stcore/health", timeout=0.5
        ):
            return True
    except OSError:
        return False


async def sample(
    chrome: Chrome, variant: str, script: Path, port: int, cold: bool
) -> dict:
    started = time.perf_counter()
    process = subprocess.Popen(  # noqa: ASYNC220 (the launch is what is timed)
        command(variant, script, port),
        cwd=script.parent,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "0"},
    )
    try:
        while not healthy(port):
            if process.poll() is not None:
                raise SystemExit(f"{variant} did not start")
            await asyncio.sleep(0.005)
        listening = time.perf_counter() - started
        navigation = time.perf_counter() - started
        timings = await chrome.load(f"http://127.0.0.1:{port}/", clear_cache=cold)
        return {
            "health_s": listening,
            "displayed_s": navigation + timings["app_displayed"] / 1000,
        }
    finally:
        process.terminate()
        process.wait(timeout=30)


async def measure(scripts: dict[str, Path], args: argparse.Namespace) -> dict:
    port = common.free_port()
    samples: dict = {mode: {variant: [] for variant in scripts} for mode in args.modes}
    async with Chrome(args.chrome) as chrome:
        # Each variant once, unmeasured: the libraries' files in the page
        # cache, and the frontend in the browser's.
        for variant, script in scripts.items():
            await sample(chrome, variant, script, port, cold=False)
        for mode in args.modes:
            for run in range(args.runs):
                for variant in common.alternate(list(scripts), run):
                    result = await sample(
                        chrome, variant, scripts[variant], port, cold=mode == "cold"
                    )
                    samples[mode][variant].append(result)
                    print(mode, variant, run, json.dumps(result), flush=True)
    return samples


def summary(samples: dict) -> dict:
    table: dict = {}
    for mode, variants in samples.items():
        table[mode] = {}
        for variant, results in variants.items():
            displayed = [r["displayed_s"] for r in results]
            health = [r["health_s"] for r in results]
            table[mode][variant] = {
                "displayed_median_s": round(statistics.median(displayed), 3),
                "displayed_min_s": round(min(displayed), 3),
                "health_median_s": round(statistics.median(health), 3),
            }
    return table


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--runs", type=int, default=9, help="samples per variant and mode"
    )
    parser.add_argument(
        "--modes", type=lambda s: s.split(","), default=list(MODES), help="cold,warm"
    )
    parser.add_argument("--chrome", help="path to Chrome or Chromium")
    parser.add_argument(
        "--output", type=Path, help="where to write the samples as JSON"
    )
    args = parser.parse_args()
    common.require_release_build()
    with tempfile.TemporaryDirectory() as directory:
        scripts = {
            variant: write_variant(Path(directory), variant) for variant in VARIANTS
        }
        samples = asyncio.run(measure(scripts, args))
    table = summary(samples)
    print(json.dumps(table, indent=2))
    if args.output:
        args.output.write_text(
            json.dumps({"summary": table, "samples": samples}, indent=2),
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
