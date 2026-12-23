# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Shared helpers for the Streamlit/blitnoi benchmarks."""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import platform
import resource
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import AsyncGenerator, Generator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

import psutil

BENCH_DIR = Path(__file__).resolve().parent
APPS_DIR = BENCH_DIR / "apps"
RESULTS_DIR = BENCH_DIR / "results"
# Where the benchmarks save their results instead of RESULTS_DIR: the run's
# directory, which bench/run_all.py sets for the benchmarks it runs.
RESULTS_DIR_VARIABLE = "BLITNOI_BENCH_RESULTS_DIR"
# Where the servers listen and the clients reach them: 127.0.0.1 unless
# this names another loopback address, such as 127.0.0.2, whose traffic
# alone bench/shape.sh slows down to a network's.
ADDRESS_VARIABLE = "BLITNOI_BENCH_ADDRESS"
# The cores the servers run on, as 16,17 or 16-19: every core by default.
# A few slow cores, at a frequency bench/shape.sh fixes, make a small machine.
SERVER_CPUS_VARIABLE = "BLITNOI_BENCH_SERVER_CPUS"
# The JSON file of servers deployed elsewhere, which the benchmarks reach
# over a real network instead of starting their own (bench/remote.py).
REMOTE_VARIABLE = "BLITNOI_BENCH_REMOTE"

# The interpreter that runs the servers: this one, unless a benchmark is told
# another with --server-python, such as a free-threaded build. The clients
# stay on this one, so that only the servers change.
SERVER_PYTHON = sys.executable
# What --server-jit adds to the environment of those servers; a framework
# that names its own interpreter carries its own variables instead.
SERVER_ENV: dict[str, str] = {}

# What turns on the JIT compiler CPython 3.14 introduced, which its builds
# ship but leave off; an interpreter built without one ignores it.
JIT_ENV = (("PYTHON_JIT", "1"),)

# Every app is written for Streamlit; Blitnoï runs it with only this line changed.
STREAMLIT_IMPORT = "import streamlit as st"
# Text of the last element of every app: the page is displayed once it shows.
SENTINEL = "bench:done"


@dataclass(frozen=True)
class Framework:
    """A framework as a benchmark measures it: its package, served by an
    interpreter; its name tells it apart, as in blitnoi-3.15t."""

    name: str
    # Options that keep the comparison fair, on top of the shared ones.
    extra_options: tuple[str, ...] = ()
    # The package the server runs and the app imports: the name's by default.
    module: str = ""
    # The interpreter of its server: SERVER_PYTHON by default.
    python: str | None = None
    # Variables its server runs with, on top of this process's: JIT_ENV, say.
    env: tuple[tuple[str, str], ...] = ()

    @property
    def package(self) -> str:
        return self.module or self.name

    @property
    def protocol(self) -> str:
        """The protocol its browser speaks, which the simulated users of
        protocol.py speak as the frontend does: Blitnoï's session protocol
        (docs/specs/session_protocol.md) for Blitnoï, Streamlit's for
        Streamlit."""
        return "session" if self.package == "blitnoi" else "streamlit"

    @property
    def interpreter(self) -> str:
        return self.python or SERVER_PYTHON

    @property
    def environ(self) -> dict[str, str]:
        """The environment of its server: this process's, plus SERVER_ENV
        when it runs the servers' interpreter, plus its own."""
        return os.environ | ({} if self.python else SERVER_ENV) | dict(self.env)

    def server_command(self, script: Path, port: int | str) -> list[str]:
        return [
            self.interpreter,
            "-m",
            self.package,
            "run",
            str(script),
            "--server.address",
            server_address(),
            "--server.port",
            str(port),
            *SERVER_OPTIONS,
            *self.extra_options,
        ]


