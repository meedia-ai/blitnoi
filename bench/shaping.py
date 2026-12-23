# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A slower network and a smaller machine for the benchmarks, through
bench/shape.sh, which root runs: network profiles, and what sets them."""

from __future__ import annotations

import json
import os
import shlex
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import common

# The address whose traffic bench/shape.sh slows down.
SHAPED_ADDRESS = "127.0.0.2"
# How the benchmarks run bench/shape.sh: installed for root, with a rule
# that lets this user run it without a password (see bench/shape.sh).
SHAPE_COMMAND = "sudo -n /usr/local/sbin/blitnoi-bench-shape"
SHAPE_VARIABLE = "BLITNOI_BENCH_SHAPE"


@dataclass(frozen=True)
class Profile:
    """A network: its round trip, and its rates from the server and to it,
    in Mbit/s; None for as fast as loopback."""

    rtt_ms: int
    down_mbit: int | None = None
    up_mbit: int | None = None

    @classmethod
    def parse(cls, text: str) -> Profile:
        """`50`, `50:20` or `50:20:5`: round trip, rate down, rate up."""
        parts = [int(part) for part in text.split(":")]
        if not 1 <= len(parts) <= 3:
            raise ValueError(f"a profile is RTT[:DOWN[:UP]]: {text}")
        rtt, down, up = (*parts, None, None)[:3]
        return cls(rtt, down, up if up is not None else down)

    @property
    def loopback(self) -> bool:
        return not self.rtt_ms and self.down_mbit is None

    @property
    def label(self) -> str:
        if self.loopback:
            return "loopback"
        text = f"{self.rtt_ms} ms"
        if self.down_mbit is not None:
            text += f", {self.down_mbit}/{self.up_mbit} Mbit/s"
        return text

    @property
    def key(self) -> str:
        return ":".join(
            str(part)
            for part in (self.rtt_ms, self.down_mbit, self.up_mbit)
            if part is not None
        )


def shape_command() -> list[str]:
    return shlex.split(os.environ.get(SHAPE_VARIABLE) or SHAPE_COMMAND)


def shape(*args: str) -> None:
    command = [*shape_command(), *args]
    completed = subprocess.run(command, capture_output=True, text=True, check=False)
    if completed.returncode:
        raise SystemExit(
            f"`{shlex.join(command)}` failed: {completed.stderr.strip()}\n"
            "Install bench/shape.sh for root as its header tells, or name "
            f"another way to run it with {SHAPE_VARIABLE}."
        )


def set_network(profile: Profile) -> None:
    """Slows the traffic of SHAPED_ADDRESS down to `profile`; loopback goes
    through the same queues, without delay, so that its bytes count too."""
    rates = [str(rate) for rate in (profile.down_mbit, profile.up_mbit) if rate]
    shape("net", str(profile.rtt_ms), *rates)


def fix_cpus(cpus: set[int], mhz: int) -> None:
    shape("cpu", ",".join(str(cpu) for cpu in sorted(cpus)), str(mhz))


def undo() -> None:
    shape("down")


def wire_bytes() -> tuple[int, int]:
    """The bytes the queues of bench/shape.sh passed so far, headers
    included: from SHAPED_ADDRESS, and to it."""
    output = subprocess.run(
        ["tc", "-s", "-j", "qdisc", "show", "dev", "lo"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    queues = {queue["handle"]: queue["bytes"] for queue in json.loads(output)}
    if "20:" not in queues or "30:" not in queues:
        raise SystemExit("bench/shape.sh set no network: `tc qdisc show dev lo`")
    return queues["20:"], queues["30:"]


def connect_rtt(address: str, port: int, samples: int = 15) -> dict[str, float]:
    """Times of a TCP connection, which waits for one round trip: what the
    network adds, measured."""
    times = []
    for _ in range(samples):
        start = time.perf_counter()
        with socket.create_connection((address, port), timeout=10):
            times.append(time.perf_counter() - start)
    return common.summarize(times)


def keep_clients_off(cpus: set[int] | None) -> None:
    """Runs this process, and the browsers and clients it starts, on the
    cores the servers do not have, so that they never compete: nor on the
    cores that share a cache below the last level with them, a hyperthread
    or, on an i7-14700F, the four E-cores of an L2."""
    if cpus:
        os.sched_setaffinity(0, set(range(os.cpu_count() or 1)) - cache_mates(cpus))


def _cpu_list(text: str) -> set[int]:
    """The cores of a kernel CPU list, as 0-3,8."""
    cpus: set[int] = set()
    for part in text.strip().split(","):
        if part:
            first, _, last = part.partition("-")
            cpus.update(range(int(first), int(last or first) + 1))
    return cpus


def cache_mates(cpus: set[int]) -> set[int]:
    """`cpus` and the cores that share a cache with one of them, the last
    level left out: the whole machine shares that one."""
    mates = set(cpus)
    for cpu in cpus:
        caches = Path(f"/sys/devices/system/cpu/cpu{cpu}/cache")
        for cache in caches.glob("index*"):
            try:
                level = int((cache / "level").read_text(encoding="utf-8"))
                if level < 3:
                    mates |= _cpu_list(
                        (cache / "shared_cpu_list").read_text(encoding="utf-8")
                    )
            except (OSError, ValueError):
                continue
    return mates
