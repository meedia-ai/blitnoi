# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Measure what parked sessions cost the server, with and without a store
(docs/specs/speci_issue_6602.md, AC-3).

Starts `blitnoi run` on an app whose sessions each keep `--state-kb` of
state, connects `--sessions` browsers over WebSockets, runs each once, then
disconnects them all. The server's resident size is read from /proc before
they connect (after one warm-up session), while they are connected, and
once they have all been parked, or written to the store and dropped. With
`--backend store`, sessions go to a directory at once (`evictAfter = 0`).
"""

import argparse
import asyncio
import os
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import protocol
import websockets

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
# server_utils is in tests/, which the line above puts on the path.
# pylint: disable-next=import-error
from server_utils import free_port, server

APP = """\
import os

import blitnoi as bn

KB = int(os.environ["STATE_KB"])
if "blob" not in bn.session_state:
    bn.session_state.blob = os.urandom(KB * 1024)
    bn.session_state.rows = [{"id": i, "value": i * 0.5} for i in range(KB * 4)]
bn.text(f"{len(bn.session_state.blob)} bytes")
"""


def rss_kib(pid: int) -> int:
    with Path(f"/proc/{pid}/status").open(encoding="utf-8") as status:
        for line in status:
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    raise RuntimeError("no VmRSS")


def metric(port: int, name: str) -> float:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/metrics") as answer:
        for line in answer.read().decode().splitlines():
            if line.startswith(name + " "):
                return float(line.split()[1])
    return 0.0


async def run_once(port: int) -> protocol.SessionTransport:
    """A browser of the session protocol that opened the app and ran it once."""
    url = f"http://127.0.0.1:{port}"
    socket = await websockets.connect(
        f"ws://127.0.0.1:{port}/_blitnoi/session",
        subprotocols=["blitnoi.session.v1"],
        origin=url,
        max_size=None,
        ping_interval=None,
    )
    transport = protocol.SessionTransport(socket, url)
    await transport.hello(60)
    await transport.run([], 120)
    return transport


async def connect_all(port: int, count: int, batch: int = 50):
    transports = []
    for start in range(0, count, batch):
        transports += await asyncio.gather(
            *(run_once(port) for _ in range(min(batch, count - start)))
        )
    return transports


def measure(backend: str, sessions: int, state_kb: int) -> dict[str, float]:
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        (folder / "app.py").write_text(APP, encoding="utf-8")
        store = folder / "store"
        store.mkdir()
        port = free_port()
        command = [
            sys.executable, "-m", "blitnoi", "run", str(folder / "app.py"),
            "--server.headless", "true",
            "--server.port", str(port),
            "--server.enableXsrfProtection", "false",
            "--blitnoi.sessions.disconnectedTtl", "3600",
        ]  # fmt: skip
        env = {**os.environ, "STATE_KB": str(state_kb)}
        if backend == "store":
            command += [
                "--blitnoi.sessions.backend", "store",
                "--blitnoi.sessions.namespace", "bench",
            ]  # fmt: skip
            env["STREAMLIT_BLITNOI_SESSIONS_STORE_URL"] = f"file://{store}"
            env["STREAMLIT_BLITNOI_SESSIONS_SIGNING_KEY"] = "b" * 40
        with server(command, port, env=env) as process:
            pid = process.pid

            async def scenario() -> dict[str, float]:
                warm = await run_once(port)
                await warm.close()
                await asyncio.sleep(2)
                before = rss_kib(pid)
                transports = await connect_all(port, sessions)
                connected = rss_kib(pid)
                for transport in transports:
                    await transport.close()
                gauge = "blitnoi_sessions_evicted" if backend == "store" else None
                deadline = time.monotonic() + 300
                while gauge and metric(port, gauge) < sessions:
                    if time.monotonic() > deadline:
                        raise RuntimeError("the sessions did not all go to the store")
                    await asyncio.sleep(0.2)
                await asyncio.sleep(3)
                return {
                    "before": before,
                    "connected": connected,
                    "left": rss_kib(pid),
                    # The session protocol's checkpoints, one head each
                    # (python/blitnoi/_session_checkpoints.py).
                    "entries": len(
                        list(
                            (store / "blitnoi" / "bench" / "session-v1-head").glob("*")
                        )
                    )
                    if backend == "store"
                    else 0,
                }

            return asyncio.run(scenario())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sessions", type=int, default=1000)
    parser.add_argument("--state-kb", type=int, default=64)
    parser.add_argument(
        "--backend", choices=["memory", "store", "both"], default="both"
    )
    args = parser.parse_args()
    backends = ["memory", "store"] if args.backend == "both" else [args.backend]
    print(f"{args.sessions} sessions of {args.state_kb} KiB, resident size in MiB")
    print(
        "| Backend | Before | Connected | Once they left | Left vs before | Entries |"
    )
    print("|---|---:|---:|---:|---:|---:|")
    for backend in backends:
        result = measure(backend, args.sessions, args.state_kb)
        ratio = result["left"] / result["before"] - 1
        print(
            f"| {backend} | {result['before'] / 1024:.0f} "
            f"| {result['connected'] / 1024:.0f} | {result['left'] / 1024:.0f} "
            f"| {ratio:+.0%} | {result['entries']} |"
        )


if __name__ == "__main__":
    main()
