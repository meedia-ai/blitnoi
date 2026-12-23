# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Where a rerun's time goes: the CPU each framework's server spends per
rerun, and, for Blitnoï, the share of its script's time in the app, in
Blitnoï's Python, in Blitnoï's Rust and in each library, sampled with py-spy.

    uv run --group bench python bench/profile_reruns.py --app dashboard
    uv run --group bench python bench/profile_reruns.py \\
        --script compat/work/apps/demo-seattle-weather/streamlit_app.py

An app of bench/apps/ runs as the other benchmarks run it. Any other
Streamlit script runs unchanged, from --cwd, its own directory by default,
with `streamlit` imported as Blitnoï (compat/as_streamlit.py). Each server
reruns the app without changing its widgets, as the Rerun menu does: first
--reruns times to time them, then, for Blitnoï, --profile-reruns times under
py-spy, which slows it, with native frames, which show Blitnoï's Rust.

A sample counts for the innermost frame that is the app's, Blitnoï's Python,
Blitnoï's Rust or a library's; the standard library and other native code
count for their caller. It also counts for who asked for it: the app, with
the libraries its own code calls, or the Blitnoï command the app called, with
all that the command calls, down to its step, the innermost of Blitnoï's
functions. Only the script's runs are sampled; the CPU time of the server's
other threads is in the first table.
"""

from __future__ import annotations

import argparse
import asyncio
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import common
import protocol
import psutil

AS_STREAMLIT = common.BENCH_DIR.parent / "compat" / "as_streamlit.py"
WARM_UP = 3
# Fewer samples than this make the shares rough.
ENOUGH_SAMPLES = 300
FRAME = re.compile(r"^(?P<name>.*) \((?P<file>[^()]*?)(?::\d+)?\)$")
# The frame under which Blitnoï runs the script.
SCRIPT_RUN = "run_script (blitnoi/_runner.py"


def server_command(
    framework: common.Framework, script: Path, port: int, unchanged: bool
) -> list[str]:
    """The framework's command; an unchanged script imports `streamlit`,
    which Blitnoï serves through compat/as_streamlit.py."""
    command = framework.server_command(script, port)
    if unchanged and framework.package == "blitnoi":
        command[1:3] = [str(AS_STREAMLIT)]
    return command


def start(command: list[str], cwd: Path, port: int, log) -> subprocess.Popen:
    process = subprocess.Popen(command, cwd=cwd, stdout=log, stderr=subprocess.STDOUT)
    deadline = time.monotonic() + 90
    while True:
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/_stcore/health", timeout=1
            ):
                return process
        except OSError:
            if process.poll() is not None or time.monotonic() > deadline:
                log.seek(0)
                output = log.read().decode(errors="replace")[-2000:]
                raise SystemExit(f"The server did not start:\n{output}") from None
            time.sleep(0.05)


async def reruns(
    framework: common.Framework,
    port: int,
    count: int,
    server: psutil.Process | None = None,
) -> tuple[list[float], float]:
    """The latencies of `count` reruns after the first run and a warm-up,
    and the CPU time the server spent on them, in the protocol of the
    framework's frontend."""
    url = f"http://127.0.0.1:{port}"
    user = await protocol.open_app(common.Server(framework, None, url, None), 60)
    try:
        for _ in range(WARM_UP):
            await user.transport.run([], 60)
        before = common.ProcessMonitor(server.pid).cpu_seconds() if server else 0
        latencies = [await user.transport.run([], 60) for _ in range(count)]
        after = common.ProcessMonitor(server.pid).cpu_seconds() if server else 0
    finally:
        await user.close()
    return latencies, after - before


def time_reruns(framework, script, cwd, unchanged, count) -> dict:
    port = common.free_port()
    with tempfile.TemporaryFile() as log:
        process = start(
            server_command(framework, script, port, unchanged), cwd, port, log
        )
        try:
            latencies, cpu = asyncio.run(
                reruns(framework, port, count, psutil.Process(process.pid))
            )
        finally:
            process.terminate()
            process.wait(30)
    return {"latency": common.summarize(latencies), "cpu_per_rerun": cpu / count}


