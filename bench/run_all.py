# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Runs the whole benchmark suite and writes its report.

Each benchmark runs as its own process, one after the other, and its
progress goes to the terminal. The run gets a directory of its own, named
after its date and commit, with:

- report.md and report.pdf: the conditions of the run, charts that compare
  the frameworks at a glance, and the tables of every benchmark;
- charts/: those charts, as SVG and PNG;
- data/: the JSON results of every benchmark;
- run.json: what the reports are made from, including the CPU that other
  processes used during each benchmark.

A full run goes to bench/reports/, which git keeps; a trial run, with
--quick, to bench/results/, which it ignores. bench/report.py makes the
charts and reports of a run again from its directory.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
from collections.abc import Generator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Self

import common
import psutil
import remote
import shaping

REPORTS_DIR = common.BENCH_DIR / "reports"
REPO_DIR = common.BENCH_DIR.parent
# The free-threaded interpreter the ramp-up test also serves Blitnoï with, as
# scripts/make-venv315t.sh makes it: CPython 3.15t. CPython 3.14t is set
# aside, as bench/README.md tells.
FREE_THREADED_PYTHON = REPO_DIR / ".venv315t" / "bin" / "python"
# The interpreter the ramp-up test also serves Blitnoï with, its JIT compiler
# on: CPython 3.14, which builds one in and leaves it off, as
# `UV_PROJECT_ENVIRONMENT=.venv314 uv sync --python 3.14` installs it.
JIT_PYTHON = REPO_DIR / ".venv314" / "bin" / "python"

# Users and interactions per user in the load test: fewer for the apps whose
# runs take longer, so that Streamlit finishes in reasonable time.
LOAD_PLAN = {
    "hello": ("1,10,50,100,250", 5),
    "report": ("1,10,50", 3),
    "compute": ("1,10,50", 3),
    "widgets": ("1,10,50,100", 5),
    "dataframe": ("1,10,50", 3),
    "charts": ("1,10,50", 3),
    "dashboard": ("1,10,50", 3),
    "elements": ("1,10,50", 3),
    "bigdata": ("1,10,50", 3),
}

# Users of the load test of deployed servers: a container serves fewer, and
# their interactions cross the Internet.
REMOTE_LOAD_USERS = "1,10,50"
# The app of the ramp-up test, bench_ramp.py's default.
RAMP_APP = "showcase"

# How long the machine is watched before the first benchmark.
IDLE_CHECK_SECONDS = 5.0
# Past these, other processes competed with a benchmark for the machine: in
# cores used on average over the benchmark, and during any few seconds of it.
# An idle desktop, with its browser, uses about 0.6 core.
DISTURBED_MEAN_CORES = 1.0
DISTURBED_PEAK_CORES = 4.0
# The libraries the apps use, whose versions change what the apps cost.
LIBRARIES = ("numpy", "pandas", "pyarrow", "altair", "plotly")


def plan(
    quick: bool,
    free_threaded: str | None = None,
    jit: str | None = None,
    remote: bool = False,
) -> list[list[str]]:
    """The benchmarks to run, with their arguments; `quick` for a trial run;
    with `free_threaded` and `jit`, the ramp-up test also serves Blitnoï with
    those interpreters, the second with its JIT compiler on; with `remote`,
    those that measure through the network only, against deployed servers."""
    if remote:
        return remote_plan(quick)
    ramp = ["--free-threaded", free_threaded] if free_threaded else []
    ramp += ["--jit", jit] if jit else []
    if quick:
        return [
            ["bench_import.py", "--runs", "3", "--server-runs", "1"],
            *(
                ["bench_page_load.py", "--app", app, "--runs", "1"]
                for app in common.app_names()
            ),
            *(
                ["bench_load.py", "--app", app, "--users", "1,5", "--reruns", "1"]
                for app in common.app_names()
            ),
            ["bench_sessions.py", "--sessions", "10,50", "--idle", "1"],
            ["bench_assets.py", "--connections", "1,4", "--duration", "1"],
            [
                "bench_ramp.py", "--users", "100", "--spawn-rate", "10",
                "--hold", "5", "--processes", "2", *ramp,
            ],
        ]  # fmt: skip
    return [
        ["bench_import.py"],
        *(["bench_page_load.py", "--app", app] for app in common.app_names()),
        *(
            ["bench_load.py", "--app", app, "--users", users, "--reruns", str(reruns)]
            for app, (users, reruns) in LOAD_PLAN.items()
        ),
        ["bench_sessions.py", "--sessions", "100,1000,2500,5000"],
        ["bench_assets.py"],
        ["bench_ramp.py", *ramp],
    ]


