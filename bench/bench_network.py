# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Page display and interactions through a slower network, on a smaller
machine: what the loopback benchmarks leave out.

The servers listen on 127.0.0.2, whose traffic bench/shape.sh slows down
to each network profile in turn: a round trip, and optionally the rates
from the server and to it. With --server-cpus and --cpu-mhz, they run on
those cores only, fixed at that frequency, as on a small machine; the
browser and the clients run on the other cores.

For each app, the servers of every framework run at once. For each
profile, headless Chrome loads the app with an empty cache, then with its
cache, the frameworks alternating; then one simulated user per framework
moves the app's first slider, or reruns it, the frameworks alternating
from one interaction to the next. Each page load and interaction also
counts the bytes that went through the network, each way, from the
counters of bench/shape.sh's queues.

    python bench/bench_network.py --profiles 0,10,25,50,100,200 \\
        --server-cpus 16,17 --cpu-mhz 2000
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import sys
import tempfile
from pathlib import Path

import common
import protocol
import shaping
from chrome import Chrome

DEFAULT_APPS = ("hello", "widgets", "dashboard", "bigdata")
DEFAULT_PROFILES = "0,10,25,50,100,200"
# Interactions that warm each user up, before those measured.
WARMUP = 3


def traffic(before: tuple[int, int]) -> dict[str, int]:
    """The bytes down and up since `before`, as shaping.wire_bytes()."""
    down, up = shaping.wire_bytes()
    return {"down_bytes": down - before[0], "up_bytes": up - before[1]}


async def pages(
    servers: dict[str, common.Server], args: argparse.Namespace
) -> dict[str, dict[str, list[dict]]]:
    """Page loads, cold then warm, each with the bytes the server wrote."""
    samples: dict[str, dict[str, list[dict]]] = {}
    async with Chrome(args.chrome) as chrome:
        for mode in ("cold", "warm"):
            cold = mode == "cold"
            samples[mode] = {name: [] for name in servers}
            if not cold:
                for server in servers.values():
                    await chrome.load(server.url, clear_cache=False)
            for run in range(args.runs):
                for name in common.alternate(list(servers), run):
                    before = shaping.wire_bytes()
                    timings = await chrome.load(servers[name].url, clear_cache=cold)
                    # Until the page is displayed and its tab closed.
                    samples[mode][name].append(timings | traffic(before))
    return samples


async def interactions(
    servers: dict[str, common.Server], args: argparse.Namespace
) -> dict[str, list[dict]]:
    """One user per framework, interacting in turn."""
    users = {
        name: await protocol.open_app(server, args.timeout)
        for name, server in servers.items()
    }
    samples: dict[str, list[dict]] = {name: [] for name in servers}
    try:
        for index in range(WARMUP + args.interactions):
            for name in common.alternate(list(servers), index):
                before = shaping.wire_bytes()
                seconds = await users[name].interact(args.timeout)
                if index >= WARMUP:
                    samples[name].append({"seconds": seconds} | traffic(before))
    finally:
        await asyncio.gather(*(user.close() for user in users.values()))
    return samples


def summary(page_samples: dict, interaction_samples: dict, name: str) -> dict:
    def of(samples: list[dict], key: str, scale: float = 1.0) -> dict:
        return common.summarize([s[key] * scale for s in samples if s[key] is not None])

    return {
        "cold_displayed_seconds": of(page_samples["cold"][name], "app_displayed", 1e-3),
        "warm_displayed_seconds": of(page_samples["warm"][name], "app_displayed", 1e-3),
        "cold_down_bytes": of(page_samples["cold"][name], "down_bytes"),
        "warm_down_bytes": of(page_samples["warm"][name], "down_bytes"),
        "interaction_seconds": of(interaction_samples[name], "seconds"),
        "interaction_down_bytes": of(interaction_samples[name], "down_bytes"),
        "interaction_up_bytes": of(interaction_samples[name], "up_bytes"),
    }


def measure_app(app: str, profiles: list[shaping.Profile], args) -> list[dict]:
    frameworks = common.frameworks_of(args)
    results = []
    with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
        servers = {
            f.name: stack.enter_context(
                common.run_server(f, common.write_app(app, f, Path(directory)))
            )
            for f in frameworks
        }
        for server in servers.values():
            asyncio.run(protocol.warm_up(server, args.timeout))
        for profile in profiles:
            shaping.set_network(profile)
            first = next(iter(servers.values()))
            rtt = shaping.connect_rtt(
                common.server_address(), int(first.url.rsplit(":", 1)[1])
            )
            page_samples = asyncio.run(pages(servers, args))
            interaction_samples = asyncio.run(interactions(servers, args))
            entry = {
                "profile": profile.key,
                "label": profile.label,
                "connect_rtt_seconds": rtt,
                "frameworks": {
                    name: summary(page_samples, interaction_samples, name)
                    for name in servers
                },
                "samples": {"pages": page_samples, "interactions": interaction_samples},
            }
            results.append(entry)
            medians = ", ".join(
                f"{name} {common.ms(s['interaction_seconds']['median'])}"
                for name, s in entry["frameworks"].items()
            )
            print(
                f"{app:>10} {profile.label:>24} (connect "
                f"{common.ms(rtt['median'])}): interaction {medians}",
                file=sys.stderr,
                flush=True,
            )
    return results


