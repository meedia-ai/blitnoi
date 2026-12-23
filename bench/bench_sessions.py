# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Idle sessions: how many sessions a server holds, and what each one costs.

Simulated users open the app, --concurrency at a time, until the next level
of --sessions is reached; their sessions then stay open and idle. At each
level, the server's memory and its CPU use over --idle seconds are measured,
then one more user opens the app and moves its slider or reruns it, to see
whether the idle sessions slow the active ones down.

The frameworks run one after the other, each alone on the machine.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import tempfile
import time
from pathlib import Path

import common
import protocol


async def measure(
    server: common.Server, monitor: common.ProcessMonitor, args: argparse.Namespace
) -> list[dict]:
    await protocol.warm_up(server, args.timeout)
    await asyncio.sleep(1)
    baseline = monitor.rss()
    users: list[protocol.User] = []
    errors: list[str] = []
    gate = asyncio.Semaphore(args.concurrency)

    async def open_one() -> protocol.User:
        async with gate:
            return await protocol.open_app(server, args.timeout)

    levels = []
    try:
        for target in args.sessions:
            start = time.perf_counter()
            outcomes = await asyncio.gather(
                *(open_one() for _ in range(target - len(users))),
                return_exceptions=True,
            )
            open_seconds = time.perf_counter() - start
            opened = [o for o in outcomes if isinstance(o, protocol.User)]
            users += opened
            errors += [repr(o) for o in outcomes if isinstance(o, BaseException)]

            # Every session is idle now.
            await asyncio.sleep(1)
            memory = monitor.rss()
            cpu_before = monitor.cpu_seconds()
            await asyncio.sleep(args.idle)
            idle_cpu = monitor.cpu_seconds() - cpu_before

            # One more user, while the others stay idle.
            probe = await protocol.open_app(server, args.timeout)
            latencies = [
                await probe.interact(args.timeout) for _ in range(args.probe_reruns)
            ]
            await probe.close()

            level = {
                "sessions": len(users),
                "target": target,
                "errors": len(errors),
                "error_samples": errors[:3],
                "opens_per_second": len(opened) / open_seconds if opened else 0,
                "memory_bytes": memory,
                "memory_per_session_bytes": (memory - baseline) / len(users)
                if users
                else 0,
                "idle_cpu_percent": 100 * idle_cpu / args.idle,
                "probe_open_seconds": probe.open_seconds,
                "probe_interaction": "slider" if probe.slider else "rerun",
                "probe_seconds": common.summarize(latencies),
            }
            levels.append(level)
            print(
                f"{server.framework.name:>9} {len(users):>6} sessions: "
                f"{level['errors']} errors, {common.mb(memory)}, "
                f"idle CPU {level['idle_cpu_percent']:.1f} %",
                file=sys.stderr,
                flush=True,
            )
    finally:
        await asyncio.gather(*(user.close() for user in users), return_exceptions=True)
    return levels


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--app", default="hello", choices=common.app_names())
    parser.add_argument(
        "--sessions",
        type=lambda s: [int(n) for n in s.split(",")],
        default=[100, 500, 1000, 2000],
        help="numbers of open sessions, e.g. 100,1000,5000",
    )
    parser.add_argument(
        "--concurrency", type=int, default=50, help="users opening the app at once"
    )
    parser.add_argument(
        "--idle", type=float, default=5, help="seconds of idle CPU measurement"
    )
    parser.add_argument(
        "--probe-reruns", type=int, default=5, help="interactions of the extra user"
    )
    parser.add_argument("--timeout", type=float, default=120, help="seconds per step")
    common.add_variant_arguments(parser)
    args = parser.parse_args()
    common.require_release_build()
    common.raise_open_file_limit()

    frameworks = common.frameworks_of(args)
    results = {}
    with tempfile.TemporaryDirectory() as directory:
        for framework in frameworks:
            script = common.write_app(args.app, framework, Path(directory))
            with common.run_server(framework, script) as server:
                monitor = common.ProcessMonitor(server.process.pid)
                results[framework.name] = asyncio.run(measure(server, monitor, args))

    rows = []
    for levels in zip(*results.values(), strict=True):
        for name, level in zip(results, levels, strict=True):
            rows.append(
                [
                    f"{level['sessions']:,}",
                    name,
                    level["errors"],
                    f"{level['opens_per_second']:,.0f}",
                    common.mb(level["memory_bytes"]),
                    common.kb(level["memory_per_session_bytes"]),
                    f"{level['idle_cpu_percent']:.1f} %",
                    common.ms(level["probe_seconds"].get("median", 0)),
                ]
            )
    common.print_table(
        f"`{args.app}` app, idle sessions",
        [
            "Sessions",
            "Framework",
            "Errors",
            "Opens/s",
            "Server memory",
            "Memory/session",
            "Idle CPU",
            "One more user, p50",
        ],
        rows,
    )
    for name, reference, levels in common.comparisons(results):
        common.print_table(
            f"{name} vs streamlit",
            ["Sessions", "Opens/s", "Memory/session", "One more user, p50"],
            [
                [
                    f"{streamlit['sessions']:,}",
                    common.times(
                        blitnoi["opens_per_second"],
                        streamlit["opens_per_second"],
                        "more",
                    ),
                    common.times(
                        streamlit["memory_per_session_bytes"],
                        blitnoi["memory_per_session_bytes"],
                        "smaller",
                    ),
                    common.times(
                        streamlit["probe_seconds"].get("median", 0),
                        blitnoi["probe_seconds"].get("median", 0),
                        "faster",
                    ),
                ]
                for streamlit, blitnoi in zip(reference, levels, strict=True)
            ],
        )
    record = {"app": args.app, "concurrency": args.concurrency, "idle": args.idle}
    print(f"\nResults saved to {common.save('sessions', record | {'levels': results})}")


if __name__ == "__main__":
    main()
