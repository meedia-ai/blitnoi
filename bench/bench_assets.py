# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Static asset throughput: clients download the frontend's files at once.

Client processes, each with its connections, download the same file over and
over for --duration seconds, as browsers with an empty cache would. They ask
for compressed responses as Chrome does and count the bytes that cross the
wire, without decompressing them. Two files are measured: index.html, where
the cost of a request dominates, and the largest script of the bundle, where
the cost of the bytes does.

The frameworks run one after the other, each alone on the machine.
"""

from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import multiprocessing
import os
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import common
import httpx
import protocol

# What Chrome asks for.
ACCEPT_ENCODING = "gzip, deflate, br, zstd"


def client(url: str, connections: int, start_at: float, duration: float) -> dict:
    """Runs in a client process: downloads `url` until the time is up."""
    return asyncio.run(_client(url, connections, start_at, duration))


async def _client(url: str, connections: int, start_at: float, duration: float):
    latencies: list[float] = []
    received = 0
    errors = 0
    encodings: set[str] = set()
    limits = httpx.Limits(
        max_connections=connections, max_keepalive_connections=connections
    )
    headers = {"Accept-Encoding": ACCEPT_ENCODING}
    async with httpx.AsyncClient(limits=limits, timeout=60, headers=headers) as http:
        # Every process starts at the same moment.
        await asyncio.sleep(max(0.0, start_at - time.time()))
        cpu_before = time.process_time()
        deadline = time.perf_counter() + duration

        async def download() -> None:
            nonlocal received, errors
            while time.perf_counter() < deadline:
                start = time.perf_counter()
                try:
                    async with http.stream("GET", url) as response:
                        response.raise_for_status()
                        encodings.add(response.headers.get("content-encoding", "none"))
                        async for chunk in response.aiter_raw():
                            received += len(chunk)
                except httpx.HTTPError:
                    errors += 1
                    continue
                latencies.append(time.perf_counter() - start)

        await asyncio.gather(*(download() for _ in range(connections)))
    return {
        "latencies": latencies,
        "bytes": received,
        "errors": errors,
        "encodings": sorted(encodings),
        "cpu_seconds": time.process_time() - cpu_before,
    }


def _ready(_task: int) -> None:
    """Loads the client's modules in a process of the pool."""


def largest_script(server: common.Server) -> str:
    sizes = {}
    for path in protocol.page_assets(server):
        if path.endswith(".js"):
            with urllib.request.urlopen(f"{server.url}/{path}") as response:
                sizes[path] = len(response.read())
    return max(sizes, key=sizes.get)


def run_level(
    server: common.Server,
    monitor: common.ProcessMonitor,
    pool: concurrent.futures.ProcessPoolExecutor,
    path: str,
    connections: int,
    args: argparse.Namespace,
) -> dict:
    processes = min(args.processes, connections)
    shares = [
        connections // processes + (index < connections % processes)
        for index in range(processes)
    ]
    start_at = time.time() + 1
    futures = [
        pool.submit(client, f"{server.url}/{path}", share, start_at, args.duration)
        for share in shares
    ]
    # The server's CPU over the same window as the clients.
    time.sleep(max(0.0, start_at - time.time()))
    cpu_before = monitor.cpu_seconds()
    time.sleep(args.duration)
    cpu_seconds = monitor.cpu_seconds() - cpu_before
    outcomes = [future.result() for future in futures]

    latencies = [seconds for outcome in outcomes for seconds in outcome["latencies"]]
    received = sum(outcome["bytes"] for outcome in outcomes)
    return {
        "path": path,
        "connections": connections,
        "processes": processes,
        "requests": len(latencies),
        "errors": sum(outcome["errors"] for outcome in outcomes),
        "requests_per_second": len(latencies) / args.duration,
        "bytes_per_second": received / args.duration,
        "bytes_per_response": received / len(latencies) if latencies else 0,
        "encodings": sorted({e for outcome in outcomes for e in outcome["encodings"]}),
        "latency_seconds": common.summarize(latencies),
        "server_cpu_percent": 100 * cpu_seconds / args.duration,
        "client_cpu_percent": 100
        * sum(outcome["cpu_seconds"] for outcome in outcomes)
        / args.duration,
    }


