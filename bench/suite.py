# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The real apps' benchmark, User experience and Scalability, in some 70 minutes.

    python bench/suite.py
    python bench/suite.py --server-cpus 16,17 --cpu-mhz 2000
    python bench/suite.py --minutes 60

Six parts, one after the other, each a benchmark of its own run as a
process, against Streamlit as it ships, Streamlit with TCP_NODELAY on (the
control) and Blitnoï:

User experience
  near       the apps of bench/corpus.toml, a user at a person's pace on the
             server's machine: time, server CPU and bytes per interaction
             (bench_apps.py)
  network    the same through a network of 50 ms, 20/5 Mbit/s, each server
             serving as for a browser on another machine
  data       support-tickets-template grown to 10,000 and 100,000 rows, near
             and through that network
Scalability
  memory     what an open session costs, from a crowd of 83 to 323 sessions,
             on two apps; it runs inside the near part, after each of them
  capacity   how many users each server holds on gdp-dashboard-template
             before they wait (bench_capacity.py)
  ramp       300 users arriving on that app, ten a second, then leaving at
             that pace: the time to connect and the server's memory against
             the users there, up and down, with Blitnoï also on free-threaded
             Python 3.15t (bench_ramp.py)

The parts are sized so that the whole takes some 68 minutes on two cores
at 2 GHz, and the run stops at --minutes, an hour and a half. Each part
gets a budget: its share of that time, plus what the parts before it left over,
less the shares of the parts after it. Past its budget a part starts no
new app, crowd or climb, says what it left out, and saves what it
measured; one that does not stop within GRACE_MINUTES more is killed, and
its results are lost. How long each part, app, round, crowd and climb
took is in the results, to size them again.

What the parts leave out against a full campaign: rounds, two per app
against three, the control where it changes nothing (large data, memory,
capacity), the memory of the other apps, at some one to five minutes per
app and server, and their capacity, at three to seven.

The run gets a directory of bench/results/, which git ignores, with each
part's log, its JSON results, a one-page brief of each bench_apps.py run
(brief.py), suite.json, and the report in two benchmarks,
user-experience.html and scalability.html, and the two in one PDF,
benchmark.pdf (suite_report.py). A part that fails is reported, and the next
runs.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import common
import shaping

RESULTS_DIR = common.BENCH_DIR / "results"
NETWORK = "50:20:5"
# Two apps that differ in what makes a session: a light one-page
# dashboard, and an editable table with charts. A crowd on a heavier app,
# as demos/bi-dashboard, takes some five minutes per server.
MEMORY_APPS = ("gdp-dashboard-template", "support-tickets-template")
CAPACITY_APPS = ("gdp-dashboard-template",)
# Blitnoï on a free-threaded interpreter too, in the ramp, when there is one.
FREE_THREADED = common.BENCH_DIR.parent / ".venv315t" / "bin" / "python"
# And Streamlit on that interpreter, from an environment of its own.
STREAMLIT_FREE_THREADED = (
    common.BENCH_DIR.parent / ".venv315t-streamlit" / "bin" / "python"
)
# Minutes a part may run past its budget, finishing what it started,
# before it is stopped; seconds it then has to stop its servers.
GRACE_MINUTES = 5
STOP_SECONDS = 60
SAVED = re.compile(r"Results saved to (\S+\.json)")


@dataclass(frozen=True)
class Part:
    name: str
    title: str
    script: str
    options: tuple[str, ...]
    # What it took on two cores at 2 GHz (suite-20261120T041252Z, where a
    # round of the eight apps took 10.5 minutes, and the crowds 5.4 and
    # 4.2 minutes on Streamlit, under one on Blitnoï; suite-20261120T081046Z,
    # where a ramp of 300 users up and down, 10 s at the bottom, took 1.4 to
    # 1.8 minutes per server), for the budgets.
    minutes: float
    brief: bool = True