def profile(framework, script, cwd, unchanged, args, raw: Path) -> None:
    """Reruns the app under py-spy, which writes its samples to `raw`."""
    py_spy = shutil.which(
        "py-spy", path=str(Path(sys.executable).parent)
    ) or shutil.which("py-spy")
    if py_spy is None:
        raise SystemExit("py-spy is missing: uv sync --group bench")
    port = common.free_port()
    command = [
        py_spy, "record", "--rate", str(args.rate), "--format", "raw", "--native",
        "--output", str(raw), "--", *server_command(framework, script, port, unchanged),
    ]  # fmt: skip
    with tempfile.TemporaryFile() as log:
        process = start(command, cwd, port, log)
        try:
            asyncio.run(reruns(framework, port, args.profile_reruns))
        finally:
            # py-spy writes its samples once the server it started exits.
            for child in psutil.Process(process.pid).children():
                child.send_signal(signal.SIGINT)
            process.wait(60)


def category(file: str, app_root: Path) -> str | None:
    """What a frame's file belongs to; None for what counts for its caller."""
    if "_blitnoi" in file and ".so" in file:
        return "Blitnoï Rust"
    if not file.endswith(".py") or file.startswith(("<", "/")):
        return None
    if file == AS_STREAMLIT.name:
        return None  # The launcher.
    top = file.split("/", maxsplit=1)[0]
    if top.startswith("python3") or top.removesuffix(".py") in sys.stdlib_module_names:
        return None
    if (app_root / file).exists():
        return "app"
    if top == "blitnoi":
        return "Blitnoï Python"
    if top.startswith("_"):
        return None
    return "library: " + top.removesuffix(".py")


@dataclass
class Samples:
    """The samples of the script's runs, counted by what they are in, by
    who asked for them, and by Blitnoï's frames, commands and steps."""

    total: int = 0
    categories: Counter = field(default_factory=Counter)
    owners: Counter = field(default_factory=Counter)
    frames: Counter = field(default_factory=Counter)
    commands: Counter = field(default_factory=Counter)
    steps: Counter = field(default_factory=Counter)


def attribute(raw: Path, app_root: Path) -> Samples:
    samples = Samples()
    for line in raw.read_text(encoding="utf-8").splitlines():
        stack, _, text = line.rpartition(" ")
        stack_frames = stack.split(";")
        if not any(frame.startswith(SCRIPT_RUN) for frame in stack_frames):
            continue
        count = int(text)
        samples.total += count
        parsed = [
            (match["name"], match["file"]) if (match := FRAME.match(frame)) else None
            for frame in stack_frames
        ]
        kinds = [frame and category(frame[1], app_root) for frame in parsed]
        found = next((k for k in reversed(kinds) if k), None)
        samples.categories[found or "interpreter and standard library"] += count
        if found and found.startswith("Blitnoï"):
            index = max(i for i, kind in enumerate(kinds) if kind == found)
            samples.frames[found, *parsed[index]] += count
        calls = [i for i, kind in enumerate(kinds) if kind == "app"]
        if not calls:
            samples.owners["Blitnoï, outside the app's calls"] += count
            continue
        below = [
            frame
            for frame, kind in zip(
                parsed[calls[-1] + 1 :], kinds[calls[-1] + 1 :], strict=True
            )
            if kind == "Blitnoï Python"
        ]
        if below:
            samples.owners["Blitnoï's commands"] += count
            samples.commands[below[0]] += count
            samples.steps[below[-1]] += count
        else:
            samples.owners["the app"] += count
    return samples


