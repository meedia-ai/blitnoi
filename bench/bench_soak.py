# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Endurance test: a steady crowd of users on one server for hours, and
where the server stands every minute.

Locust starts --spawn-rate users per second up to --users, 100 by default,
and keeps them for --duration, 2 hours by default, on the showcase app by
default. They are the users of bench_ramp.py (see locust_ramp.py): each one
opens the app, then changes a widget every 1 to 3 seconds. Half of them
stay the whole test; each of the others leaves after 2 to 10 minutes, and
another person takes its place at once, so that sessions keep opening and
closing while the users stay as many. The load should stay well below what
the server saturates at, which bench_ramp.py finds: at saturation, the test
measures the queue, which hides a slow drift.

Every --interval seconds, 60 by default, the test writes a row to a CSV
file and a line on standard error:

- the users, those with a session, the sessions opened, the interactions
  with their p50, p95, p99 and worst latency, the failures, over the
  interval, from the events the users write as they go;
- the server's resident and unique memory, its CPU and the clients' CPU;
- from the server's metrics: its open files, threads, active sessions,
  cache entries, and the mean wait of a run for its turn;
- the machine's mean CPU frequency, its hottest temperature and the memory
  it has left, which tell a server slowing down from a laptop throttling.

Once the users leave, the server stays up for --cooldown seconds, 5 minutes
by default, longer than a disconnected session lives, and the test keeps
measuring: the memory should come back near where it started. The report
fits a line through the rows after --warm-up, 15 minutes by default, and
gives what each measure grew by per hour: a leak is a slope, where a
working server levels off.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import dataclasses
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

import common
import protocol
import psutil
from bench_ramp import LOCUSTFILE, percentile

# Bytes per mebibyte, for the rows.
MIB = 1 << 20
# How long after the end of an interval its events are read: the users write
# each one when its interaction ends, which can be a little later.
GRACE_SECONDS = 2.0
# How much longer than the load Locust runs: its clock starts after this
# process starts it.
LOCUST_MARGIN_SECONDS = 5
# How late a row can be before the test stops: later, the machine slept or
# stalled, and the rows would all be written at once on its return.
LATE_SECONDS = 30.0
COLUMNS = (
    "elapsed_s", "phase", "users", "connected", "opens", "interactions",
    "interactions_per_s", "p50_ms", "p95_ms", "p99_ms", "max_ms", "failures",
    "turned_away", "server_rss_mib", "server_uss_mib", "server_cpu_percent",
    "clients_cpu_percent", "open_fds", "threads", "active_sessions",
    "session_connects", "session_disconnects", "cache_entries", "run_wait_ms",
    "cpu_mhz", "temperature_c", "available_mib",
)  # fmt: skip
# The measures whose slope the report gives, with their unit.
TRENDS = (
    ("server_rss_mib", "MiB"),
    ("server_uss_mib", "MiB"),
    ("open_fds", ""),
    ("threads", ""),
    ("active_sessions", ""),
    ("cache_entries", ""),
    ("interactions_per_s", "/s"),
    ("p50_ms", "ms"),
    ("p95_ms", "ms"),
    ("run_wait_ms", "ms"),
    ("cpu_mhz", "MHz"),
    ("temperature_c", "°C"),
)


def parse_duration(text: str) -> int:
    """Seconds from `90`, `90s`, `45m`, `2h` or `2h30m`."""
    match = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s?)?", text.strip())
    if not text.strip() or match is None:
        raise argparse.ArgumentTypeError(f"not a duration: {text}")
    hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def duration(seconds: int) -> str:
    """`2 h 30 min`, `3 min`, `45 s`."""
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    parts = [(hours, "h"), (minutes, "min"), (seconds, "s")]
    return " ".join(f"{n} {unit}" for n, unit in parts if n) or "0 s"


def spaced(unit: str) -> str:
    """A unit after a number: ` MiB`, `/s`, ` °C`."""
    return unit if not unit or unit.startswith("/") else f" {unit}"