def benchmark(
    framework: common.Framework,
    script: Path,
    pool: concurrent.futures.ProcessPoolExecutor,
    args: argparse.Namespace,
) -> list[dict]:
    levels = []
    with common.run_server(framework, script) as server:
        monitor = common.ProcessMonitor(server.process.pid)
        files = {"index.html": "", "largest script": largest_script(server)}
        for label, path in files.items():
            for connections in args.connections:
                level = run_level(server, monitor, pool, path, connections, args)
                level["file"] = label
                levels.append(level)
                print(
                    f"{framework.name:>9} {label}, {connections:>4} connections: "
                    f"{level['requests_per_second']:,.0f} requests/s, "
                    f"{common.mb(level['bytes_per_second'])}/s, "
                    f"{level['errors']} errors",
                    file=sys.stderr,
                    flush=True,
                )
    return levels


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--connections",
        type=lambda s: [int(n) for n in s.split(",")],
        default=[1, 10, 100],
        help="numbers of concurrent connections, e.g. 1,10,100",
    )
    parser.add_argument(
        "--processes",
        type=int,
        default=max(1, min(8, (os.cpu_count() or 2) // 3)),
        help="client processes sharing the connections",
    )
    parser.add_argument(
        "--duration", type=float, default=10, help="seconds per measurement"
    )
    common.add_variant_arguments(parser)
    args = parser.parse_args()
    common.require_release_build()
    common.raise_open_file_limit()

    frameworks = common.frameworks_of(args)
    results = {}
    context = multiprocessing.get_context("spawn")
    with (
        tempfile.TemporaryDirectory() as directory,
        concurrent.futures.ProcessPoolExecutor(args.processes, context) as pool,
    ):
        # Starts the client processes before any measurement.
        list(pool.map(_ready, range(args.processes * 4)))
        for framework in frameworks:
            script = common.write_app("hello", framework, Path(directory))
            results[framework.name] = benchmark(framework, script, pool, args)

    rows = []
    for levels in zip(*results.values(), strict=True):
        for name, level in zip(results, levels, strict=True):
            rows.append(
                [
                    level["file"],
                    level["connections"],
                    name,
                    f"{level['requests_per_second']:,.0f}",
                    f"{common.mb(level['bytes_per_second'])}/s",
                    common.kb(level["bytes_per_response"]),
                    ", ".join(level["encodings"]),
                    common.ms(level["latency_seconds"].get("median", 0)),
                    common.ms(level["latency_seconds"].get("p95", 0)),
                    f"{level['server_cpu_percent']:,.0f} %",
                    f"{level['client_cpu_percent']:,.0f} %",
                    level["errors"],
                ]
            )
    common.print_table(
        f"Static files, {args.duration:g} s per measurement, "
        f"{args.processes} client processes",
        [
            "File",
            "Connections",
            "Framework",
            "Requests/s",
            "On the wire",
            "Per response",
            "Encoding",
            "Latency p50",
            "Latency p95",
            "Server CPU",
            "Client CPU",
            "Errors",
        ],
        rows,
    )
    for name, reference, levels in common.comparisons(results):
        common.print_table(
            f"{name} vs streamlit",
            ["File", "Connections", "Requests/s", "Latency p95", "Server CPU"],
            [
                [
                    blitnoi["file"],
                    blitnoi["connections"],
                    common.times(
                        blitnoi["requests_per_second"],
                        streamlit["requests_per_second"],
                        "more",
                    ),
                    common.times(
                        streamlit["latency_seconds"].get("p95", 0),
                        blitnoi["latency_seconds"].get("p95", 0),
                        "faster",
                    ),
                    common.times(
                        streamlit["server_cpu_percent"]
                        / max(streamlit["requests_per_second"], 1e-9),
                        blitnoi["server_cpu_percent"]
                        / max(blitnoi["requests_per_second"], 1e-9),
                        "smaller",
                    )
                    + " per request",
                ]
                for streamlit, blitnoi in zip(reference, levels, strict=True)
            ],
        )
    record = {"duration": args.duration, "processes": args.processes}
    print(f"\nResults saved to {common.save('assets', record | {'levels': results})}")


if __name__ == "__main__":
    main()
