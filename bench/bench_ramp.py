# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Ramp-up test: simulated users arrive at a steady pace, up to 1,000,
while those already there keep interacting with the app.

Locust starts --spawn-rate users per second, 10 by default, up to --users,
1,000 by default, then keeps them for --hold seconds, 10 by default, on the
showcase app by default: a single page with at least one widget of every
kind. At that pace, each server saturates at a moment of its own, which
tells them apart: at 100 users per second, the showcase app saturated every
server within 2 seconds, and what followed depended on chance. Each
simulated user speaks the protocol of its framework's frontend, as in
bench_load.py: it opens a WebSocket session and has the script run, like a
page load. Then, again and again, it waits 1 to 3 seconds, as a person
reading the page, and changes a widget the page shows, picked at random
(see locust_ramp.py).

The users record what they do, and the test computes, second by second:
the users, those still waiting for a session, the sessions opened and the
interactions, with their latency and their failures. The memory and CPU of
the server, and the CPU of Locust's processes, are read every second too.
The frameworks run one after the other, each alone on the machine.

With --down, the users then leave at the pace they came, and the test
goes on a while once they are all gone: whether the server answers as
fast on the way down, at the same number of users, and gives its memory
back. A newcomer opens the app every half second all along, which times
connecting on the way down too, when no user arrives; the results give,
for each band of --band users, up and down, the time to connect and the
server's memory (see curve_of).

The app is one of bench/apps, or of bench/corpus.toml, as
gdp-dashboard-template, which serves from its own directory. With
--server-cpus, the servers run on those cores, fixed at --cpu-mhz, and
Locust on the cores that share no cache with them; past --budget minutes,
no framework is started.

    python bench/bench_ramp.py --app gdp-dashboard-template --users 300 \
        --hold 10 --down 10 --free-threaded .venv315t/bin/python \
        --server-cpus 16,17 --cpu-mhz 2000
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import math
import os
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Self

import bench_apps
import common
import protocol
import psutil
import shaping

LOCUSTFILE = common.BENCH_DIR / "locust_ramp.py"
# Past this latency, at p95, users wait for the app.
SATURATION_MS = 1000.0
WARM_UP_SECONDS = 120


class Sampler:
    """Reads the memory and CPU of processes and their descendants every
    second, from a thread of its own. The CPU of descendants that ended
    still counts, so that it never goes backwards."""

    def __init__(self, roots: dict[str, int]) -> None:
        self._roots = {name: psutil.Process(pid) for name, pid in roots.items()}
        self._cpu: dict[str, dict[int, float]] = {name: {} for name in roots}
        self.samples: list[dict] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="sampler", daemon=True)

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join()

    def _read(self, name: str) -> tuple[int, float]:
        """The memory of the processes alive, and the CPU time of all of
        them so far."""
        root = self._roots[name]
        try:
            tree = [root, *root.children(recursive=True)]
        except psutil.Error:
            tree = []
        rss = 0
        for process in tree:
            try:
                times = process.cpu_times()
                rss += process.memory_info().rss
            except psutil.Error:
                continue
            self._cpu[name][process.pid] = times.user + times.system
        return rss, sum(self._cpu[name].values())

    def _run(self) -> None:
        previous = {name: self._read(name) for name in self._roots}
        last = time.time()
        while not self._stop.wait(1.0):
            now = time.time()
            sample: dict = {"time": now}
            for name in self._roots:
                rss, cpu = self._read(name)
                sample[f"{name}_rss_bytes"] = rss
                sample[f"{name}_cpu_percent"] = (
                    100 * (cpu - previous[name][1]) / (now - last)
                )
                previous[name] = (rss, cpu)
            last = now
            self.samples.append(sample)


def travel_seconds(args: argparse.Namespace) -> int:
    """How long the users take to arrive, and to leave."""
    return math.ceil(args.users / args.spawn_rate)


def ramp_seconds(args: argparse.Namespace) -> int:
    """How long the users take to arrive, and then stay; with --down, to
    leave and the bottom as well."""
    seconds = travel_seconds(args) + args.hold
    if args.down is not None:
        seconds += travel_seconds(args) + args.down
    return seconds