def parse_cpus(text: str) -> set[int]:
    """The CPUs of a list such as `0-3,6`."""
    cpus: set[int] = set()
    for part in text.split(","):
        first, _, last = part.partition("-")
        cpus.update(range(int(first), int(last or first) + 1))
    return cpus


class Processes:
    """The memory and CPU of a process and its descendants. The CPU of
    descendants that ended still counts, so that it never goes backwards."""

    def __init__(self, pid: int) -> None:
        self._root = psutil.Process(pid)
        self._cpu: dict[int, float] = {}
        self._last = (time.monotonic(), 0.0)
        # The first CPU percent counts from here, not from the start.
        self.read()

    def read(self, *, unique: bool = False) -> tuple[int, int, float]:
        """Resident and unique bytes, and the CPU percent since the last
        read; the unique bytes, slower to read, only when asked."""
        try:
            tree = [self._root, *self._root.children(recursive=True)]
        except psutil.Error:
            tree = []
        rss = uss = 0
        for process in tree:
            try:
                times = process.cpu_times()
                if unique:
                    memory = process.memory_full_info()
                    uss += memory.uss
                else:
                    memory = process.memory_info()
                rss += memory.rss
            except psutil.Error:
                continue
            self._cpu[process.pid] = times.user + times.system
        now, cpu = time.monotonic(), sum(self._cpu.values())
        then, before = self._last
        self._last = (now, cpu)
        return rss, uss, 100 * (cpu - before) / max(now - then, 1e-9)


class Metrics:
    """The families of the server's /_stcore/metrics the rows report."""

    def __init__(self, url: str) -> None:
        self._url = url + "/_stcore/metrics"
        self._wait = (0.0, 0.0)

    def read(self) -> dict[str, float | None]:
        try:
            with urllib.request.urlopen(self._url, timeout=10) as response:
                text = response.read().decode()
        except OSError:
            return {}
        values: dict[str, float] = {}
        for line in text.splitlines():
            if line.startswith("#") or " " not in line:
                continue
            name, _, value = line.rpartition(" ")
            family = name.partition("{")[0]
            if family == "session_events_total":
                kind = re.search(r'type="([^"]*)"', name)
                family = f"session_{kind.group(1) if kind else ''}"
            try:
                values[family] = values.get(family, 0.0) + float(value)
            except ValueError:
                continue
        wait = (
            values.get("blitnoi_run_wait_seconds_sum", 0.0),
            values.get("blitnoi_run_wait_seconds_count", 0.0),
        )
        runs = wait[1] - self._wait[1]
        mean_wait = 1000 * (wait[0] - self._wait[0]) / runs if runs else None
        self._wait = wait
        return {
            "open_fds": values.get("process_open_fds"),
            "threads": values.get("process_threads"),
            "active_sessions": values.get("active_sessions"),
            "session_connect": values.get("session_connect"),
            "session_disconnect": values.get("session_disconnect"),
            "cache_entries": values.get("blitnoi_cache_entries"),
            "run_wait_ms": mean_wait,
        }


def machine() -> dict[str, float | None]:
    """The mean frequency of the CPUs, the hottest temperature the sensors
    give, and the memory the machine has left."""
    frequencies = psutil.cpu_freq(percpu=True) or []
    temperatures = [
        reading.current
        for readings in (getattr(psutil, "sensors_temperatures", dict)() or {}).values()
        for reading in readings
        if reading.current
    ]
    return {
        "cpu_mhz": sum(f.current for f in frequencies) / len(frequencies)
        if frequencies
        else None,
        "temperature_c": max(temperatures, default=None),
        "available_mib": psutil.virtual_memory().available / MIB,
    }


@dataclass
class Interval:
    """What the users did during one interval."""

    opens: int = 0
    interactions: list[float] = field(default_factory=list)
    failures: int = 0
    turned_away: int = 0


