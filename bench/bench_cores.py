# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The ramp-up of Blitnoï on free-threaded Python against the server's cores.

    python bench/bench_cores.py
    python bench/bench_cores.py --cores 2 4 8 --users 1000
    python bench/bench_cores.py --redo bench/results/cores-<stamp>

bench_ramp.py, once per number of cores, on gdp-dashboard-template: Blitnoï
on .venv315t, users arriving ten a second up to --users, then leaving at
that pace. The servers get the first E-cores of an i7-14700F, 16 onwards,
fixed at 2 GHz: twelve cores of one kind, so that the axis measures the
cores and nothing else; the clients get the P-cores, which share no cache
with them. Every point keeps the same users, so that a load reads the same
on every one of them.

Per number of cores, what the chart draws (cores_chart.py): the users
served before the p95 passes 1 s, the interactions a second the server
keeps up once saturated, the p95 at a fixed load on the way up, the
server's CPU at its plateau, and its memory at the peak. The run gets a
directory of bench/results/, cores-<stamp>/, with each ramp's JSON and log,
cores.json, and the chart, cores-chart.html; --redo computes cores.json and
the chart again from a run's ramps, without measuring.

The interactions a second are the median of the ten-second rates from the
second the server saturated to the top: what it sustains under a load it
cannot follow. The peak over ten seconds, in the table, also catches the
bursts of the way down: on three cores, 186 a second against 133 on the
way up.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import common

FREE_THREADED = common.BENCH_DIR.parent / ".venv315t" / "bin" / "python"
FRAMEWORK = "blitnoi-3.15t"
APP = "gdp-dashboard-template"
# The first E-core of an i7-14700F; the twelve run up to 27.
FIRST_CORE = 16
CORES = (2, 3, 4, 5, 6, 8, 10, 12)
# The loads at which the p95 is read, on the way up.
LOADS = (250, 500, 1000, 1500)
# Seconds over which the server's CPU is averaged for its plateau.
PLATEAU_SECONDS = 10


def cpus(count: int) -> str:
    return f"{FIRST_CORE}-{FIRST_CORE + count - 1}"


def p95_at(result: dict, users: int) -> float | None:
    """The interactions' p95 in the band of `users` on the way up."""
    for band in result["curve"]:
        if band["way"] == "up" and band["users"] == users:
            return band.get("interaction_p95_ms")
    return None


def saturated_rate(result: dict) -> float | None:
    """The median of the ten-second interaction rates on the way up, from the
    users served to the top: what the server sustains once saturated."""
    rows = result["every_10_seconds"]
    users = [row["users"] for row in rows]
    top = users.index(max(users))
    served = result["summary"]["users_served"]
    rates = sorted(
        row["interactions_per_second"]
        for row in rows[: top + 1]
        if row["users"] >= served
    )
    if not rates:
        return None
    middle = len(rates) // 2
    return rates[middle] if len(rates) % 2 else (rates[middle - 1] + rates[middle]) / 2


def plateau_cpu(result: dict) -> float:
    """The server's CPU, in % of a core, at its highest over PLATEAU_SECONDS."""
    cpu = [point.get("server_cpu_percent") or 0.0 for point in result["series"]]
    if len(cpu) < PLATEAU_SECONDS:
        return max(cpu, default=0.0)
    return max(
        sum(cpu[i : i + PLATEAU_SECONDS]) / PLATEAU_SECONDS
        for i in range(len(cpu) - PLATEAU_SECONDS + 1)
    )


def point(count: int, record: dict) -> dict:
    """What the chart draws for one number of cores."""
    result = record["frameworks"][FRAMEWORK]
    summary = result["summary"]
    return {
        "cores": count,
        "cpus": cpus(count),
        "users_served": summary["users_served"],
        "saturated_at_second": summary["saturated_at_second"],
        "saturated_interactions_per_second": saturated_rate(result),
        "peak_interactions_per_second": summary["peak_interactions_per_second"],
        "p95_ms": {str(users): p95_at(result, users) for users in LOADS},
        "top_p95_ms": summary["top_p95_ms"],
        "plateau_cpu_percent": round(plateau_cpu(result), 1),
        "peak_server_memory_bytes": summary["peak_server_memory_bytes"],
        "failures": summary["failures"],
        "peak_client_cpu_percent": summary["peak_client_cpu_percent"],
        "minutes": result["minutes"],
    }