def parts() -> list[Part]:
    data = (
        "--apps",
        "support-tickets-template",
        "--rows",
        "10000",
        "100000",
        "--no-control",
        "--rounds",
        "1",
        "--interactions",
        "10",
        "--warmup",
        "2",
        "--memory-sessions",
        "0",
    )
    return [
        Part(
            "near",
            "User experience near the server, and memory per session",
            "bench_apps.py",
            (
                "--rounds",
                "2",
                "--interactions",
                "20",
                "--memory-sessions",
                "80",
                "--memory-steps",
                "2",
                "--memory-apps",
                *MEMORY_APPS,
            ),
            31,
        ),
        Part(
            "network",
            "User experience through a network",
            "bench_apps.py",
            (
                "--rounds",
                "1",
                "--interactions",
                "20",
                "--memory-sessions",
                "0",
                "--network",
                NETWORK,
            ),
            10.5,
        ),
        Part("data", "Large data near the server", "bench_apps.py", data, 1.5),
        Part(
            "data-network",
            "Large data through a network",
            "bench_apps.py",
            (*data, "--network", NETWORK),
            5.5,
        ),
        Part(
            "capacity",
            "Capacity",
            "bench_capacity.py",
            (
                "--apps",
                *CAPACITY_APPS,
                "--runs",
                "1",
                "--hold",
                "8",
                "--settle",
                "10",
                "--no-control",
            ),
            9.5,
            brief=False,
        ),
        Part(
            "ramp",
            "Ramp-up and down",
            "bench_ramp.py",
            (
                "--app",
                *CAPACITY_APPS,
                "--users",
                "300",
                "--spawn-rate",
                "10",
                "--hold",
                "10",
                "--down",
                # A user's open or click fails after 30 s: by then, each
                # server has answered or given up on every user that left.
                "30",
                *(
                    ("--free-threaded", str(FREE_THREADED))
                    if FREE_THREADED.exists()
                    else ()
                ),
                *(
                    ("--streamlit-free-threaded", str(STREAMLIT_FREE_THREADED))
                    if STREAMLIT_FREE_THREADED.exists()
                    else ()
                ),
            ),
            9.5,
            brief=False,
        ),
    ]


def commit() -> str:
    return subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        capture_output=True,
        text=True,
        cwd=common.BENCH_DIR,
        check=False,
    ).stdout.strip()


class Log:
    """What the suite prints, also kept in the run's suite.log."""

    def __init__(self, path: Path) -> None:
        self.sink = path.open("a", encoding="utf-8")

    def __call__(self, text: str = "") -> None:
        print(text, flush=True)
        self.sink.write(text + "\n")
        self.sink.flush()


def stop(process: subprocess.Popen) -> None:
    """Interrupts a part as Ctrl+C would, so that it stops its servers and
    undoes the shaping, then kills what is left of its process group."""
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGINT)
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(timeout=STOP_SECONDS)
    leftovers(process)


def leftovers(process: subprocess.Popen) -> None:
    """Kills what is left of a part's process group: servers it did not
    stop."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)


def unshape() -> None:
    """Gives the cores their frequency and the network its speed back,
    after a part that may not have."""
    try:
        shaping.undo()
    except (OSError, SystemExit) as error:
        print(f"could not undo the shaping: {error}", file=sys.stderr, flush=True)


def run(part: Part, shared: list[str], out: Path, budget: float, say: Log) -> dict:
    """Runs one part with `budget` minutes, and kills it GRACE_MINUTES
    after."""
    log = out / f"{part.name}.log"
    command = [sys.executable, str(common.BENCH_DIR / part.script), *shared]
    command += [*part.options, "--budget", f"{budget:.1f}"]
    start = time.monotonic()
    say(f"\n== {part.title} (about {part.minutes:g} min, at most {budget:.0f})")
    killed = threading.Event()
    with log.open("w") as sink:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            cwd=common.BENCH_DIR.parent,
            # Line by line: a part's progress is in its log as it goes.
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
            # A group of its own, with its servers, to stop them all.
            start_new_session=True,
        )

        def kill() -> None:
            killed.set()
            stop(process)

        watchdog = threading.Timer((budget + GRACE_MINUTES) * 60, kill)
        watchdog.daemon = True
        watchdog.start()
        assert process.stdout
        try:
            for line in process.stdout:
                sink.write(line)
                sink.flush()
                # Progress only; the tables are in the log and the brief.
                if not line.startswith(("|", "#")) and line.strip():
                    say(f"   {line.rstrip()}")
            code = process.wait()
        except KeyboardInterrupt:
            # Its own group does not get the terminal's Ctrl+C.
            watchdog.cancel()
            stop(process)
            unshape()
            raise
        watchdog.cancel()
        leftovers(process)
        if code:
            unshape()
    minutes = (time.monotonic() - start) / 60
    found = SAVED.findall(log.read_text(encoding="utf-8"))
    result = None
    skipped: list[str] = []
    if found:
        source = Path(found[-1])
        result = out / f"{part.name}.json"
        source.replace(result)
        saved = json.loads(result.read_text(encoding="utf-8"))
        skipped = (saved.get("skipped") or []) + [
            f"{name}, which failed" for name in saved.get("failed") or {}
        ]
    done = {
        "part": part.name,
        "title": part.title,
        "command": command,
        "exit": code,
        "killed": killed.is_set(),
        "minutes": round(minutes, 1),
        "estimate": part.minutes,
        "budget": round(budget, 1),
        "skipped": skipped,
        "results": result.name if result else None,
    }
    if result and part.brief:
        page = out / f"{part.name}.html"
        subprocess.run(
            [
                sys.executable,
                str(common.BENCH_DIR / "brief.py"),
                str(result),
                "--out",
                str(page),
            ],
            check=False,
        )
        done["brief"] = page.name if page.exists() else None
    if result and part.name == "ramp":
        # The ramp over time, one chart for a web page (ramp_chart.py).
        page = out / "ramp-chart.html"
        subprocess.run(
            [
                sys.executable,
                str(common.BENCH_DIR / "ramp_chart.py"),
                str(result),
                "-o",
                str(page),
            ],
            check=False,
        )
        done["chart"] = page.name if page.exists() else None
    state = "done" if code == 0 else f"FAILED ({code})"
    if killed.is_set():
        state = f"KILLED {GRACE_MINUTES} min past its budget"
    say(f"   {state} in {minutes:.1f} min")
    if skipped:
        say(f"   out of time, left out: {', '.join(skipped)}")
    return done


def missing_tools(chosen: list[Part]) -> list[str]:
    """The programs a part through the network needs and PATH lacks: found
    missing only once that part starts, they would leave it out."""
    if not any("--network" in part.options for part in chosen):
        return []
    return [tool for tool in ("tc",) if shutil.which(tool) is None]


def budgets(chosen: list[Part], minutes: float) -> list[float]:
    """Each part's share of `minutes`, in proportion to its estimate."""
    total = sum(p.minutes for p in chosen)
    return [p.minutes * minutes / total for p in chosen]