class Events:
    """Follows the files the users write their events to, as they go."""

    def __init__(self, directory: Path) -> None:
        self._directory = directory
        self._files: dict[Path, IO[str]] = {}
        self._partial: dict[Path, str] = {}
        # Events read past the end of the interval being counted.
        self._later: list[tuple[float, str, str, float | None, bool]] = []
        self.present: set[str] = set()
        self.connected: set[str] = set()
        self.totals = {"opens": 0, "interactions": 0, "failures": 0, "turned_away": 0}

    def _read(self) -> list[tuple[float, str, str, float | None, bool]]:
        for path in self._directory.glob("events-*.csv"):
            if path not in self._files:
                self._files[path] = path.open(encoding="utf-8")
                self._partial[path] = ""
        events = []
        for path, file in self._files.items():
            text = self._partial[path] + file.read()
            *lines, self._partial[path] = text.split("\n")
            for line in lines:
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
        return events

    def until(self, end: float) -> Interval:
        """The events that ended before `end` and after the last call."""
        events = sorted(self._later + self._read())
        self._later = [event for event in events if event[0] >= end]
        interval = Interval()
        for _, kind, user, latency, ok in (e for e in events if e[0] < end):
            if kind == "start":
                self.present.add(user)
            elif kind == "stop":
                self.present.discard(user)
                self.connected.discard(user)
            elif not ok:
                interval.failures += 1
                self.connected.discard(user)
            elif kind == "turned_away":
                interval.turned_away += 1
            elif kind == "open":
                interval.opens += 1
                if user in self.present:
                    self.connected.add(user)
            else:
                assert latency is not None
                interval.interactions.append(latency)
        self.totals["opens"] += interval.opens
        self.totals["interactions"] += len(interval.interactions)
        self.totals["failures"] += interval.failures
        self.totals["turned_away"] += interval.turned_away
        return interval

    def close(self) -> None:
        for file in self._files.values():
            file.close()


def start_locust(
    server: common.Server, args, events_dir: Path, log: IO[str]
) -> subprocess.Popen:
    command = [
        sys.executable, "-m", "locust",
        "--locustfile", str(LOCUSTFILE),
        "--headless",
        "--host", server.url,
        "--users", str(args.users),
        "--spawn-rate", str(args.spawn_rate),
        "--run-time", f"{args.duration + LOCUST_MARGIN_SECONDS}s",
        "--processes", str(args.processes),
        "--only-summary",
        "--stop-timeout", "10",
        "--exit-code-on-error", "0",
        "--loglevel", "WARNING",
    ]  # fmt: skip
    environment = os.environ | {
        "BLITNOI_RAMP_EVENTS_DIR": str(events_dir),
        "BLITNOI_RAMP_TIMEOUT": str(args.timeout),
        "BLITNOI_RAMP_THINK": args.think,
        "BLITNOI_RAMP_PROTOCOL": server.framework.protocol,
        "BLITNOI_RAMP_LIFETIME": args.lifetime,
        "BLITNOI_RAMP_STAYING": str(args.staying),
        "BLITNOI_RAMP_LINE_BUFFERED": "1",
    }
    return subprocess.Popen(
        command,
        env=environment,
        stdout=subprocess.DEVNULL,
        # A file, not a pipe, which hours of warnings would fill.
        stderr=log,
    )


def _round(value: float | None, digits: int = 1) -> float | str:
    return "" if value is None else round(value, digits)