# Options every server runs with, whatever its framework, so that both run
# alike. Everything else keeps its default, which is the same for both:
# Blitnoï's options are Streamlit's, with Streamlit's defaults (see
# server_settings()), but for two that change what goes on the wire
# (docs/compatibility.md): the browser keeps elements from 1,000 bytes
# instead of 10,000, and the WebSocket is compressed for the browsers that
# are not on the server's own machine, so not on the loopback these
# benchmarks use by default.
SERVER_OPTIONS = (
    # No browser opened at startup. The default opens one when the machine
    # has a display, in Blitnoï as in Streamlit: a page that would connect to
    # the server and run the app while it is measured.
    "--server.headless",
    "true",
    # No usage statistics, which Blitnoï never sends.
    "--browser.gatherUsageStats",
    "false",
    # No file watching, which serves development: it polls the sources, and
    # checks the modules the script imported after each run.
    "--server.fileWatcherType",
    "none",
)

# Streamlit, the reference, and Blitnoï, whose browser speaks its session
# protocol (docs/session-protocol.md).
FRAMEWORKS = (Framework("streamlit"), Framework("blitnoi"))


# Streamlit with TCP_NODELAY on, a control: Streamlit 1.68 leaves Nagle's
# algorithm on (bench/controls/nodelay/sitecustomize.py), which costs it
# 40 ms whenever a client's request follows an answer closely. Next to
# Streamlit as it ships, it tells that one defect, which one line upstream
# would fix, from what the framework costs. The benchmarks add it with
# --control.
NODELAY = Framework(
    "streamlit-nodelay",
    module="streamlit",
    env=(
        (
            "PYTHONPATH",
            os.pathsep.join(
                path
                for path in (
                    str(BENCH_DIR / "controls" / "nodelay"),
                    os.environ.get("PYTHONPATH"),
                )
                if path
            ),
        ),
    ),
)

VARIANTS = (NODELAY,)


def add_variant_arguments(parser) -> None:
    """The arguments that add variants to a benchmark's frameworks:
    --control, and --only to run a single one."""
    parser.add_argument(
        "--control",
        action="store_true",
        help="also serve Streamlit with TCP_NODELAY on, as streamlit-nodelay: "
        "what Streamlit does once that one defect is set aside",
    )
    parser.add_argument(
        "--only",
        choices=[f.name for f in (*FRAMEWORKS, *VARIANTS)],
        help="run a single framework, e.g. while working on it",
    )


def frameworks_of(args) -> list[Framework]:
    """The frameworks `args` ask for: Streamlit and Blitnoï, the control
    with --control, one of them with --only."""
    frameworks = list(FRAMEWORKS)
    only = getattr(args, "only", None)
    if getattr(args, "control", False) or only == NODELAY.name:
        frameworks.insert(1, NODELAY)
    return [f for f in frameworks if only in (None, f.name)]


def comparisons(results: dict[str, list[dict]]):
    """The pairs a benchmark compares: every other framework against
    Streamlit, as (name, streamlit levels, its levels)."""
    reference = results.get("streamlit")
    if reference is None:
        return []
    return [
        (name, reference, levels)
        for name, levels in results.items()
        if name != "streamlit" and len(levels) == len(reference)
    ]


def served_by(python: str, *, jit: bool = False) -> Framework:
    """Blitnoï served by the interpreter at `python`, named after its version,
    as in blitnoi-3.15t; with `jit`, that interpreter runs with its JIT
    compiler on, and its name says so, as in blitnoi-3.14+JIT."""
    version = python_version(python)
    short = ".".join(version.removesuffix("t").split(".")[:2])
    if version.endswith("t"):
        short += "t"
    return Framework(
        f"blitnoi-{short}{'+JIT' if jit else ''}",
        module="blitnoi",
        python=python,
        env=JIT_ENV if jit else (),
    )


def free_threaded(python: str) -> Framework:
    """Blitnoï served by the free-threaded interpreter at `python`, without
    the interpreter lock, named after its version, as in blitnoi-3.15t."""
    version = python_version(python)
    if not version.endswith("t"):
        raise SystemExit(f"{python} is not a free-threaded interpreter: {version}")
    return served_by(python)


def streamlit_free_threaded(python: str) -> Framework:
    """Streamlit served by the free-threaded interpreter at `python`, an
    environment of its own with Streamlit installed, named after its
    version, as in streamlit-3.15t."""
    version = python_version(python)
    if not version.endswith("t"):
        raise SystemExit(f"{python} is not a free-threaded interpreter: {version}")
    short = ".".join(version.removesuffix("t").split(".")[:2]) + "t"
    return Framework(f"streamlit-{short}", module="streamlit", python=python)