def remote_plan(quick: bool) -> list[list[str]]:
    """The benchmarks of deployed servers, app by app so that each switches
    apps once: page display, then interactions under load, then the ramp-up.
    Import and startup times, idle sessions and static files measure the
    server's process or this machine's network, which a deployment hides."""
    runs, users = ("1", "1,5") if quick else ("10", REMOTE_LOAD_USERS)
    steps = []
    for app in common.app_names():
        steps.append(["bench_page_load.py", "--app", app, "--runs", runs])
        if app in LOAD_PLAN or quick:
            steps.append(
                [
                    "bench_load.py",
                    "--app",
                    app,
                    "--users",
                    users,
                    "--reruns",
                    "1" if quick else str(LOAD_PLAN[app][1]),
                ]
            )
        if app == RAMP_APP:
            # Right after its app's, which the deployments then still serve.
            ramp = ["--users", "100", "--spawn-rate", "10", "--hold", "5"]
            steps.append(["bench_ramp.py", *(ramp if quick else [])])
    return steps


# The benchmarks a client near the deployments runs, when there is one.
NEAR_DEPLOYMENTS = ("bench_load.py", "bench_ramp.py")
BENCHMARK_MARK = "=== BENCHMARK\n"
RESULT_MARK = "=== RESULT "


def run(step: list[str], client: dict | None = None) -> tuple[str, float, int]:
    """Runs one benchmark; returns its tables, how long it took, and its
    exit code. With `client`, a load or ramp-up test runs in a one-off
    container of that Scalingo app instead (bench/scalingo/client.sh)."""
    start = time.perf_counter()
    if client and step[0] in NEAR_DEPLOYMENTS:
        completed = run_near_deployments(step, client)
    else:
        command = [sys.executable, str(common.BENCH_DIR / step[0]), *step[1:]]
        completed = subprocess.run(
            command, stdout=subprocess.PIPE, text=True, check=False
        )
    print(completed.stdout, flush=True)
    # Where the results went is in the run's directory, not in its report.
    output = "\n".join(
        line
        for line in completed.stdout.splitlines()
        if not line.startswith("Results saved to ")
    )
    return output, time.perf_counter() - start, completed.returncode


# What a terminal adds to a program's output: the CLI's spinner, drawn
# with backspaces, and escape sequences.
TERMINAL_NOISE = re.compile(r"(?:\x08.)+|\x1b\[[0-9;?]*[A-Za-z]")


def terminal_text(text: str) -> str:
    """What a program printed, from the terminal `script` gave it: without
    the spinner and escape sequences, with its lines ended once, which the
    terminal ends with two carriage returns, read as two line ends."""
    text = TERMINAL_NOISE.sub("", text).replace("\n\n", "\n")
    return "\n".join(
        line
        for line in text.splitlines()
        # This machine's shell, about its own libraries.
        if "no version information available" not in line
    )