def run_locust(
    server: common.Server, args: argparse.Namespace, events_dir: Path
) -> list[dict]:
    """Runs the ramp with Locust, whose users write their events in
    `events_dir`; returns the samples of the server's and Locust's
    processes."""
    command = [
        sys.executable, "-m", "locust",
        "--locustfile", str(LOCUSTFILE),
        "--headless",
        "--host", server.url,
        "--processes", str(args.processes),
        "--only-summary",
        "--stop-timeout", "10",
        # Failures are results here, which the report shows.
        "--exit-code-on-error", "0",
        "--loglevel", "WARNING",
    ]  # fmt: skip
    environment = os.environ | {
        "BLITNOI_RAMP_EVENTS_DIR": str(events_dir),
        "BLITNOI_RAMP_TIMEOUT": str(args.timeout),
        "BLITNOI_RAMP_THINK": args.think,
        "BLITNOI_RAMP_PROTOCOL": server.framework.protocol,
    }
    if args.down is None:
        command += [
            "--users", str(args.users),
            "--spawn-rate", str(args.spawn_rate),
            # Locust starts the clock before its first user arrives, from
            # which the ramp is measured: the margin keeps its end in the run.
            "--run-time", f"{ramp_seconds(args) + 5}s",
        ]  # fmt: skip
    else:
        # The locustfile's UpAndDown sets the load, and ends the test.
        environment |= {
            "BLITNOI_RAMP_USERS": str(args.users),
            "BLITNOI_RAMP_SPAWN_RATE": str(args.spawn_rate),
            "BLITNOI_RAMP_HOLD": str(args.hold),
            "BLITNOI_RAMP_DOWN": str(args.down),
        }
    with subprocess.Popen(
        command,
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    ) as locust:
        # A deployed server's processes are out of reach: Locust's only.
        roots = {"clients": locust.pid}
        if server.process:
            roots["server"] = server.process.pid
        with Sampler(roots) as sampler:
            _, errors = locust.communicate(timeout=ramp_seconds(args) + 300)
    if locust.returncode:
        raise SystemExit(
            f"Locust failed with code {locust.returncode}:\n{errors[-3000:]}"
        )
    return sampler.samples


def read_events(events_dir: Path) -> list[tuple[float, str, str, float | None, bool]]:
    """The users' events, in order: (time, kind, user, latency, ok)."""
    events = []
    for path in events_dir.glob("events-*.csv"):
        for line in path.read_text(encoding="utf-8").splitlines():
            kind, user, stamp, latency, ok = line.split(",")
            events.append(
                (
                    float(stamp),
                    kind,
                    user,
                    float(latency) if latency else None,
                    ok == "1",
                )
            )
    events.sort()
    return events


def percentile(values: list[float], share: float) -> float | None:
    """The nearest-rank percentile, as common.summarize computes it."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(share * len(ordered)) - 1)]


@dataclass
class Second:
    """What happened during one second of the ramp."""

    users: int = 0
    waiting: int = 0
    opens: list[float] = field(default_factory=list)
    # The opens that began in this second, failed or not, and how long
    # each took: what a user arriving then waited.
    begun: list[float] = field(default_factory=list)
    begun_failed: int = 0
    interactions: list[float] = field(default_factory=list)
    failures: int = 0
    # The browsers an overloaded server took no session from, which come
    # back later (docs/specs/overload.md).
    turned_away: int = 0


def seconds_of(events: list, duration: int) -> list[Second]:
    """The ramp second by second, from the first user's arrival: the users
    there, and those without a session, at the end of each second; and the
    opens and interactions that ended during it."""
    if not events:
        return []
    start = next((e[0] for e in events if e[1] == "start"), events[0][0])
    seconds = [Second() for _ in range(duration)]
    present: set[str] = set()
    connected: set[str] = set()
    current = 0

    def close_seconds(until: int) -> None:
        nonlocal current
        while current < min(until, duration):
            seconds[current].users = len(present)
            seconds[current].waiting = len(present) - len(connected)
            current += 1

    for stamp, kind, user, latency, ok in events:
        index = int(stamp - start)
        close_seconds(index)
        if index >= duration:
            break
        second = seconds[index]
        if kind == "open" and latency is not None:
            began = seconds[max(0, int(stamp - latency / 1000 - start))]
            began.begun.append(latency)
            began.begun_failed += not ok
        if kind == "start":
            present.add(user)
        elif kind == "stop":
            present.discard(user)
            connected.discard(user)
        elif not ok:
            second.failures += 1
            connected.discard(user)
        elif kind == "turned_away":
            second.turned_away += 1
        elif kind == "open":
            second.opens.append(latency)
            if user in present:
                connected.add(user)
        else:
            second.interactions.append(latency)
    close_seconds(duration)
    return seconds


def series_of(seconds: list[Second], samples: list[dict], start: float) -> list[dict]:
    """One point per second, with the processes' samples of that second."""
    points = []
    for index, second in enumerate(seconds):
        point = {
            "seconds": index + 1,
            "users": second.users,
            "waiting": second.waiting,
            "opens_per_second": len(second.opens),
            "open_p50_ms": percentile(second.opens, 0.5),
            "open_p95_ms": percentile(second.opens, 0.95),
            # What a user arriving in this second waited to connect: the
            # opens begun then, a failed one for the time it took.
            "connect_p50_ms": percentile(second.begun, 0.5),
            "connect_p95_ms": percentile(second.begun, 0.95),
            "connect_failed": second.begun_failed,
            "interactions_per_second": len(second.interactions),
            "interaction_p50_ms": percentile(second.interactions, 0.5),
            "interaction_p95_ms": percentile(second.interactions, 0.95),
            "failures_per_second": second.failures,
            "turned_away_per_second": second.turned_away,
        }
        moment = start + index + 1
        # min() calls the key within the iteration that makes it.
        # pylint: disable-next=cell-var-from-loop
        near = min(samples, key=lambda s: abs(s["time"] - moment), default=None)
        if near is not None and abs(near["time"] - moment) <= 1:
            point |= {key: value for key, value in near.items() if key != "time"}
        points.append(point)
    return points


