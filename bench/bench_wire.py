# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""What an app puts on the wire with Blitnoï's session protocol: the bytes
a first run, a rerun that changes nothing and a move of the app's slider
cost, down and up.

    uv run --group bench python bench/bench_wire.py
    uv run --group bench python bench/bench_wire.py --apps dataframe charts \\
        --variants session --json wire.json

The bytes are counted on TCP, through a forwarding proxy on the loopback,
so that they include WebSocket framing, permessage-deflate and the HTTP
requests of the session protocol's payloads, headers and all. The client
fetches payloads over HTTP, with the encodings httpx accepts (Brotli when
the `brotli` package is there, as a browser does over HTTPS), and as
through a proxy (`Via`): to a browser on its own machine the server sends
payloads as they are.

The variant `session` offers no compression of the socket, as a browser on
the server's own machine gets it by default; `session+deflate` sets
`server.enableWebsocketCompression`, which compresses for any browser that
offers it, as the default does for a browser elsewhere.

Latencies are minima over the reruns, on the loopback: they tell what a
variant costs the server, not what a network makes of the bytes.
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
import psutil
import websockets

VARIANTS: dict[str, tuple[str, ...]] = {
    "session": (),
    "session+deflate": ("--server.enableWebsocketCompression", "true"),
}
PHASES = ("first", "rerun", "slider")


class Counter:
    """The bytes that went each way through the proxy."""

    def __init__(self) -> None:
        self.down = 0
        self.up = 0

    def snapshot(self) -> tuple[int, int]:
        return self.down, self.up


async def proxy(port: int, target: int, counter: Counter) -> asyncio.Server:
    """Forwards the loopback's `port` to `target`, counting what passes."""

    async def pipe(reader, writer, down: bool) -> None:
        try:
            while data := await reader.read(65536):
                if down:
                    counter.down += len(data)
                else:
                    counter.up += len(data)
                writer.write(data)
                await writer.drain()
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            writer.close()

    async def handle(client_reader, client_writer) -> None:
        server_reader, server_writer = await asyncio.open_connection(
            "127.0.0.1", target
        )
        await asyncio.gather(
            pipe(client_reader, server_writer, down=False),
            pipe(server_reader, client_writer, down=True),
        )

    return await asyncio.start_server(handle, "127.0.0.1", port)


def wait_until_healthy(port: int, process: subprocess.Popen) -> None:
    deadline = time.monotonic() + 90
    while True:
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/_stcore/health", timeout=1
            ):
                return
        except OSError:
            if process.poll() is not None or time.monotonic() > deadline:
                raise SystemExit("The server did not start.") from None
            time.sleep(0.05)


async def drive(port: int, variant: str, interactions: int) -> dict:
    """Opens the app through the proxy and interacts; what was counted
    after each phase, and the latencies."""
    counter = Counter()
    proxy_port = common.free_port()
    forwarding = await proxy(proxy_port, port, counter)
    url = f"http://127.0.0.1:{proxy_port}"
    socket = await websockets.connect(
        f"ws://127.0.0.1:{proxy_port}/_blitnoi/session",
        subprotocols=["blitnoi.session.v1"],
        origin=url,
        max_size=None,
        ping_interval=None,
        compression="deflate" if variant.endswith("deflate") else None,
    )
    transport = protocol.SessionTransport(socket, url)
    # A browser elsewhere: the proxy here is on the loopback.
    transport.http.headers["Via"] = "1.1 bench-wire"
    counted = [counter.snapshot()]
    elements: list = []
    await transport.hello(30)
    await transport.run([], 60, elements)
    await asyncio.sleep(0.3)
    counted.append(counter.snapshot())
    reruns = []
    for _ in range(interactions):
        reruns.append(await transport.run([], 60))
        await asyncio.sleep(0.03)
    await asyncio.sleep(0.3)
    counted.append(counter.snapshot())
    slider = protocol.first_slider(elements)
    moves = []
    if slider is not None:
        for interaction in range(interactions):
            states = protocol.slider_states(slider, interaction, 0.1)
            moves.append(await transport.run(states, 60))
            await asyncio.sleep(0.03)
        await asyncio.sleep(0.3)
    counted.append(counter.snapshot())
    await transport.close()
    forwarding.close()
    return {"counted": counted, "reruns": reruns, "moves": moves}


def measure(app: str, variant: str, interactions: int) -> dict:
    script = common.BENCH_DIR / "apps" / f"{app}.py"
    port = common.free_port()
    command = [
        sys.executable, "-m", "blitnoi", "run", str(script),
        "--server.address", "127.0.0.1", "--server.port", str(port),
        *common.SERVER_OPTIONS, *VARIANTS[variant],
    ]  # fmt: skip
    process = subprocess.Popen(
        command, cwd=script.parent, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT
    )
    try:
        wait_until_healthy(port, process)
        driven = asyncio.run(drive(port, variant, interactions))
        memory = psutil.Process(process.pid).memory_info().rss
    finally:
        process.terminate()
        process.wait(30)
    counted, reruns, moves = driven["counted"], driven["reruns"], driven["moves"]

    def phase(index: int, count: int) -> dict:
        (down0, up0), (down1, up1) = counted[index], counted[index + 1]
        return {"down": (down1 - down0) // count, "up": (up1 - up0) // count}

    return {
        "app": app,
        "variant": variant,
        "first": phase(0, 1),
        "rerun": phase(1, interactions),
        "slider": phase(2, interactions) if moves else None,
        "rerun_min_ms": min(reruns) * 1e3,
        "slider_min_ms": min(moves) * 1e3 if moves else None,
        "rss_bytes": memory,
    }


def row(result: dict) -> str:
    cells = [f"{result['app']:10}", f"{result['variant']:16}"]
    for name in PHASES:
        phase = result[name]
        cells.append(
            f"{phase['down']:>10,} / {phase['up']:>6,}" if phase else f"{'-':>19}"
        )
    slider = result["slider_min_ms"]
    cells.append(f"{result['rerun_min_ms']:7.2f}")
    cells.append(f"{slider:7.2f}" if slider is not None else f"{'-':>7}")
    return "  ".join(cells)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--apps",
        nargs="+",
        default=["hello", "widgets", "dashboard", "dataframe", "charts", "bigdata"],
    )
    parser.add_argument(
        "--variants", nargs="+", default=list(VARIANTS), choices=list(VARIANTS)
    )
    parser.add_argument("--interactions", type=int, default=20)
    parser.add_argument("--json", type=Path, help="where to write the results")
    args = parser.parse_args()

    print(
        f"{'app':10}  {'transport':16}  {'first run, down / up':>19}  "
        f"{'rerun, down / up':>19}  {'slider, down / up':>19}  rerun ms  slider ms"
    )
    results = []
    for app in args.apps:
        for variant in args.variants:
            result = measure(app, variant, args.interactions)
            results.append(result)
            print(row(result), flush=True)
    if args.json:
        args.json.write_text(json.dumps(results, indent=1), encoding="utf-8")
        print(f"\nResults saved to {args.json}")


if __name__ == "__main__":
    main()