def jit(python: str) -> Framework:
    """Blitnoï served by the interpreter at `python` with its JIT compiler on,
    as in blitnoi-3.14+JIT: CPython 3.14 and later build one in, off."""
    require_jit(python)
    return served_by(python, jit=True)


def server_settings(frameworks: Sequence[Framework] = FRAMEWORKS) -> dict:
    """How the servers of `frameworks` are configured, and what could set
    them apart besides the options they are given: config files, variables
    of the environment, and defaults taken from another Streamlit."""
    from blitnoi import _config_options  # noqa: PLC0415

    # Blitnoï's options are generated from a Streamlit's, which its module
    # names: "Streamlit 1.69.0's configuration options."
    mirrored = (_config_options.__doc__ or "").split()[1].removesuffix("'s")
    # Both read the same files, later ones winning: the user's, those of the
    # directory the server runs in, and those next to the script, which the
    # benchmarks write in a fresh temporary directory.
    config_files = [
        str(path)
        for path in (
            Path.home() / ".streamlit" / "config.toml",
            Path.cwd() / ".streamlit" / "config.toml",
        )
        if path.exists()
    ]
    variables = sorted(
        name
        for name in os.environ
        if name.startswith(("STREAMLIT_", "BLITNOI_")) and name != RESULTS_DIR_VARIABLE
    )
    return {
        "options": [
            f"{option} {value}"
            for option, value in zip(
                SERVER_OPTIONS[::2], SERVER_OPTIONS[1::2], strict=True
            )
        ],
        "defaults": {"streamlit": version("streamlit"), "blitnoi": mirrored},
        "config_files": config_files,
        "variables": variables,
        "frameworks": [
            {
                "name": f.name,
                "command": " ".join(
                    [
                        os.path.relpath(f.interpreter),
                        *f.server_command(Path("APP.py"), "PORT")[1:],
                    ]
                ),
                "environment": [
                    f"{k}={v}"
                    for k, v in (({} if f.python else SERVER_ENV) | dict(f.env)).items()
                ],
            }
            for f in frameworks
        ],
    }


def alternate(items: Sequence, run: int) -> list:
    """Alternates the order from one run to the next, so neither always goes first."""
    return list(items) if run % 2 == 0 else list(reversed(items))


def app_names() -> list[str]:
    return sorted(path.stem for path in APPS_DIR.glob("*.py"))


def write_app(app: str, framework: Framework, directory: Path) -> Path:
    """Writes `app` for `framework`: the Streamlit source, with the import changed."""
    source = (APPS_DIR / f"{app}.py").read_text(encoding="utf-8")
    if STREAMLIT_IMPORT not in source or SENTINEL not in source:
        raise SystemExit(f"{app}.py needs `{STREAMLIT_IMPORT}` and a last `{SENTINEL}`")
    script = directory / framework.name / f"{app}.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(
        source.replace(STREAMLIT_IMPORT, f"import {framework.package} as st", 1),
        encoding="utf-8",
    )
    return script


def server_address() -> str:
    return os.environ.get(ADDRESS_VARIABLE) or "127.0.0.1"


def server_cpus() -> set[int] | None:
    """The cores SERVER_CPUS_VARIABLE gives the servers; None for all."""
    text = os.environ.get(SERVER_CPUS_VARIABLE, "").strip()
    if not text:
        return None
    cpus: set[int] = set()
    for part in text.split(","):
        first, _, last = part.partition("-")
        cpus.update(range(int(first), int(last or first) + 1))
    return cpus


def remote() -> bool:
    """Whether the benchmarks reach deployed servers (bench/remote.py)."""
    return bool(os.environ.get(REMOTE_VARIABLE))