def summarize(seconds: list[Second], series: list[dict], args) -> dict:
    """The ramp in a few numbers."""
    # The users the app served until, in some second, it answered opens or
    # interactions in more than SATURATION_MS at p95, failed, or kept more
    # users waiting for a session than arrive in two seconds: Locust starts
    # its users in bursts.
    served, saturated_at = 0, None
    for point in series:
        slow = any(
            (point[key] or 0) > SATURATION_MS
            for key in ("open_p95_ms", "interaction_p95_ms")
        )
        waiting = point["waiting"] > 2 * args.spawn_rate
        if slow or point["failures_per_second"] or waiting:
            saturated_at = point["seconds"]
            break
        served = max(served, point["users"])
    # The seconds at the top, before any descent.
    top = travel_seconds(args) + args.hold
    held = seconds[top - args.hold : top] if args.hold else seconds[top - 1 : top]
    at_top = [latency for second in held for latency in second.interactions]
    first, last = (series[0], series[min(top, len(series)) - 1]) if series else ({}, {})
    connected = last.get("users", 0) - last.get("waiting", 0)
    growth = last.get("server_rss_bytes", 0) - first.get("server_rss_bytes", 0)
    # The most interactions answered over 10 seconds in a row: in a single
    # second, the interactions a server kept waiting can end all together.
    counts = [len(second.interactions) for second in seconds]
    width = min(10, len(counts)) or 1
    sustained = max(
        (sum(counts[i : i + width]) / width for i in range(len(counts) - width + 1)),
        default=0,
    )
    return {
        "users_reached": max((p["users"] for p in series), default=0),
        "users_with_a_session_at_the_top": connected,
        "opens": sum(len(s.opens) for s in seconds),
        "interactions": sum(len(s.interactions) for s in seconds),
        "failures": sum(s.failures for s in seconds),
        "turned_away": sum(s.turned_away for s in seconds),
        "peak_interactions_per_second": round(sustained, 1),
        "users_served": served,
        # The second of the ramp at which the app stopped serving its users.
        "saturated_at_second": saturated_at,
        "top_p50_ms": percentile(at_top, 0.5),
        "top_p95_ms": percentile(at_top, 0.95),
        "peak_server_memory_bytes": max(
            (p["server_rss_bytes"] for p in series if "server_rss_bytes" in p),
            default=None,
        ),
        # What the server grew by, over the ramp, per session it held at the
        # end: None without sessions.
        # A server can free more than the sessions take, as on a short ramp.
        "memory_per_session_bytes": growth / connected
        if connected and growth > 0
        else None,
        "peak_client_cpu_percent": max(
            (p.get("clients_cpu_percent", 0) for p in series), default=0
        ),
    } | (descent(seconds, series, args) if args.down is not None else {})