def interrupted(number: int, frame) -> None:
    raise KeyboardInterrupt


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--server-cpus",
        default="16,17",
        help="cores the servers run on; the clients get those that share no "
        "cache with them",
    )
    parser.add_argument(
        "--cpu-mhz",
        type=int,
        default=2000,
        help="frequency those cores are fixed at; 0 to leave it",
    )
    parser.add_argument(
        "--minutes",
        type=float,
        default=90,
        help="time the whole run may take; the parts share it",
    )
    parser.add_argument(
        "--only", nargs="+", choices=[p.name for p in parts()], help="these parts"
    )
    args = parser.parse_args()
    # Stopped as a service, the suite stops its part as for Ctrl+C.
    signal.signal(signal.SIGTERM, interrupted)

    chosen = [p for p in parts() if not args.only or p.name in args.only]
    missing = missing_tools(chosen)
    if missing:
        raise SystemExit(f"Not on PATH, for the network: {', '.join(missing)}")
    shared = ["--server-cpus", args.server_cpus]
    if args.cpu_mhz:
        shared += ["--cpu-mhz", str(args.cpu_mhz)]
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = RESULTS_DIR / f"suite-{stamp}"
    out.mkdir(parents=True)
    say = Log(out / "suite.log")
    estimate = sum(p.minutes for p in chosen)
    shares = budgets(chosen, args.minutes)
    say(
        f"{len(chosen)} parts, about {estimate:g} min, at most {args.minutes:g}, "
        f"into {out}"
    )
    suite = {
        "bench": "suite",
        "commit": commit(),
        "started": datetime.now(UTC).isoformat(timespec="seconds"),
        "server_cpus": args.server_cpus,
        "cpu_mhz": args.cpu_mhz,
        "budget_minutes": args.minutes,
        "parts": [],
    }
    start = time.monotonic()
    for index, part in enumerate(chosen):
        # What is left of the run, less what the parts after this one need.
        left = args.minutes - (time.monotonic() - start) / 60
        budget = max(1.0, left - sum(shares[index + 1 :]))
        suite["parts"].append(run(part, shared, out, budget, say))
        suite["minutes"] = round((time.monotonic() - start) / 60, 1)
        (out / "suite.json").write_text(
            json.dumps(suite, indent=2) + "\n", encoding="utf-8"
        )
    suite["ended"] = datetime.now(UTC).isoformat(timespec="seconds")
    (out / "suite.json").write_text(
        json.dumps(suite, indent=2) + "\n", encoding="utf-8"
    )
    say(f"\n{'Part':<14}{'minutes':>9}{'estimate':>10}{'budget':>8}  result")
    for done in suite["parts"]:
        state = done["results"] or f"failed ({done['exit']})"
        if done["skipped"]:
            state += f", {len(done['skipped'])} left out"
        say(
            f"{done['part']:<14}{done['minutes']:>9}{done['estimate']:>10}"
            f"{done['budget']:>8.0f}  {state}"
        )
    say(f"{'total':<14}{suite['minutes']:>9}{estimate:>10}{args.minutes:>8g}\n{out}")
    if any(done.get("results") for done in suite["parts"]):
        # The report, in two benchmarks; it reads what the parts saved.
        subprocess.run(
            [sys.executable, str(common.BENCH_DIR / "suite_report.py"), str(out)],
            check=False,
        )
    if any(done["exit"] or done["skipped"] for done in suite["parts"]):
        sys.exit(1)


if __name__ == "__main__":
    main()