@dataclass
class Server:
    framework: Framework
    # None for a server deployed elsewhere, whose process is out of reach.
    process: subprocess.Popen | None
    # Where the app is, without a final slash: http://127.0.0.1:8501, or
    # https://host/hello for a deployed server serving it under /hello.
    url: str
    # From launch until the health endpoint answers; None when deployed.
    startup_seconds: float | None

    @property
    def stream_url(self) -> str:
        """The WebSocket of the protocol the framework's browser speaks."""
        base = "ws" + self.url.removeprefix("http")
        if self.framework.protocol == "session":
            return f"{base}/_blitnoi/session"
        return f"{base}/_stcore/stream"


def monitor_of(server: Server) -> ProcessMonitor | None:
    """What reads the memory and CPU of `server`; None when it is deployed."""
    return ProcessMonitor(server.process.pid) if server.process else None


def _pin(cpus: set[int]):
    def pin() -> None:
        os.sched_setaffinity(0, cpus)

    return pin


@contextlib.contextmanager
def run_server(
    framework: Framework, script: Path, timeout: float = 60, cwd: Path | None = None
) -> Generator[Server]:
    """Serves `script` with `framework`: a server of its own, or the
    deployed one, switched to the app of that name (bench/remote.py). With
    `cwd`, the server runs from there, as an app with files of its own and
    a .streamlit/config.toml expects."""
    if remote():
        import remote as deployed  # noqa: PLC0415

        yield deployed.serve(framework, script.stem)
        return
    cpus = server_cpus()
    # A server that does not start is started once more, on another port:
    # twice in long runs one stayed silent for its whole minute, between
    # two apps, and took the run down with it.
    for attempt in (1, 2):
        port = free_port()
        with tempfile.TemporaryFile() as log:
            started = time.perf_counter()
            # pylint: disable-next=subprocess-popen-preexec-fn
            process = subprocess.Popen(
                framework.server_command(script, port),
                env=framework.environ,
                stdout=log,
                stderr=subprocess.STDOUT,
                cwd=cwd,
                preexec_fn=_pin(cpus) if cpus else None,  # noqa: PLW1509
            )
            try:
                failure = _wait_until_healthy(port, process, log, timeout)
                if failure is None:
                    yield Server(
                        framework,
                        process,
                        f"http://{server_address()}:{port}",
                        time.perf_counter() - started,
                    )
                    return
            finally:
                _stop(process)
        if attempt == 2:
            raise SystemExit(failure)
        print(f"{failure}\nstarting it again", file=sys.stderr, flush=True)


def _stop(process: subprocess.Popen) -> None:
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _wait_until_healthy(
    port: int, process: subprocess.Popen, log, timeout: float
) -> str | None:
    """None once the server answers; otherwise why it did not."""
    url = f"http://{server_address()}:{port}/_stcore/health"
    start = time.monotonic()
    while True:
        try:
            with urllib.request.urlopen(url, timeout=1) as response:
                if response.status == 200:
                    return None
        except OSError as error:
            last = error
        else:
            last = None
        code = process.poll()
        if code is not None or time.monotonic() > start + timeout:
            log.seek(0)
            output = log.read().decode(errors="replace")[-2000:]
            how = (
                f"exited with {code}"
                if code is not None
                else f"silent for {time.monotonic() - start:.0f} s"
            )
            return (
                f"{' '.join(process.args[2:4])} did not start on port {port} "
                f"({how}; last health check: {last!r}):\n{output}"
            )
        time.sleep(0.01)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def raise_open_file_limit() -> None:
    """Lets many simulated users connect. Servers started afterwards inherit it."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    target = 65536 if hard == resource.RLIM_INFINITY else hard
    if soft < target:
        resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))


def set_server_python(path: str | None, jit: bool = False) -> None:
    """Runs the servers with the interpreter at `path`, if given, and with
    its JIT compiler on when `jit`; the clients keep this interpreter."""
    global SERVER_PYTHON  # noqa: PLW0603
    if path:
        SERVER_PYTHON = path
    if jit:
        require_jit(SERVER_PYTHON)
        SERVER_ENV.update(JIT_ENV)


def require_release_build(frameworks: Sequence[Framework] = ()) -> None:
    """Stops unless Blitnoï is a release build for every interpreter that
    serves it: the servers', and those of `frameworks`."""
    if remote():
        return  # Deployed: bench/scalingo/deploy.py builds it for release.
    pythons = {SERVER_PYTHON} | {
        f.interpreter for f in frameworks if f.package == "blitnoi"
    }
    probe = (
        "from blitnoi import _blitnoi; print(_blitnoi.DEBUG_BUILD); "
        "print(_blitnoi.__file__)"
    )
    sources = rust_sources_changed()
    for python in sorted(pythons):
        if python == sys.executable:
            from blitnoi import _blitnoi

            debug, extension = _blitnoi.DEBUG_BUILD, _blitnoi.__file__
        else:
            output = subprocess.run(
                [python, "-c", probe], capture_output=True, text=True, check=True
            ).stdout.split("\n")
            debug, extension = output[0].strip() == "True", output[1].strip()
        if debug:
            raise SystemExit(
                f"Blitnoï is a debug build for {python}, which would misrepresent "
                "it: rebuild it with `uv sync --reinstall-package blitnoi`."
            )
        # An editable install keeps the extension it was built with, which
        # the Python sources outgrow: on 2026-11-20 the 3.15t one was two
        # weeks old, and its server could no longer show a page.
        if sources and Path(extension).stat().st_mtime < sources:
            raise SystemExit(
                f"Blitnoï's extension for {python} is older than crates/: "
                "rebuild it, e.g. `env -u CONDA_PREFIX VIRTUAL_ENV=<its venv> "
                ".venv/bin/maturin develop --release --skip-install`."
            )