def ramp(count: int, args: argparse.Namespace, out) -> dict | None:
    """Runs bench_ramp.py on `count` cores; its record, None if it failed."""
    before = set(out.glob("ramp-*.json"))
    command = [
        sys.executable,
        str(common.BENCH_DIR / "bench_ramp.py"),
        "--server-cpus", cpus(count),
        "--cpu-mhz", str(args.cpu_mhz),
        "--app", APP,
        "--users", str(args.users),
        "--spawn-rate", str(args.spawn_rate),
        "--hold", "10",
        "--down", "30",
        "--free-threaded", str(FREE_THREADED),
        "--only", FRAMEWORK,
    ]  # fmt: skip
    environ = dict(os.environ, **{common.RESULTS_DIR_VARIABLE: str(out)})
    with (out / f"ramp-{count}-cores.log").open("w") as log:
        done = subprocess.run(
            command, env=environ, stdout=log, stderr=subprocess.STDOUT, check=False
        )
    saved = sorted(set(out.glob("ramp-*.json")) - before)
    if done.returncode or not saved:
        return None
    path = saved[-1].rename(out / f"ramp-{count}-cores.json")
    return json.loads(path.read_text(encoding="utf-8"))


def draw(out: Path) -> None:
    """Writes the chart of a run's cores.json, next to it."""
    chart = common.BENCH_DIR / "cores_chart.py"
    if chart.exists():
        subprocess.run(
            [sys.executable, str(chart), str(out / "cores.json")], check=False
        )


def redo(out: Path) -> None:
    """Computes a run's points again from its ramps, and its chart."""
    record = json.loads((out / "cores.json").read_text(encoding="utf-8"))
    record["points"] = [
        point(
            done["cores"],
            json.loads(
                (out / f"ramp-{done['cores']}-cores.json").read_text(encoding="utf-8")
            ),
        )
        for done in record["points"]
    ]
    (out / "cores.json").write_text(
        json.dumps(record, indent=2) + "\n", encoding="utf-8"
    )
    draw(out)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cores", type=int, nargs="+", default=list(CORES))
    parser.add_argument("--users", type=int, default=2000, help="users at the top")
    parser.add_argument("--spawn-rate", type=int, default=10)
    parser.add_argument("--cpu-mhz", type=int, default=2000)
    parser.add_argument(
        "--redo", type=Path, metavar="DIR", help="a run's directory, computed again"
    )
    args = parser.parse_args()
    if args.redo:
        redo(args.redo)
        return
    if max(args.cores) > 12:
        raise SystemExit("Twelve E-cores at most: past them come the P-cores.")
    if not FREE_THREADED.exists():
        raise SystemExit(f"No free-threaded interpreter at {FREE_THREADED}")

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = common.RESULTS_DIR / f"cores-{stamp}"
    out.mkdir(parents=True)
    commit = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        capture_output=True,
        text=True,
        cwd=common.BENCH_DIR,
        check=False,
    ).stdout.strip()
    record = {
        "bench": "cores",
        "commit": commit,
        "started": datetime.now(UTC).isoformat(timespec="seconds"),
        "framework": FRAMEWORK,
        "app": APP,
        "users": args.users,
        "spawn_rate": args.spawn_rate,
        "cpu_mhz": args.cpu_mhz,
        "loads": list(LOADS),
        "points": [],
        "failed": [],
    }
    start = time.monotonic()
    for count in args.cores:
        print(f"== {count} cores ({cpus(count)})", flush=True)
        ramped = ramp(count, args, out)
        if ramped is None:
            print(f"   failed, see ramp-{count}-cores.log", flush=True)
            record["failed"].append(count)
        else:
            record.setdefault("environment", ramped["environment"])
            done = point(count, ramped)
            record["points"].append(done)
            print(
                f"   {done['users_served']} users served, "
                f"{done['peak_interactions_per_second']} interactions/s at peak, "
                f"CPU {done['plateau_cpu_percent']:.0f} %, "
                f"{done['minutes']} min",
                flush=True,
            )
        record["minutes"] = round((time.monotonic() - start) / 60, 1)
        (out / "cores.json").write_text(
            json.dumps(record, indent=2) + "\n", encoding="utf-8"
        )
    if record["points"]:
        draw(out)
    print(out)


if __name__ == "__main__":
    main()