def descent(seconds: list[Second], series: list[dict], args) -> dict:
    """The way down against the way up: the time to connect, the failures,
    and the server's memory once every user has left."""
    travel, top = travel_seconds(args), travel_seconds(args) + args.hold
    bottom = seconds[top + travel :]
    start = seconds[: min(10, travel)]
    memory = [p["server_rss_bytes"] for p in series if "server_rss_bytes" in p]
    return {
        "failures_on_the_way_down": sum(s.failures for s in seconds[top:]),
        # Opens begun in the first seconds, with few users, and at the
        # bottom, with none but the newcomer, failed ones for the time they
        # took: equal when the server recovered.
        "open_p50_ms_at_the_start": percentile(
            [o for s in start for o in s.begun], 0.5
        ),
        "open_p50_ms_at_the_bottom": percentile(
            [o for s in bottom for o in s.begun], 0.5
        ),
        "server_memory_bytes_at_the_start": memory[0] if memory else None,
        "server_memory_bytes_at_the_bottom": memory[-1] if memory else None,
    }


def curve_of(seconds: list[Second], series: list[dict], args) -> list[dict]:
    """For each band of args.band users, on the way up and on the way down:
    the time to connect of the opens that began in that band, failed ones
    included for the time they took, the interactions' latency, and the
    server's memory, over the seconds the users were in that band."""
    top = travel_seconds(args) + args.hold
    bands: dict[tuple[str, int], dict] = {}
    for index, (second, point) in enumerate(zip(seconds, series, strict=True)):
        way = "up" if index < top else "down"
        band = min(second.users // args.band, args.users // args.band)
        entry = bands.setdefault(
            (way, band),
            {"opens": [], "failed": 0, "interactions": [], "memory": [], "failures": 0},
        )
        # A failed open counts for the time the user waited for it.
        entry["opens"] += second.begun
        entry["failed"] += second.begun_failed
        entry["interactions"] += second.interactions
        entry["failures"] += second.failures
        if "server_rss_bytes" in point:
            entry["memory"].append(point["server_rss_bytes"])
    return [
        {
            "way": way,
            "users": band * args.band,
            "opens": len(entry["opens"]),
            "failed_opens": entry["failed"],
            "open_p50_ms": percentile(entry["opens"], 0.5),
            "open_p95_ms": percentile(entry["opens"], 0.95),
            "interactions": len(entry["interactions"]),
            "interaction_p50_ms": percentile(entry["interactions"], 0.5),
            "interaction_p95_ms": percentile(entry["interactions"], 0.95),
            "failures": entry["failures"],
            "server_rss_bytes": percentile(entry["memory"], 0.5),
        }
        for (way, band), entry in bands.items()
    ]


def window(seconds: list[Second], end: int, width: int = 10) -> dict:
    """The seconds before `end`, together."""
    part = seconds[max(0, end - width) : end]
    interactions = [latency for second in part for latency in second.interactions]
    return {
        "users": part[-1].users,
        "waiting": part[-1].waiting,
        "interactions_per_second": len(interactions) / len(part),
        "p50": percentile(interactions, 0.5),
        "p95": percentile(interactions, 0.95),
        "failures_per_second": sum(s.failures for s in part) / len(part),
    }


def benchmark(
    framework: common.Framework,
    script: Path,
    args,
    directory: Path,
    cwd: Path | None = None,
) -> dict:
    """The ramp on `framework`, serving `script` from `cwd`."""
    events_dir = directory / f"{framework.name}-events"
    events_dir.mkdir()
    started = time.monotonic()
    with common.run_server(framework, script, cwd=cwd) as server:
        # The first page imports the app's modules: on two slow cores, that
        # can take longer than a user's timeout.
        asyncio.run(protocol.warm_up(server, max(args.timeout, WARM_UP_SECONDS)))
        samples = run_locust(server, args, events_dir)
    events = read_events(events_dir)
    seconds = seconds_of(events, ramp_seconds(args))
    start = next((e[0] for e in events if e[1] == "start"), 0.0)
    series = series_of(seconds, samples, start)
    summary = summarize(seconds, series, args)
    print(
        f"{framework.name:>9}: {summary['users_reached']:,} users, "
        f"{summary['interactions']:,} interactions, {summary['failures']:,} failures, "
        f"peak {summary['peak_interactions_per_second']:,.0f}/s over 10 s, "
        f"served up to {summary['users_served']:,} users",
        file=sys.stderr,
        flush=True,
    )
    tables = [
        {"seconds": end} | window(seconds, end)
        for end in range(10, len(seconds) + 1, 10)
    ]
    return {
        "summary": summary,
        "curve": curve_of(seconds, series, args),
        "series": series,
        "every_10_seconds": tables,
        # How long it took, server start included, for sizing a run.
        "minutes": round((time.monotonic() - started) / 60, 2),
    }


def _ms(value: float | None) -> str:
    return "–" if value is None else f"{value:,.1f} ms"


def print_tables(results: dict[str, dict], args: argparse.Namespace) -> list[list]:
    common.print_table(
        f"`{args.app}` app, {args.spawn_rate:,} more users per second up to "
        f"{args.users:,}, then {args.hold} s",
        [
            "Framework", "Users", "With a session at the top", "Interactions",
            "Failures", "Turned away", "Peak interactions/s over 10 s",
            "Users served", "Saturated at",
            "p50 at the top", "p95 at the top", "Peak server memory",
            "Peak client CPU",
        ],
        [
            [
                name,
                f"{s['users_reached']:,}",
                f"{s['users_with_a_session_at_the_top']:,}",
                f"{s['interactions']:,}",
                f"{s['failures']:,}",
                f"{s['turned_away']:,}",
                f"{s['peak_interactions_per_second']:,.0f}",
                f"{s['users_served']:,}",
                "never" if s["saturated_at_second"] is None
                else f"{s['saturated_at_second']} s",
                _ms(s["top_p50_ms"]),
                _ms(s["top_p95_ms"]),
                "–" if s["peak_server_memory_bytes"] is None
                else common.mb(s["peak_server_memory_bytes"]),
                f"{s['peak_client_cpu_percent']:,.0f} %",
            ]
            for name, s in ((n, r["summary"]) for n, r in results.items())
        ],
    )  # fmt: skip
    print(
        "\nUsers served: the users there before the first second in which the "
        f"app answered opens or interactions in more than {SATURATION_MS / 1000:g} s "
        "at p95, failed, or kept more users waiting for a session than arrive "
        "in two seconds; that second is when it saturated. A user whose open or "
        "interaction fails opens a new session at its next interaction. Turned "
        "away: the times an overloaded server took no new session, which is no "
        "failure: the browser comes back, and waits meanwhile."
    )
    rows = []
    for index in range(max(len(r["every_10_seconds"]) for r in results.values())):
        for name, result in results.items():
            if index >= len(result["every_10_seconds"]):
                continue
            row = result["every_10_seconds"][index]
            point = result["series"][row["seconds"] - 1]
            rows.append(
                [
                    row["seconds"],
                    f"{row['users']:,}",
                    name,
                    f"{row['waiting']:,}",
                    f"{row['interactions_per_second']:,.0f}",
                    _ms(row["p50"]),
                    _ms(row["p95"]),
                    f"{row['failures_per_second']:,.1f}",
                    common.mb(point["server_rss_bytes"])
                    if "server_rss_bytes" in point
                    else "–",
                    f"{point['server_cpu_percent']:,.0f} %"
                    if "server_cpu_percent" in point
                    else "–",
                ]
            )
    # A ramp shorter than 10 seconds, as in a trial run, has no such row.
    if rows:
        common.print_table(
            "Every 10 seconds, over the 10 seconds before",
            [
                "Seconds", "Users", "Framework", "Waiting for a session",
                "Interactions/s", "p50", "p95", "Failures/s", "Server memory",
                "Server CPU",
            ],
            rows,
        )  # fmt: skip
    pairs = [(name, "streamlit") for name in results if name != "streamlit"]
    pairs += [(name, "blitnoi") for name in results if name.startswith("blitnoi-")]
    # Each free-threaded Blitnoï against Streamlit on the same interpreter.
    pairs += [
        (name, "streamlit" + name.removeprefix("blitnoi"))
        for name in results
        if name.startswith("blitnoi-")
    ]
    comparison = []
    for name, reference in pairs:
        if reference not in results:
            continue
        ours, theirs = results[name]["summary"], results[reference]["summary"]
        comparison.append(
            [
                f"{name} vs {reference}",
                common.times(
                    ours["peak_interactions_per_second"],
                    theirs["peak_interactions_per_second"],
                    "more",
                ),
                common.times(ours["users_served"], theirs["users_served"], "more"),
                common.times(
                    ours["users_with_a_session_at_the_top"],
                    theirs["users_with_a_session_at_the_top"],
                    "more",
                ),
                common.times(
                    theirs["top_p95_ms"] or 0, ours["top_p95_ms"] or 0, "faster"
                ),
                common.times(
                    theirs["memory_per_session_bytes"] or 0,
                    ours["memory_per_session_bytes"] or 0,
                    "smaller",
                ),
            ]
        )
    if not comparison:
        return []
    common.print_table(
        "Comparisons",
        [
            "", "Peak interactions/s", "Users served", "With a session at the top",
            "p95 at the top", "Memory per session",
        ],
        comparison,
    )  # fmt: skip
    if any("–" in row for row in comparison):
        print(
            "\nA dash: the frameworks cannot be compared on that measure, as one "
            "of them has none, such as no interaction or no session."
        )
    return comparison


def with_overload(
    framework: common.Framework, args: argparse.Namespace
) -> common.Framework:
    """The framework, turning new sessions away under overload; Streamlit
    has no such option, and turns none away."""
    if framework.package != "blitnoi":
        return framework
    options = [
        option
        for name, value in (
            ("maxWait", args.overload_max_wait),
            ("maxSessions", args.overload_max_sessions),
        )
        if value
        for option in (f"--blitnoi.overload.{name}", str(value))
    ]
    if not options:
        return framework
    return dataclasses.replace(
        framework, extra_options=(*framework.extra_options, *options)
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--app",
        default="showcase",
        help="an app of bench/apps, or of bench/corpus.toml such as "
        "gdp-dashboard-template",
    )
    parser.add_argument("--users", type=int, default=1_000, help="users at the top")
    parser.add_argument(
        "--spawn-rate", type=int, default=10, help="users added per second"
    )
    parser.add_argument(
        "--hold", type=int, default=10, help="seconds at the top, once all users are in"
    )
    parser.add_argument(
        "--down",
        type=int,
        metavar="SECONDS",
        help="then the users leave at the pace they came, and the test goes on "
        "SECONDS once they are all gone",
    )
    parser.add_argument(
        "--band",
        type=int,
        default=25,
        help="users per band of the curve, up and down",
    )
    parser.add_argument(
        "--think",
        default="1,3",
        help="range of the seconds a user waits between interactions",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30,
        help="seconds before an open or an interaction fails",
    )
    parser.add_argument(
        "--processes",
        type=int,
        default=8,
        help="Locust's processes, which simulate the users",
    )
    parser.add_argument(
        "--free-threaded",
        metavar="PYTHON",
        help="a free-threaded interpreter, such as .venv315t/bin/python: the "
        "test also measures Blitnoï served by it, without the interpreter lock",
    )
    parser.add_argument(
        "--streamlit-free-threaded",
        metavar="PYTHON",
        help="a free-threaded interpreter with Streamlit installed, such as "
        ".venv315t-streamlit/bin/python: the test also measures Streamlit "
        "served by it",
    )
    parser.add_argument(
        "--jit",
        metavar="PYTHON",
        help="an interpreter with a JIT compiler, such as .venv314/bin/python: "
        "the test also measures Blitnoï served by it, with the JIT on",
    )
    parser.add_argument(
        "--overload-max-wait",
        type=float,
        default=0.0,
        help="seconds a run may wait for its turn before Blitnoï turns new "
        "sessions away (blitnoi.overload.maxWait); 0 turns none away",
    )
    parser.add_argument(
        "--overload-max-sessions",
        type=int,
        default=0,
        help="sessions Blitnoï holds before it turns new ones away "
        "(blitnoi.overload.maxSessions); 0 turns none away",
    )
    parser.add_argument(
        "--control",
        action="store_true",
        help="also serve Streamlit with TCP_NODELAY on, as streamlit-nodelay",
    )
    parser.add_argument(
        "--only", help="run a single framework, e.g. streamlit or blitnoi-3.15t"
    )
    parser.add_argument(
        "--server-python",
        help="interpreter that runs the servers, e.g. a free-threaded build; "
        "the clients keep this one",
    )
    parser.add_argument(
        "--server-jit",
        action="store_true",
        help="run the servers with the JIT compiler of their interpreter on",
    )
    parser.add_argument(
        "--server-cpus",
        help="cores the servers run on, as 16,17; Locust gets the others",
    )
    parser.add_argument(
        "--cpu-mhz", type=int, help="frequency those cores are fixed at, e.g. 2000"
    )
    common.add_budget_argument(parser)
    args = parser.parse_args()
    args.budget = common.Budget(args.budget)
    if args.cpu_mhz and not args.server_cpus:
        parser.error("--cpu-mhz needs --server-cpus")
    corpus = None
    if args.app not in common.app_names():
        corpus = next(iter(bench_apps.corpus([args.app])), None)
        if corpus is None:
            parser.error(f"no app {args.app} in bench/apps nor bench/corpus.toml")
    common.set_server_python(args.server_python, args.server_jit)
    frameworks = list(common.FRAMEWORKS)
    if args.control or args.only == common.NODELAY.name:
        frameworks.insert(1, common.NODELAY)
    if args.free_threaded:
        # Absolute: a corpus app's server starts from the app's directory.
        frameworks.append(
            common.free_threaded(str(Path(args.free_threaded).absolute()))
        )
    if args.streamlit_free_threaded:
        frameworks.insert(
            frameworks.index(common.FRAMEWORKS[0]) + 1,
            common.streamlit_free_threaded(
                str(Path(args.streamlit_free_threaded).absolute())
            ),
        )
    if args.jit:
        frameworks.append(common.jit(args.jit))
    frameworks = [f for f in frameworks if args.only in (None, f.name)]
    frameworks = [with_overload(f, args) for f in frameworks]
    if not frameworks:
        raise SystemExit(f"No framework named {args.only}")
    common.require_release_build(frameworks)
    # Locust's processes and the servers, started afterwards, inherit it.
    common.raise_open_file_limit()

    if args.server_cpus:
        os.environ[common.SERVER_CPUS_VARIABLE] = args.server_cpus
    cpus = common.server_cpus()
    # Locust's processes, started afterwards, inherit the cores left.
    shaping.keep_clients_off(cpus)
    results, failed = {}, {}
    try:
        if args.cpu_mhz:
            shaping.fix_cpus(cpus, args.cpu_mhz)
        with tempfile.TemporaryDirectory() as directory:
            for f in frameworks:
                if args.budget.spent(f.name):
                    continue
                if corpus:
                    script, cwd = corpus.script, corpus.script.parent
                else:
                    script, cwd = common.write_app(args.app, f, Path(directory)), None
                # A server that fails costs its own results, not the others'.
                try:
                    results[f.name] = benchmark(f, script, args, Path(directory), cwd)
                except (Exception, SystemExit) as error:  # noqa: BLE001
                    failed[f.name] = f"{type(error).__name__}: {error}"[:500]
                    print(f"{f.name} failed: {failed[f.name]}", file=sys.stderr)
    finally:
        if args.cpu_mhz:
            shaping.undo()
    if not results:
        raise SystemExit("Out of time: no framework measured")
    record = {
        "app": args.app,
        "source": corpus.source if corpus else None,
        "overload_max_wait": args.overload_max_wait,
        "overload_max_sessions": args.overload_max_sessions,
        "users": args.users,
        "spawn_rate": args.spawn_rate,
        "hold": args.hold,
        "down": args.down,
        "band": args.band,
        "think": args.think,
        "timeout": args.timeout,
        "processes": args.processes,
        "saturation_ms": SATURATION_MS,
        # The interpreter of each framework's server.
        "pythons": {f.name: common.python_version(f.interpreter) for f in frameworks},
        # From each server's own environment, so that a framework on the
        # servers' interpreter counts --server-jit as well as its own env.
        "jits": {
            f.name: common.jit_enabled(f.interpreter, f.environ) for f in frameworks
        },
        "comparison": print_tables(results, args),
        "server_cpus": sorted(cpus) if cpus else None,
        "cpu_mhz": args.cpu_mhz,
        "minutes": round(args.budget.elapsed() / 60, 2),
        "budget_minutes": args.budget.minutes,
        "skipped": args.budget.skipped,
        "failed": failed,
    }
    print(f"\nResults saved to {common.save('ramp', record | {'frameworks': results})}")
    if failed:
        raise SystemExit(f"Failed: {', '.join(failed)}")


if __name__ == "__main__":
    main()