def demangle(names: list[str]) -> dict[str, str]:
    """Rust's symbols as paths, without their crates' hashes, when c++filt
    is there."""
    if not names or shutil.which("c++filt") is None:
        return {}
    output = subprocess.run(
        ["c++filt"],
        input="\n".join(names),
        capture_output=True,
        text=True,
        check=False,
    ).stdout.splitlines()
    return {
        name: re.sub(r"\[[0-9a-f]{16}\]", "", readable)
        for name, readable in zip(names, output, strict=False)
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--app", choices=common.app_names())
    which.add_argument("--script", type=Path, help="any Streamlit script")
    parser.add_argument("--cwd", type=Path, help="where --script runs from")
    parser.add_argument("--reruns", type=int, default=100, help="timed reruns")
    parser.add_argument(
        "--profile-reruns", type=int, default=300, help="reruns under py-spy"
    )
    parser.add_argument("--rate", type=int, default=100, help="samples per second")
    parser.add_argument("--top", type=int, default=15, help="Blitnoï frames to show")
    args = parser.parse_args()
    common.require_release_build()

    with tempfile.TemporaryDirectory() as directory:
        name = args.app or f"{args.script.parent.name}/{args.script.name}"
        timings = {}
        for framework in common.FRAMEWORKS:
            if args.app:
                script = common.write_app(args.app, framework, Path(directory))
                cwd, unchanged = script.parent, False
            else:
                script = args.script.resolve()
                cwd, unchanged = (args.cwd or script.parent).resolve(), True
            timings[framework.name] = time_reruns(
                framework, script, cwd, unchanged, args.reruns
            )
        raw = Path(directory) / "samples.txt"
        profile(common.FRAMEWORKS[1], script, cwd, unchanged, args, raw)
        samples = attribute(raw, script.parent)

    streamlit, blitnoi = timings["streamlit"], timings["blitnoi"]
    common.print_table(
        f"Reruns of {name} (median of {args.reruns})",
        ["", "streamlit", "Blitnoï", "Blitnoï vs streamlit"],
        [
            [
                label,
                common.ms(value(streamlit)),
                common.ms(value(blitnoi)),
                common.times(value(streamlit), value(blitnoi), better),
            ]
            for label, value, better in (
                ("Latency", lambda t: t["latency"]["median"], "faster"),
                ("Server CPU per rerun", lambda t: t["cpu_per_rerun"], "smaller"),
            )
        ],
    )
    total = samples.total
    if not total:
        raise SystemExit("py-spy sampled no script run: raise --profile-reruns")

    def share(count: int) -> str:
        return f"{100 * count / total:.1f} %"

    common.print_table(
        f"Where Blitnoï's script time goes ({total} samples)",
        ["", "share"],
        [[kind, share(count)] for kind, count in samples.categories.most_common()],
    )
    common.print_table(
        "Who asks for it",
        ["", "share"],
        [[owner, share(count)] for owner, count in samples.owners.most_common()],
    )
    for title, counts in (
        ("Blitnoï's busiest commands", samples.commands),
        ("Blitnoï's busiest steps, with what they call", samples.steps),
    ):
        common.print_table(
            title,
            ["share", "function"],
            [
                [share(count), f"{function} ({file})"]
                for (function, file), count in counts.most_common(args.top)
            ],
        )
    top = samples.frames.most_common(args.top)
    readable = demangle([f for (kind, f, _), _ in top if kind == "Blitnoï Rust"])
    common.print_table(
        "Blitnoï's busiest frames",
        ["share", "", "frame"],
        [
            [
                f"{100 * count / total:.1f} %",
                kind.removeprefix("Blitnoï "),
                readable.get(function, function)
                + ("" if kind == "Blitnoï Rust" else f" ({file})"),
            ]
            for (kind, function, file), count in top
        ],
    )
    if total < ENOUGH_SAMPLES:
        print(f"\nOnly {total} samples: raise --profile-reruns for finer shares.")
    results = {
        "app": name,
        "reruns": args.reruns,
        "profile_reruns": args.profile_reruns,
        "rate": args.rate,
        "timings": timings,
        "samples": total,
        "shares": {kind: n / total for kind, n in samples.categories.items()},
        "owners": {owner: n / total for owner, n in samples.owners.items()},
        "commands": [
            {"function": function, "file": file, "share": n / total}
            for (function, file), n in samples.commands.most_common(args.top)
        ],
        "steps": [
            {"function": function, "file": file, "share": n / total}
            for (function, file), n in samples.steps.most_common(args.top)
        ],
        "frames": [
            {
                "kind": kind,
                "frame": readable.get(f, f),
                "file": file,
                "share": n / total,
            }
            for (kind, f, file), n in top
        ],
    }
    print(f"\nResults saved to {common.save('profile-reruns', results)}")


if __name__ == "__main__":
    main()
