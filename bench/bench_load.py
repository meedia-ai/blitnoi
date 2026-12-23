# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Load test: simulated users open the app, then interact with it all at once.

Each simulated user speaks the protocol of the Streamlit frontend: it opens a
WebSocket session and has the script run, like a page load. It then moves the
app's first slider, again and again, which sends the slider's new value and
reruns the script, as in a browser; an app without a slider is rerun as the
Rerun menu does. With --visit, each user first downloads the page and the
scripts and styles it asks for, as a browser with an empty cache does.

The frameworks run one after the other, each alone on the machine, through
increasing numbers of users.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import sys
import tempfile
import time
from pathlib import Path

import common
import protocol


async def run_level(
    server: common.Server,
    monitor: common.ProcessMonitor | None,
    users: int,
    args: argparse.Namespace,
    assets: list[str] | None,
) -> dict:
    # A deployed server's memory and CPU are out of reach: None.
    memory_before = monitor.rss() if monitor else None

    # Every user opens the app at the same time.
    start = time.perf_counter()
    outcomes = await asyncio.gather(
        *(protocol.open_app(server, args.timeout, assets) for _ in range(users)),
        return_exceptions=True,
    )
    open_wall_seconds = time.perf_counter() - start
    opened = [o for o in outcomes if isinstance(o, protocol.User)]
    errors = [repr(o) for o in outcomes if isinstance(o, BaseException)]
    await asyncio.sleep(1)  # Let the server settle before measuring its memory.
    memory_open = monitor.rss() if monitor else None

    # Then every user interacts with the app, again and again, at the same time.
    latencies: list[float] = []

    async def interact(user: protocol.User) -> None:
        for _ in range(args.reruns):
            # Appended as each lands: the users run together.
            latencies.append(await user.interact(args.timeout))  # noqa: PERF401

    cpu_before = monitor.cpu_seconds() if monitor else None
    start = time.perf_counter()
    async with (
        monitor.peak_rss() if monitor else contextlib.nullcontext([None])
    ) as memory_peak:
        outcomes = await asyncio.gather(
            *(interact(user) for user in opened), return_exceptions=True
        )
    duration = time.perf_counter() - start
    cpu_seconds = monitor.cpu_seconds() - cpu_before if monitor else None
    errors += [repr(o) for o in outcomes if isinstance(o, BaseException)]
    await asyncio.gather(*(user.close() for user in opened), return_exceptions=True)

    return {
        "users": users,
        "sessions": len(opened),
        "interaction": "slider" if opened and opened[0].slider else "rerun",
        "errors": len(errors),
        "error_samples": errors[:3],
        "open_seconds": common.summarize([user.open_seconds for user in opened]),
        "open_wall_seconds": open_wall_seconds,
        "memory_before_bytes": memory_before,
        "memory_open_bytes": memory_open,
        "memory_peak_bytes": memory_peak[0],
        "rerun_seconds": common.summarize(latencies),
        "reruns_per_second": len(latencies) / duration if latencies else 0,
        "cpu_seconds": cpu_seconds,
        "cpu_percent": (
            None
            if cpu_seconds is None
            else 100 * cpu_seconds / duration
            if latencies
            else 0
        ),
    }


def benchmark(framework: common.Framework, script: Path, args) -> list[dict]:
    levels = []
    with common.run_server(framework, script) as server:
        monitor = common.monitor_of(server)
        assets = protocol.page_assets(server) if args.visit else None
        asyncio.run(protocol.warm_up(server, args.timeout))
        for users in args.users:
            level = asyncio.run(run_level(server, monitor, users, args, assets))
            levels.append(level)
            rerun = level["rerun_seconds"]
            print(
                f"{framework.name:>9} {users:>5} users: "
                f"{level['sessions']} sessions, {level['errors']} errors, "
                f"{level['interaction']} p95 {common.ms(rerun.get('p95', 0))}, "
                f"{level['reruns_per_second']:,.1f}/s",
                file=sys.stderr,
                flush=True,
            )
    return levels


def per_session(level: dict) -> float | None:
    if level["memory_open_bytes"] is None:
        return None
    if not level["sessions"]:
        return 0
    growth = level["memory_open_bytes"] - level["memory_before_bytes"]
    return growth / level["sessions"]


def _or_dash(value, show) -> str:
    return "–" if value is None else show(value)