def row_of(
    elapsed: float,
    phase: str,
    interval: Interval,
    events: Events,
    seconds: float,
    server: tuple[int, int, float],
    clients: float,
    metrics: dict[str, float | None],
    previous: dict[str, float | None],
) -> dict:
    latencies = interval.interactions

    def delta(name: str) -> float | str:
        now, before = metrics.get(name), previous.get(name)
        return "" if now is None or before is None else now - before

    rss, uss, cpu = server
    return {
        "elapsed_s": round(elapsed),
        "phase": phase,
        "users": len(events.present),
        "connected": len(events.connected),
        "opens": interval.opens,
        "interactions": len(latencies),
        "interactions_per_s": round(len(latencies) / seconds, 1),
        "p50_ms": _round(percentile(latencies, 0.5)),
        "p95_ms": _round(percentile(latencies, 0.95)),
        "p99_ms": _round(percentile(latencies, 0.99)),
        "max_ms": _round(max(latencies, default=None)),
        "failures": interval.failures,
        "turned_away": interval.turned_away,
        "server_rss_mib": round(rss / MIB, 1),
        "server_uss_mib": round(uss / MIB, 1),
        "server_cpu_percent": round(cpu),
        "clients_cpu_percent": round(clients),
        "open_fds": _round(metrics.get("open_fds"), 0),
        "threads": _round(metrics.get("threads"), 0),
        "active_sessions": _round(metrics.get("active_sessions"), 0),
        "session_connects": delta("session_connect"),
        "session_disconnects": delta("session_disconnect"),
        "cache_entries": _round(metrics.get("cache_entries"), 0),
        "run_wait_ms": _round(metrics.get("run_wait_ms"), 2),
    } | {name: _round(value) for name, value in machine().items()}


def progress(row: dict) -> str:
    """The row in a line, for whoever watches the test."""

    def value(name: str, unit: str = "") -> str:
        return "–" if row[name] == "" else f"{row[name]:,}{spaced(unit)}"

    minutes, seconds = divmod(row["elapsed_s"], 60)
    return (
        f"{minutes // 60:d}:{minutes % 60:02d}:{seconds:02d} {row['phase']:<8} "
        f"users {row['users']:,} ({row['connected']:,} connected), "
        f"{row['interactions_per_s']:,}/s, p95 {value('p95_ms', 'ms')}, "
        f"{row['failures']} failures, RSS {row['server_rss_mib']:,} MiB "
        f"(USS {row['server_uss_mib']:,}), fds {value('open_fds')}, "
        f"threads {value('threads')}, sessions {value('active_sessions')}, "
        f"CPU {row['server_cpu_percent']} % / clients {row['clients_cpu_percent']} %, "
        f"{value('cpu_mhz', 'MHz')}, {value('temperature_c', '°C')}"
    )


def slope(rows: list[dict], name: str) -> dict | None:
    """The least-squares line through a measure: its start, its slope per
    hour, and that slope against the measure's mean."""
    points = [(r["elapsed_s"] / 3600, r[name]) for r in rows if r[name] != ""]
    if len(points) < 3:
        return None
    n = len(points)
    mean_x = sum(x for x, _ in points) / n
    mean_y = sum(y for _, y in points) / n
    spread = sum((x - mean_x) ** 2 for x, _ in points)
    if not spread:
        return None
    per_hour = sum((x - mean_x) * (y - mean_y) for x, y in points) / spread
    return {
        "mean": mean_y,
        "per_hour": per_hour,
        "relative_per_hour": per_hour / mean_y if mean_y else None,
        "first": points[0][1],
        "last": points[-1][1],
    }


