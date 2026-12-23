# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""What a Blitnoï server holds per open session of a real app: every
session runs the app, reruns it, and stays open.

    uv run --group bench python bench/bench_app_memory.py
    uv run --group bench python bench/bench_app_memory.py --apps dataframe \\
        --sessions 200 --reruns 4

`bench_sessions.py` counts idle sessions of the minimal app against
Streamlit; this one tells what the sessions of an app that loads data keep:
what their runs left behind, the buffers of their connections, the state of
the session protocol.

The memory is the server's anonymous memory (`Anonymous` in
`/proc/<pid>/smaps_rollup`, Linux), which leaves out the files it maps. It is
read with `--sessions` sessions open, then with three times as many: the
slope between the two is what a session costs, whatever the allocator kept
of the first ones' work. The total is the server's, with all of them open.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import common
import protocol
import websockets

# The server compresses its bundle as it starts, then gives back the
# encoders' memory: the baseline is read after.
SETTLE_SECONDS = 6.0


def anonymous_bytes(pid: int) -> int:
    with Path(f"/proc/{pid}/smaps_rollup").open(encoding="ascii") as rollup:
        for line in rollup:
            if line.startswith("Anonymous:"):
                return int(line.split()[1]) * 1024
    raise SystemExit("No Anonymous line in smaps_rollup: this needs Linux.")


async def drive(port: int, sessions: int, reruns: int, pid: int):
    """Opens the sessions; the server's memory before them, with `sessions`
    open and with three times as many."""
    url = f"http://127.0.0.1:{port}"

    async def open_session():
        socket = await websockets.connect(
            f"ws://127.0.0.1:{port}/_blitnoi/session",
            subprotocols=["blitnoi.session.v1"],
            origin=url,
            max_size=None,
            ping_interval=None,
            compression=None,
        )
        transport = protocol.SessionTransport(socket, url)
        await transport.hello(30)
        for _ in range(1 + reruns):
            await transport.run([], 120)
        return transport

    # A few sessions first: the app's imports and caches are the process's,
    # not a session's.
    users = [await open_session() for _ in range(3)]
    await asyncio.sleep(SETTLE_SECONDS)
    baseline = anonymous_bytes(pid)
    users += [await open_session() for _ in range(sessions)]
    await asyncio.sleep(1)
    first = anonymous_bytes(pid)
    users += [await open_session() for _ in range(2 * sessions)]
    await asyncio.sleep(1)
    total = anonymous_bytes(pid)
    for user in users:
        await user.close()
    return baseline, first, total


def measure(app: str, sessions: int, reruns: int) -> dict:
    script = common.BENCH_DIR / "apps" / f"{app}.py"
    port = common.free_port()
    command = [
        sys.executable, "-m", "blitnoi", "run", str(script),
        "--server.address", "127.0.0.1", "--server.port", str(port),
        *common.SERVER_OPTIONS,
    ]  # fmt: skip
    process = subprocess.Popen(
        command, cwd=script.parent, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT
    )
    try:
        deadline = time.monotonic() + 90
        while True:
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/_stcore/health", timeout=1
                ):
                    break
            except OSError:
                if process.poll() is not None or time.monotonic() > deadline:
                    raise SystemExit("The server did not start.") from None
                time.sleep(0.05)
        baseline, first, total = asyncio.run(drive(port, sessions, reruns, process.pid))
    finally:
        process.terminate()
        process.wait(30)
    return {
        "app": app,
        "sessions": 3 * sessions,
        "reruns": reruns,
        "baseline_bytes": baseline,
        "first_sessions_bytes": (first - baseline) / sessions,
        "per_session_bytes": (total - first) / (2 * sessions),
        "total_bytes": total,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--apps", nargs="+", default=["hello", "widgets", "dashboard", "dataframe"]
    )
    parser.add_argument("--sessions", type=int, default=100)
    parser.add_argument("--reruns", type=int, default=4)
    parser.add_argument("--json", type=Path, help="where to write the results")
    args = parser.parse_args()

    print(
        f"{'app':10}  {'baseline':>9}  {'per session':>12}  "
        f"{'total, ' + str(3 * args.sessions) + ' open':>16}"
    )
    results = []
    for app in args.apps:
        result = measure(app, args.sessions, args.reruns)
        results.append(result)
        print(
            f"{result['app']:10}  "
            f"{result['baseline_bytes'] / 2**20:6.1f} MB  "
            f"{result['per_session_bytes'] / 1024:8.1f} KiB  "
            f"{result['total_bytes'] / 2**20:13.1f} MB",
            flush=True,
        )
    if args.json:
        args.json.write_text(json.dumps(results, indent=1), encoding="utf-8")
        print(f"\nResults saved to {args.json}")


if __name__ == "__main__":
    main()