def run_near_deployments(step: list[str], client: dict):
    """Runs `step` in a one-off container of the client app, once every
    deployment serves its app; keeps the JSON results it prints in the
    run's directory, and returns the rest as its output."""
    app = step[step.index("--app") + 1] if "--app" in step else RAMP_APP
    for framework in common.FRAMEWORKS:
        remote.serve(framework, app)
    # The command as one argument, which the CLI does not read options from;
    # in a terminal, which the CLI needs, that `script` gives it.
    scalingo = shlex.join(
        [
            "scalingo", "--app", client["scalingo"], "--region", client["region"],
            "run", "--silent", "--size", client["size"],
            shlex.join(["bash", "bench/scalingo/client.sh", *step]),
        ]
    )  # fmt: skip
    completed = subprocess.run(
        ["script", "-qec", scalingo, "/dev/null"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        text=True,
        check=False,
    )
    text = terminal_text(completed.stdout)
    # What the container and the CLI print before the benchmark starts.
    _, mark, after = text.partition(BENCHMARK_MARK)
    if mark:
        text = after
    else:
        # The terminal lost it once (2026-10-12): the report then holds the
        # container's banner, to remove from run.json by hand.
        print("Warning: no benchmark mark in the container's output", flush=True)
    output, *results = text.split(RESULT_MARK)
    data = Path(os.environ[common.RESULTS_DIR_VARIABLE])
    for result in results:
        name, _, content = result.partition("\n")
        (data / Path(name.strip()).name).write_text(
            content.strip() + "\n", encoding="utf-8"
        )
    if not results and not completed.returncode:
        completed.returncode = 1  # The container ran, but gave no result.
    completed.stdout = output
    return completed


# The conditions of the run.


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(REPO_DIR), *args], capture_output=True, text=True, check=True
    ).stdout


def git_state() -> dict:
    """The commit the run measures, and the changes the working tree has
    over it; empty outside a git checkout."""
    try:
        commit = _git("rev-parse", "HEAD").strip()
    except (OSError, subprocess.CalledProcessError):
        return {}
    return {
        "commit": commit,
        "short": _git("rev-parse", "--short", "HEAD").strip(),
        "branch": _git("rev-parse", "--abbrev-ref", "HEAD").strip(),
        "subject": _git("log", "-1", "--format=%s").strip(),
        "date": _git("log", "-1", "--format=%cI").strip(),
        # Changes to tracked files, which the commit does not describe.
        "changes": _git("status", "--porcelain", "--untracked-files=no").splitlines(),
    }


def conditions(
    free_threaded: str | None,
    jit: str | None = None,
    network: shaping.Profile | None = None,
    cpu_mhz: int | None = None,
) -> dict:
    """What else the results depend on, besides the machine and versions
    common.environment() describes."""
    libraries = {}
    for name in LIBRARIES:
        try:
            libraries[name] = version(name)
        except PackageNotFoundError:
            libraries[name] = "not installed"
    return {
        "cpu_governor": _cpu_governor(),
        "chrome": _chrome_version(),
        "libraries": libraries,
        "free_threaded": (
            {"python": free_threaded, "version": common.python_version(free_threaded)}
            if free_threaded
            else None
        ),
        "jit": (
            {"python": jit, "version": common.python_version(jit)} if jit else None
        ),
        # The build of the frontend Blitnoï served.
        "frontend": _frontend_build(),
        # Where the servers ran, when not on this machine's loopback as is.
        "network": network.label if network else None,
        "server_cpu_mhz": cpu_mhz,
        "remote": remote.describe() if common.remote() else None,
    }


def _frontend_build() -> dict:
    from blitnoi import cli  # noqa: PLC0415

    manifest = cli._frontend_dir() / "BUILD.json"
    try:
        build = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"source": "unknown"}
    return {
        "source": build.get("source", "unknown")[:16],
        "streamlit": build.get("streamlit"),
    }


def _cpu_governor() -> str:
    """The frequency governor of the cores, which changes how fast they
    answer a burst of work."""
    governors = set()
    for path in Path("/sys/devices/system/cpu").glob("cpu*/cpufreq/scaling_governor"):
        with contextlib.suppress(OSError):
            governors.add(path.read_text(encoding="utf-8").strip())
    return ", ".join(sorted(governors)) or "unknown"