def report(rows: list[dict], baseline: dict, args, totals: dict) -> dict:
    load = [r for r in rows if r["phase"] == "load"]
    held = [r for r in load if r["elapsed_s"] >= args.warm_up]
    cooldown = [r for r in rows if r["phase"] == "cooldown"]
    trends = {name: slope(held, name) for name, _ in TRENDS}
    latencies = [r["p95_ms"] for r in held if r["p95_ms"] != ""]
    memory = {
        "before_mib": baseline["server_rss_mib"],
        "end_of_load_mib": load[-1]["server_rss_mib"] if load else None,
        "end_of_cooldown_mib": cooldown[-1]["server_rss_mib"] if cooldown else None,
        "peak_mib": max((r["server_rss_mib"] for r in rows), default=None),
    }
    common.print_table(
        f"`{args.app}` app, {args.users:,} users for {duration(args.duration)}, "
        f"line fitted from {duration(args.warm_up)} on ({len(held)} rows)",
        ["Measure", "Mean", "First", "Last", "Per hour", "Per hour, of the mean"],
        [
            [
                name,
                f"{t['mean']:,.1f}{spaced(unit)}",
                f"{t['first']:,.1f}{spaced(unit)}",
                f"{t['last']:,.1f}{spaced(unit)}",
                f"{t['per_hour']:+,.2f}{spaced(unit)}",
                "–"
                if t["relative_per_hour"] is None
                else f"{100 * t['relative_per_hour']:+.2f} %",
            ]
            for name, unit in TRENDS
            if (t := trends[name]) is not None
        ],
    )
    common.print_table(
        "Totals",
        ["Opens", "Interactions", "Failures", "Turned away", "Worst p95",
         "Server memory before", "End of load", "End of cooldown", "Peak"],
        [[
            f"{totals['opens']:,}", f"{totals['interactions']:,}",
            f"{totals['failures']:,}", f"{totals['turned_away']:,}",
            "–" if not latencies else f"{max(latencies):,.1f} ms",
            *("–" if v is None else f"{v:,.1f} MiB" for v in memory.values()),
        ]],
    )  # fmt: skip
    return {"trends": trends, "memory": memory, "totals": totals}