def interaction_kind(results: dict[str, list[dict]]) -> str:
    """ "Interaction" when users moved a slider on every framework, else "Rerun"."""
    kinds = {level["interaction"] for levels in results.values() for level in levels}
    if len(kinds) > 1:
        print(f"Warning: the frameworks differ in {kinds}", file=sys.stderr)
    return "Interaction" if kinds == {"slider"} else "Rerun"


def print_comparison(results: dict[str, list[dict]], kind: str) -> dict[str, list]:
    """Every other framework against Streamlit, level by level."""
    comparisons = {}
    for name, reference, levels in common.comparisons(results):
        comparisons[name] = compare(name, reference, levels, kind)
    return comparisons


def compare(name: str, reference: list[dict], levels: list[dict], kind: str) -> list:
    comparison = []
    for streamlit, blitnoi in zip(reference, levels, strict=True):
        comparison.append(
            [
                blitnoi["users"],
                common.times(
                    blitnoi["reruns_per_second"], streamlit["reruns_per_second"], "more"
                ),
                common.times(
                    streamlit["rerun_seconds"].get("median", 0),
                    blitnoi["rerun_seconds"].get("median", 0),
                    "faster",
                ),
                common.times(
                    streamlit["rerun_seconds"].get("p95", 0),
                    blitnoi["rerun_seconds"].get("p95", 0),
                    "faster",
                ),
                common.times(
                    streamlit["memory_peak_bytes"] or 0,
                    blitnoi["memory_peak_bytes"] or 0,
                    "smaller",
                ),
            ]
        )
    common.print_table(
        f"{name} vs streamlit",
        ["Users", f"{kind}s/s", f"{kind} p50", f"{kind} p95", "Peak memory"],
        comparison,
    )
    return comparison


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--app", default="hello", choices=common.app_names())
    parser.add_argument(
        "--users",
        type=lambda s: [int(n) for n in s.split(",")],
        default=[1, 10, 50, 100],
        help="numbers of simulated users, e.g. 1,10,50,100",
    )
    parser.add_argument(
        "--reruns", type=int, default=5, help="interactions per user and level"
    )
    parser.add_argument("--timeout", type=float, default=120, help="seconds per step")
    parser.add_argument(
        "--visit", action="store_true", help="download the page and its assets first"
    )
    common.add_variant_arguments(parser)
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
    args = parser.parse_args()
    common.set_server_python(args.server_python, args.server_jit)
    common.require_release_build()
    common.raise_open_file_limit()

    frameworks = common.frameworks_of(args)
    with tempfile.TemporaryDirectory() as directory:
        results = {
            f.name: benchmark(f, common.write_app(args.app, f, Path(directory)), args)
            for f in frameworks
        }

    kind = interaction_kind(results)
    rows = []
    for levels in zip(*results.values(), strict=True):
        for name, level in zip(results, levels, strict=True):
            rows.append(
                [
                    level["users"],
                    name,
                    f"{level['sessions']}/{level['users']}",
                    level["errors"],
                    common.ms(level["open_seconds"].get("p95", 0)),
                    common.ms(level["rerun_seconds"].get("median", 0)),
                    common.ms(level["rerun_seconds"].get("p95", 0)),
                    f"{level['reruns_per_second']:,.1f}",
                    _or_dash(level["cpu_percent"], lambda v: f"{v:,.0f} %"),
                    _or_dash(level["memory_peak_bytes"], common.mb),
                    _or_dash(per_session(level), common.kb),
                ]
            )
    what = "slider interactions" if kind == "Interaction" else "reruns"
    visit = ", with page and assets" if args.visit else ""
    common.print_table(
        f"`{args.app}` app, {args.reruns} {what} per user{visit}",
        [
            "Users",
            "Framework",
            "Sessions",
            "Errors",
            "Open p95",
            f"{kind} p50",
            f"{kind} p95",
            f"{kind}s/s",
            "Server CPU",
            "Peak memory",
            "Memory/session",
        ],
        rows,
    )
    record = {"app": args.app, "reruns": args.reruns, "visit": args.visit}
    comparisons = print_comparison(results, kind)
    if "blitnoi" in comparisons:
        record["comparison"] = comparisons["blitnoi"]
    if len(comparisons) > 1:
        record["comparisons"] = comparisons
    print(f"\nResults saved to {common.save('load', record | {'levels': results})}")


if __name__ == "__main__":
    main()