def rust_sources_changed() -> float | None:
    """When the Rust sources of a checkout last changed; None out of one."""
    crates = BENCH_DIR.parent / "crates"
    if not crates.is_dir():
        return None
    return max(
        (path.stat().st_mtime for path in crates.rglob("*.rs")),
        default=None,
    )


class ProcessMonitor:
    """Memory and CPU use of a server process and its children."""

    def __init__(self, pid: int) -> None:
        self.process = psutil.Process(pid)

    def _tree(self) -> list[psutil.Process]:
        return [self.process, *self.process.children(recursive=True)]

    def rss(self) -> int:
        return sum(p.memory_info().rss for p in self._tree())

    def cpu_seconds(self) -> float:
        return sum(p.cpu_times().user + p.cpu_times().system for p in self._tree())

    @contextlib.asynccontextmanager
    async def peak_rss(self, interval: float = 0.05) -> AsyncGenerator[list[int]]:
        """Samples memory while the block runs; yields a one-item list with the peak."""
        peak = [self.rss()]

        async def sample() -> None:
            while True:
                peak[0] = max(peak[0], self.rss())
                await asyncio.sleep(interval)

        task = asyncio.create_task(sample())
        try:
            yield peak
        finally:
            task.cancel()
            peak[0] = max(peak[0], self.rss())


def summarize(values: Sequence[float]) -> dict[str, float]:
    if not values:
        return {"n": 0}
    ordered = sorted(values)
    return {
        "n": len(ordered),
        "min": ordered[0],
        "median": statistics.median(ordered),
        "p95": ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)],
        "max": ordered[-1],
        "mean": statistics.fmean(ordered),
    }


def ms(seconds: float) -> str:
    return f"{seconds * 1000:,.1f} ms"


def mb(size: float) -> str:
    return f"{size / 2**20:,.1f} MB"


def kb(size: float) -> str:
    return f"{size / 2**10:,.1f} KiB"


_WORSE = {"faster": "slower", "smaller": "larger", "more": "fewer"}


def times(reference: float, value: float, better: str) -> str:
    """How many times `value` improves on `reference`: "×3.2 faster", or
    "×1.5 slower" when it is worse."""
    # Nothing to compare: no value, or a value that cannot be one.
    if not reference or not value or reference < 0 or value < 0:
        return "–"
    ratio = reference / value
    if ratio < 1:
        return f"×{1 / ratio:,.1f} {_WORSE[better]}"
    return f"×{ratio:,.1f} {better}"