def _chrome_version() -> str:
    import chrome  # noqa: PLC0415 (only for its version)

    try:
        binary = chrome.find_chrome()
        return subprocess.run(
            [binary, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout.strip()
    except (SystemExit, OSError, subprocess.SubprocessError):
        return "not found"


# Other processes, which compete with the benchmarks for the machine.


def _machine_busy_seconds() -> float:
    """The CPU time every core of the machine spent busy so far."""
    times = psutil.cpu_times()
    return sum(
        getattr(times, name, 0.0)
        for name in ("user", "nice", "system", "irq", "softirq", "steal")
    )


@dataclass
class _Window:
    """What other processes used while a benchmark ran."""

    seconds: float = 0.0
    other_seconds: float = 0.0
    machine_seconds: float = 0.0
    peak_cores: float = 0.0
    by_name: dict[str, float] = field(default_factory=dict)

    def add(self, elapsed: float, used: dict[str, float], machine: float) -> None:
        total = sum(used.values())
        self.seconds += elapsed
        self.other_seconds += total
        self.machine_seconds += machine
        self.peak_cores = max(self.peak_cores, total / elapsed)
        for name, seconds in used.items():
            self.by_name[name] = self.by_name.get(name, 0.0) + seconds

    def summary(self) -> dict:
        seconds = self.seconds or 1.0
        mean = self.other_seconds / seconds
        busiest = sorted(self.by_name.items(), key=lambda item: -item[1])[:5]
        return {
            "seconds": self.seconds,
            # In cores: 1.0 is one core busy all along.
            "mean_cores": mean,
            "peak_cores": self.peak_cores,
            "machine_mean_cores": self.machine_seconds / seconds,
            "busiest": [[name, used / seconds] for name, used in busiest],
            "disturbed": mean > DISTURBED_MEAN_CORES
            or self.peak_cores > DISTURBED_PEAK_CORES,
        }


class OtherProcesses:
    """Watches, from a thread of its own, the CPU that processes other than
    the benchmark's use: work that competes with the servers and the
    simulated users for the machine, and skews what they measure.

    It reads the CPU time of every process every few seconds. The
    benchmark's processes, this one and its descendants, do not count.
    """

    def __init__(self, interval: float = 2.0) -> None:
        self._interval = interval
        self._root = psutil.Process()
        self._sample_lock = threading.Lock()
        self._previous: dict[int, tuple[float, float]] = {}
        self._previous_time = time.monotonic()
        self._previous_wall = time.time()
        self._previous_machine = _machine_busy_seconds()
        self._window: _Window | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._watch, name="other-processes", daemon=True
        )
        # Where each process's CPU time starts from.
        self._sample()

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join()

    def _watch(self) -> None:
        while not self._stop.wait(self._interval):
            self._sample()

    def _ours(self) -> set[int]:
        try:
            children = self._root.children(recursive=True)
        except psutil.Error:
            children = []
        return {self._root.pid, *(child.pid for child in children)}

    def _sample(self) -> None:
        with self._sample_lock:
            ours = self._ours()
            wall = time.time()
            current: dict[int, tuple[float, float]] = {}
            used: dict[int, tuple[str, float]] = {}
            for process in psutil.process_iter(["name", "create_time", "cpu_times"]):
                info = process.info
                times, created = info["cpu_times"], info["create_time"]
                if times is None or created is None:
                    continue
                seconds = times.user + times.system
                current[process.pid] = (created, seconds)
                previous = self._previous.get(process.pid)
                if previous is not None and previous[0] == created:
                    delta = seconds - previous[1]
                elif created >= self._previous_wall:
                    # Started since the last sample: all of its time counts.
                    delta = seconds
                else:
                    continue
                if delta > 0:
                    used[process.pid] = (info["name"] or str(process.pid), delta)
            # Processes the benchmark started while this one was reading.
            ours |= self._ours()
            by_name: dict[str, float] = {}
            for pid, (name, delta) in used.items():
                if pid not in ours:
                    by_name[name] = by_name.get(name, 0.0) + delta
            now, machine = time.monotonic(), _machine_busy_seconds()
            elapsed = now - self._previous_time
            if self._window is not None and elapsed > 0:
                self._window.add(elapsed, by_name, machine - self._previous_machine)
            self._previous = current
            self._previous_time, self._previous_wall = now, wall
            self._previous_machine = machine

    @contextlib.contextmanager
    def watching(self) -> Generator[dict]:
        """Watches the block; yields a dict that gets the summary once the
        block ends."""
        summary: dict = {}
        self._sample()
        with self._sample_lock:
            self._window = _Window()
        try:
            yield summary
        finally:
            self._sample()
            with self._sample_lock:
                window, self._window = self._window, None
            summary.update(window.summary())


def describe_others(summary: dict) -> str:
    text = (
        f"other processes: {summary['mean_cores']:.2f} cores on average, "
        f"{summary['peak_cores']:.2f} at peak"
    )
    if summary["busiest"]:
        busiest = ", ".join(
            f"{name} {cores:.2f}" for name, cores in summary["busiest"][:3]
        )
        text += f" (busiest: {busiest})"
    return text


def where(args: argparse.Namespace) -> str:
    """Where the servers ran, for the run's directory: remote, net-30-100-20,
    cpus2-2000mhz, or nothing for this machine's loopback as is."""
    if args.remote:
        return "remote"
    parts = []
    if args.network:
        parts.append("net-" + args.network.key.replace(":", "-"))
    if args.server_cpus:
        cores = len(common.server_cpus() or ())
        parts.append(f"cpus{cores}" + (f"-{args.cpu_mhz}mhz" if args.cpu_mhz else ""))
    return "_".join(parts)


@contextlib.contextmanager
def shaped(args: argparse.Namespace) -> Generator[None]:
    """The network and the cores `args` ask for, while the block runs."""
    if not (args.network or args.cpu_mhz):
        yield
        return
    try:
        if args.network:
            shaping.set_network(args.network)
        if args.cpu_mhz:
            shaping.fix_cpus(common.server_cpus(), args.cpu_mhz)
        yield
    finally:
        shaping.undo()


def run_directory(started: datetime, git: dict, quick: bool, where: str = "") -> Path:
    """The directory of the run: bench/reports/2026-09-13T0611Z_e9adccf,
    with -dirty when the working tree had changes, then where the servers
    ran when not on this machine's loopback, or in bench/results/ for a
    trial run."""
    name = started.strftime("%Y-%m-%dT%H%MZ")
    if git:
        name += f"_{git['short']}" + ("-dirty" if git["changes"] else "")
    if where:
        name += f"_{where}"
    if quick:
        name += "_quick"
    return (common.RESULTS_DIR if quick else REPORTS_DIR) / name


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--quick", action="store_true", help="tiny parameters, to try the suite"
    )
    parser.add_argument(
        "--only",
        nargs="+",
        metavar="BENCH",
        help="run only these benchmarks, e.g. bench_load.py bench_assets.py",
    )
    parser.add_argument(
        "--free-threaded",
        metavar="PYTHON",
        help="free-threaded interpreter the ramp-up test also serves Blitnoï "
        f"with; {FREE_THREADED_PYTHON.relative_to(REPO_DIR)} when it exists",
    )
    parser.add_argument(
        "--no-free-threaded",
        action="store_true",
        help="leave the free-threaded interpreter out",
    )
    parser.add_argument(
        "--jit",
        metavar="PYTHON",
        help="interpreter the ramp-up test also serves Blitnoï with, its JIT "
        f"compiler on; {JIT_PYTHON.relative_to(REPO_DIR)} when it exists",
    )
    parser.add_argument(
        "--no-jit",
        action="store_true",
        help="leave the JIT interpreter out",
    )
    parser.add_argument(
        "--remote",
        metavar="JSON",
        help="measure deployed servers, as bench/remote.py describes, e.g. "
        "bench/scalingo/targets.json: page display, load and ramp-up only",
    )
    parser.add_argument(
        "--network",
        type=shaping.Profile.parse,
        metavar="RTT_MS[:DOWN[:UP]]",
        help="serve on 127.0.0.2 through that network, which bench/shape.sh "
        "sets; e.g. 30:100:20",
    )
    parser.add_argument(
        "--server-cpus",
        help="run the servers on these cores only, as 16,17: a smaller machine",
    )
    parser.add_argument(
        "--cpu-mhz", type=int, help="fix the servers' cores at this frequency"
    )
    args = parser.parse_args()
    if args.cpu_mhz and not args.server_cpus:
        parser.error("--cpu-mhz needs --server-cpus")
    if args.remote and (args.network or args.server_cpus):
        parser.error("--remote measures deployed servers: no --network or cores")
    if args.remote:
        os.environ[common.REMOTE_VARIABLE] = os.path.abspath(args.remote)
        # The deployments serve the frameworks they serve, on their Python.
        args.no_free_threaded = args.no_jit = True
    if args.network:
        os.environ[common.ADDRESS_VARIABLE] = shaping.SHAPED_ADDRESS
    if args.server_cpus:
        os.environ[common.SERVER_CPUS_VARIABLE] = args.server_cpus
        shaping.keep_clients_off(common.server_cpus())
    free_threaded = args.free_threaded
    if free_threaded is None and FREE_THREADED_PYTHON.exists():
        # Relative to where the suite runs, as its commands and report show it.
        free_threaded = os.path.relpath(FREE_THREADED_PYTHON)
    if args.no_free_threaded:
        free_threaded = None
    jit = args.jit
    if jit is None and JIT_PYTHON.exists():
        jit = os.path.relpath(JIT_PYTHON)
    if args.no_jit:
        jit = None
    frameworks = [common.free_threaded(free_threaded)] if free_threaded else []
    frameworks += [common.jit(jit)] if jit else []
    if not args.remote:
        common.require_release_build(frameworks)

    steps = [
        s
        for s in plan(args.quick, free_threaded, jit, bool(args.remote))
        if not args.only or s[0] in args.only
    ]
    started = datetime.now(UTC)
    git = git_state()
    directory = run_directory(started, git, args.quick, where(args))
    data = directory / "data"
    data.mkdir(parents=True)
    os.environ[common.RESULTS_DIR_VARIABLE] = str(data)
    if git.get("changes"):
        print(
            f"Warning: the working tree has uncommitted changes over {git['short']}; "
            "the report says so."
        )
    run_record = {
        "command": shlex.join(["python", "bench/run_all.py", *sys.argv[1:]]),
        "quick": args.quick,
        "started": started.isoformat(timespec="seconds"),
        "git": git,
        "environment": common.environment(),
        "conditions": conditions(free_threaded, jit, args.network, args.cpu_mhz),
        "servers": common.server_settings([*common.FRAMEWORKS, *frameworks]),
        "disturbed_past": {
            "mean_cores": DISTURBED_MEAN_CORES,
            "peak_cores": DISTURBED_PEAK_CORES,
        },
        "steps": [],
    }

    failed = None
    start = time.perf_counter()
    client = remote.client() if args.remote else None
    if client:
        print(
            f"Load and ramp-up tests run near the deployments, in one-off "
            f"{client['size']} containers of {client['scalingo']}."
        )
    run_record["conditions"]["client"] = client
    with shaped(args), OtherProcesses() as others:
        with others.watching() as idle:
            time.sleep(IDLE_CHECK_SECONDS)
        run_record["before"] = idle
        print(f"Before the run, {describe_others(idle)}.", flush=True)
        if idle["disturbed"]:
            print("Warning: the machine is not idle; the report says so.")
        for step in steps:
            command = shlex.join(["python", f"bench/{step[0]}", *step[1:]])
            print(f"\n$ {command}", flush=True)
            with others.watching() as load:
                output, seconds, code = run(step, client)
            print(f"{seconds:,.0f} s, {describe_others(load)}.", flush=True)
            if load["disturbed"]:
                print("Warning: other processes competed with this benchmark.")
            run_record["steps"].append(
                {
                    "bench": step[0],
                    "command": command,
                    "seconds": seconds,
                    "exit_code": code,
                    "others": load,
                    "output": output,
                }
            )
            if code:
                failed = f"bench/{step[0]} failed with code {code}"
                break

    run_record["finished"] = datetime.now(UTC).isoformat(timespec="seconds")
    run_record["seconds"] = time.perf_counter() - start
    run_record["failed"] = failed
    (directory / "run.json").write_text(
        json.dumps(run_record, indent=2) + "\n", encoding="utf-8"
    )

    import report  # noqa: PLC0415 (Matplotlib and ReportLab, once measures are done)

    report.build(directory)
    print(f"\nReport saved to {directory}")
    if failed:
        raise SystemExit(failed)


if __name__ == "__main__":
    main()