def soak(framework: common.Framework, script: Path, args, directory: Path, out: Path):
    events_dir = directory / "events"
    events_dir.mkdir()
    rows: list[dict] = []
    with out.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=COLUMNS)
        writer.writeheader()

        def write(row: dict) -> None:
            rows.append(row)
            writer.writerow(row)
            file.flush()
            print(progress(row), file=sys.stderr, flush=True)

        if args.server_cpus:
            os.sched_setaffinity(0, args.server_cpus)
        with common.run_server(framework, script) as server:
            asyncio.run(protocol.warm_up(server, args.timeout))
            server_processes = Processes(server.process.pid)
            metrics = Metrics(server.url)
            events = Events(events_dir)
            previous = metrics.read()
            baseline = row_of(
                0, "before", Interval(), events, 1, server_processes.read(unique=True),
                0, previous, previous,
            )  # fmt: skip
            write(baseline)
            if args.client_cpus:
                os.sched_setaffinity(0, args.client_cpus)
            started = time.time()
            log = (directory / "locust.log").open("w", encoding="utf-8")
            locust = start_locust(server, args, events_dir, log)
            if args.client_cpus or args.server_cpus:
                os.sched_setaffinity(0, args.all_cpus)
            clients = Processes(locust.pid)
            # Locust runs a little longer, so that the last interval of the
            # load has all its users: the rows after this are the cooldown.
            end_of_load = started + args.duration
            tick = started
            try:
                while True:
                    tick += args.interval
                    phase = "load" if tick <= end_of_load else "cooldown"
                    if tick > end_of_load + args.cooldown:
                        break
                    time.sleep(max(0.0, tick + GRACE_SECONDS - time.time()))
                    late = time.time() - tick - GRACE_SECONDS
                    if late > LATE_SECONDS:
                        raise SystemExit(
                            f"The row at {duration(round(tick - started))} came "
                            f"{duration(round(late))} late: the machine slept or "
                            "stalled, and the test stops. The rows before it "
                            "stand."
                        )
                    interval = events.until(tick)
                    current = metrics.read()
                    write(
                        row_of(
                            tick - started, phase, interval, events, args.interval,
                            server_processes.read(unique=True),
                            clients.read()[2],
                            current, previous,
                        )
                    )  # fmt: skip
                    previous = current
                    if locust.poll() is None and time.time() > end_of_load + 300:
                        raise SystemExit("Locust did not stop in time")
            finally:
                if locust.poll() is None:
                    locust.terminate()
                locust.wait(timeout=60)
                log.close()
                events.close()
    if locust.returncode:
        errors = (directory / "locust.log").read_text(encoding="utf-8")
        raise SystemExit(
            f"Locust failed with code {locust.returncode}:\n{errors[-3000:]}"
        )
    return rows, baseline, events.totals


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--app", default="showcase", choices=common.app_names())
    parser.add_argument("--users", type=int, default=100, help="users at once")
    parser.add_argument(
        "--spawn-rate", type=int, default=10, help="users added per second at the start"
    )
    parser.add_argument(
        "--duration", type=parse_duration, default="2h",
        help="how long the users stay, such as 2h30m",
    )  # fmt: skip
    parser.add_argument(
        "--interval", type=parse_duration, default="60",
        help="seconds between two rows",
    )  # fmt: skip
    parser.add_argument(
        "--warm-up", type=parse_duration, default="15m",
        help="rows before this are left out of the fitted lines",
    )  # fmt: skip
    parser.add_argument(
        "--cooldown", type=parse_duration, default="5m",
        help="how long the server is measured once the users left",
    )  # fmt: skip
    parser.add_argument(
        "--lifetime", default="120,600",
        help="range of the seconds a user who does not stay keeps the page "
        "open; an empty string keeps every user",
    )  # fmt: skip
    parser.add_argument(
        "--staying", type=float, default=0.5,
        help="the share of the users who stay the whole test",
    )  # fmt: skip
    parser.add_argument(
        "--think", default="1,3",
        help="range of the seconds a user waits between interactions",
    )  # fmt: skip
    parser.add_argument(
        "--timeout", type=float, default=30,
        help="seconds before an open or an interaction fails",
    )  # fmt: skip
    parser.add_argument(
        "--processes",
        type=int,
        default=4,
        help="Locust's processes, which simulate the users",
    )
    parser.add_argument(
        "--server-cpus", type=parse_cpus,
        help="the CPUs the server runs on, such as 0-3",
    )  # fmt: skip
    parser.add_argument(
        "--client-cpus", type=parse_cpus,
        help="the CPUs Locust runs on, such as 4-7",
    )  # fmt: skip
    parser.add_argument("--out", type=Path, help="the CSV file of the rows")
    parser.add_argument(
        "--server-python",
        help="interpreter that runs the server, e.g. a free-threaded build",
    )
    args = parser.parse_args()
    if args.duration <= 0 or args.interval <= 0:
        parser.error("--duration and --interval must be positive")
    args.all_cpus = os.sched_getaffinity(0)
    if args.server_cpus and not args.client_cpus:
        args.client_cpus = args.all_cpus - args.server_cpus or None
    common.set_server_python(args.server_python)
    framework = common.FRAMEWORKS[1]
    framework = dataclasses.replace(
        framework,
        extra_options=(
            *framework.extra_options, "--blitnoi.observability.metrics", "true",
        ),
    )  # fmt: skip
    common.require_release_build([framework])
    common.raise_open_file_limit()
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    results_dir = Path(
        os.environ.get(common.RESULTS_DIR_VARIABLE) or common.RESULTS_DIR
    )
    results_dir.mkdir(parents=True, exist_ok=True)
    out = args.out or results_dir / f"soak-{stamp}.csv"
    print(f"Rows go to {out}, every {args.interval} s", file=sys.stderr, flush=True)
    with tempfile.TemporaryDirectory() as directory:
        script = common.write_app(args.app, framework, Path(directory))
        rows, baseline, totals = soak(framework, script, args, Path(directory), out)
    summary = report(rows, baseline, args, totals)
    settings = {
        key: sorted(value) if isinstance(value, set) else value
        for key, value in vars(args).items()
        if key != "all_cpus"
    } | {"out": str(out), "framework": framework.name}
    record = settings | {
        "python": common.python_version(framework.interpreter),
        "summary": summary,
        "rows": rows,
    }
    print(f"\nRows in {out}\nResults saved to {common.save('soak', record)}")


if __name__ == "__main__":
    main()