def print_table(title: str, headers: Sequence[str], rows: Sequence[Sequence]) -> None:
    print(f"\n### {title}\n")
    print("| " + " | ".join(headers) + " |")
    print("|" + "|".join("---" for _ in headers) + "|")
    for row in rows:
        print("| " + " | ".join(str(cell) for cell in row) + " |")


def environment() -> dict:
    return {
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "cpu": _cpu_model(),
        "cpus": os.cpu_count(),
        "memory_bytes": psutil.virtual_memory().total,
        # Over 1, 5 and 15 minutes: other work on the machine skews the results.
        "load_average": os.getloadavg(),
        "streamlit": version("streamlit"),
        "blitnoi": version("blitnoi"),
        "server_python": python_version(SERVER_PYTHON),
        # Whether the servers on that interpreter really run with the JIT on,
        # asked of the interpreter itself rather than assumed from JIT_ENV.
        "server_jit": jit_enabled(SERVER_PYTHON, SERVER_ENV),
        "server_address": server_address(),
        "server_cpus": sorted(server_cpus() or []) or None,
        "remote": os.environ.get(REMOTE_VARIABLE) or None,
    }


def python_version(python: str) -> str:
    """The version of the interpreter at `python`, with `t` for a
    free-threaded one, as in `3.15.0t`."""
    probe = (
        "import platform, sys; gil = getattr(sys, '_is_gil_enabled', lambda: True)();"
        "print(platform.python_version() + ('' if gil else 't'))"
    )
    return subprocess.run(
        [python, "-c", probe], capture_output=True, text=True, check=True
    ).stdout.strip()


def jit_state(python: str, env: dict[str, str] | None = None) -> tuple[bool, bool]:
    """Whether the interpreter at `python`, run with `env` on top of this
    process's, has a JIT compiler built in and whether it is on."""
    probe = (
        "import sys; jit = getattr(sys, '_jit', None);"
        "print(bool(jit and jit.is_available()), bool(jit and jit.is_enabled()))"
    )
    output = subprocess.run(
        [python, "-c", probe],
        env=os.environ | (env or {}),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    return output[0] == "True", output[1] == "True"


def jit_enabled(python: str, env: dict[str, str] | None = None) -> bool:
    return jit_state(python, env)[1]


def require_jit(python: str) -> None:
    """Stops unless the interpreter at `python` has a JIT compiler to turn
    on: CPython builds it in from 3.14, and free-threaded builds do not."""
    if not jit_state(python)[0]:
        raise SystemExit(
            f"{python} has no JIT compiler to turn on (CPython "
            f"{python_version(python)}); CPython builds one in from 3.14, "
            "except in its free-threaded builds."
        )


def _cpu_model() -> str:
    with contextlib.suppress(OSError):
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("model name"):
                return line.partition(":")[2].strip()
    return platform.processor()


def save(bench: str, results: dict) -> Path:
    directory = Path(os.environ.get(RESULTS_DIR_VARIABLE) or RESULTS_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = directory / f"{bench}-{stamp}.json"
    record = {"bench": bench, "environment": environment(), **results}
    path.write_text(json.dumps(record, indent=2), encoding="utf-8")
    return path


class Budget:
    """The minutes a benchmark may take. Past them it starts nothing new:
    what it would have measured next is named in `skipped`, and what it
    did measure is saved as usual. What runs when the time is up finishes,
    so a run ends at most one unit of work late."""

    def __init__(self, minutes: float | None) -> None:
        self.minutes = minutes
        self.start = time.monotonic()
        self.skipped: list[str] = []

    def spent(self, what: str) -> bool:
        """Whether the time is up, in which case `what` is left out."""
        if self.minutes is None or self.elapsed() < self.minutes * 60:
            return False
        self.skipped.append(what)
        print(f"Out of time: {what} left out", file=sys.stderr, flush=True)
        return True

    def elapsed(self) -> float:
        return time.monotonic() - self.start


def add_budget_argument(parser) -> None:
    parser.add_argument(
        "--budget",
        type=float,
        help="minutes the benchmark may take; past them it starts nothing "
        "new and saves what it measured",
    )