def _median(summary: dict) -> float | None:
    return summary.get("median")


def print_tables(apps: dict[str, list[dict]], names: list[str]) -> None:
    others = [n for n in names if n != "streamlit"]
    for app, entries in apps.items():
        rows = []
        for entry in entries:
            by = entry["frameworks"]
            for label, key, show, better in (
                ("Display, empty cache", "cold_displayed_seconds", common.ms, "faster"),
                ("Display, cached", "warm_displayed_seconds", common.ms, "faster"),
                ("Interaction, p50", "interaction_seconds", common.ms, "faster"),
                (
                    "Down per interaction",
                    "interaction_down_bytes",
                    common.kb,
                    "smaller",
                ),
                (
                    "Down per display, empty cache",
                    "cold_down_bytes",
                    common.kb,
                    "smaller",
                ),
                ("Down per display, cached", "warm_down_bytes", common.kb, "smaller"),
            ):
                values = {n: _median(by[n][key]) for n in names}
                rows.append(
                    [
                        entry["label"],
                        label,
                        *("–" if values[n] is None else show(values[n]) for n in names),
                        *(
                            common.times(
                                values["streamlit"] or 0, values[n] or 0, better
                            )
                            for n in others
                            if "streamlit" in values
                        ),
                    ]
                )
            p95 = {n: by[n]["interaction_seconds"].get("p95") for n in names}
            rows.append(
                [
                    entry["label"],
                    "Interaction, p95",
                    *("–" if p95[n] is None else common.ms(p95[n]) for n in names),
                    *(
                        common.times(p95["streamlit"] or 0, p95[n] or 0, "faster")
                        for n in others
                        if "streamlit" in p95
                    ),
                ]
            )
        common.print_table(
            f"`{app}` app, by network (medians)",
            ["Network", "", *names, *(f"{n} vs streamlit" for n in others)],
            rows,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--apps",
        type=lambda s: s.split(","),
        default=list(DEFAULT_APPS),
        help=f"apps to measure; {','.join(DEFAULT_APPS)} by default",
    )
    parser.add_argument(
        "--profiles",
        type=lambda s: [shaping.Profile.parse(p) for p in s.split(",")],
        default=[shaping.Profile.parse(p) for p in DEFAULT_PROFILES.split(",")],
        help="networks, each RTT_MS[:DOWN_MBIT[:UP_MBIT]], e.g. 0,20:100:20,80:10:2; "
        f"{DEFAULT_PROFILES} by default (round trips without rate limits)",
    )
    parser.add_argument("--runs", type=int, default=8, help="page loads per mode")
    parser.add_argument(
        "--interactions", type=int, default=30, help="interactions per framework"
    )
    parser.add_argument(
        "--server-cpus",
        help="cores the servers run on, as 16,17; the clients get the others",
    )
    parser.add_argument(
        "--cpu-mhz", type=int, help="frequency those cores are fixed at, e.g. 2000"
    )
    parser.add_argument("--timeout", type=float, default=120, help="seconds per step")
    parser.add_argument("--chrome", help="path to Chrome or Chromium")
    common.add_variant_arguments(parser)
    args = parser.parse_args()
    unknown = set(args.apps) - set(common.app_names())
    if unknown:
        parser.error(f"unknown apps: {', '.join(sorted(unknown))}")
    if args.cpu_mhz and not args.server_cpus:
        parser.error("--cpu-mhz needs --server-cpus")
    if common.remote():
        parser.error(f"{common.REMOTE_VARIABLE} is set: this benchmark runs locally")
    common.require_release_build()

    os.environ[common.ADDRESS_VARIABLE] = shaping.SHAPED_ADDRESS
    if args.server_cpus:
        os.environ[common.SERVER_CPUS_VARIABLE] = args.server_cpus
    cpus = common.server_cpus()
    shaping.keep_clients_off(cpus)
    results: dict[str, list[dict]] = {}
    try:
        if args.cpu_mhz:
            shaping.fix_cpus(cpus, args.cpu_mhz)
        for app in args.apps:
            results[app] = measure_app(app, args.profiles, args)
    finally:
        shaping.undo()

    names = [f.name for f in common.frameworks_of(args)]
    print_tables(results, names)
    record = {
        "apps": results,
        "profiles": [p.key for p in args.profiles],
        "runs": args.runs,
        "interactions": args.interactions,
        "server_cpus": sorted(cpus) if cpus else None,
        "cpu_mhz": args.cpu_mhz,
    }
    path = common.save("network", record)
    import report  # noqa: PLC0415 (Matplotlib, once measures are done)

    for chart in report.network_charts(record, path.with_suffix("")):
        print(f"Chart saved to {chart}")
    print(f"\nResults saved to {path}")


if __name__ == "__main__":
    main()
