# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The ramp-up of bench/bench_ramp.py, up and down: how the users' events
become a curve against the users there, and the load Locust is given."""

import argparse
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

BENCH = Path(__file__).resolve().parents[1] / "bench"
sys.path.insert(0, str(BENCH))
ramp = pytest.importorskip("bench_ramp")


def _args(**changes) -> argparse.Namespace:
    values = {"users": 20, "spawn_rate": 10, "hold": 2, "down": 2, "band": 10}
    return argparse.Namespace(**(values | changes))


def _events() -> list:
    """20 users arrive in 2 s, stay 2 s, leave in 2 s; a newcomer opens the
    app at the bottom. One open fails on the way up."""
    events = []
    for index in range(20):
        user = f"u{index}"
        arrival = index / 10
        events.append((arrival, "start", user, None, True))
        events.append((arrival + 0.05, "open", user, 50.0, True))
        events.append((arrival + 1.0, "interaction", user, 20.0, True))
        events.append((4.0 + index / 10, "stop", user, None, True))
    # It began at 1.05 s, with 20 users there, and failed 0.5 s later.
    events.append((1.55, "open", "u5", 500.0, False))
    events.append((6.5, "open", "newcomer", 10.0, True))
    events.append((7.0, "open", "newcomer", 12.0, True))
    return sorted(events)


def _ramp(args: argparse.Namespace):
    seconds = ramp.seconds_of(_events(), ramp.ramp_seconds(args))
    samples = [
        {"time": float(second), "server_rss_bytes": 100 + second}
        for second in range(1, 9)
    ]
    series = ramp.series_of(seconds, samples, 0.0)
    return seconds, series


def test_the_descent_adds_the_way_down_and_the_bottom():
    assert ramp.ramp_seconds(_args()) == 2 + 2 + 2 + 2
    assert ramp.ramp_seconds(_args(down=None)) == 2 + 2


def test_the_curve_tells_the_way_up_from_the_way_down():
    args = _args()
    seconds, series = _ramp(args)
    curve = ramp.curve_of(seconds, series, args)
    up = {band["users"]: band for band in curve if band["way"] == "up"}
    down = {band["users"]: band for band in curve if band["way"] == "down"}
    # The failed open counts for the time the user waited for it, in the
    # band where it began.
    assert up[20]["failed_opens"] == 1
    assert up[20]["open_p95_ms"] == 500.0
    assert up[10]["failed_opens"] == 0
    # With no user left, only the newcomer connects.
    assert down[0]["opens"] == 2
    assert down[0]["open_p50_ms"] == 10.0
    assert down[0]["server_rss_bytes"] is not None


def test_the_summary_compares_the_bottom_with_the_start():
    args = _args()
    seconds, series = _ramp(args)
    summary = ramp.summarize(seconds, series, args)
    assert summary["failures_on_the_way_down"] == 0
    assert summary["open_p50_ms_at_the_start"] == 50.0
    assert summary["open_p50_ms_at_the_bottom"] == 10.0
    # The users at the top are those before the descent, not at the end.
    assert summary["users_with_a_session_at_the_top"] == 19
    assert summary["server_memory_bytes_at_the_bottom"] == 108


def test_without_a_descent_the_summary_says_nothing_of_it():
    args = _args(down=None)
    seconds, series = _ramp(args)
    assert "open_p50_ms_at_the_bottom" not in ramp.summarize(seconds, series, args)


def test_locust_gets_the_newcomer_and_the_shape_only_with_a_descent():
    check = (
        "import locust_ramp as r\n"
        "down = hasattr(r, 'UpAndDown')\n"
        "assert [t.__name__ for t in r.AppUser.tasks] == ['interact']\n"
        "if down:\n"
        "    assert [t.__name__ for t in r.Newcomer.tasks] == ['probe']\n"
        "    shape = r.UpAndDown()\n"
        "    shape.get_run_time = lambda: 1.0\n"
        "    assert shape.tick() == (21, 10.0)\n"
        "    shape.get_run_time = lambda: 5.0\n"
        "    assert shape.tick() == (1, 10.0)\n"
        "    shape.get_run_time = lambda: 9.0\n"
        "    assert shape.tick() is None\n"
        "print(down)\n"
    )
    environment = os.environ | {"PYTHONPATH": str(BENCH)}
    # Not imported here: locust patches the interpreter with gevent, which
    # hangs a test process whose other threads are running.
    if importlib.util.find_spec("locust") is None:
        pytest.skip("locust is not installed")
    for down, expected in ((None, "False"), ("3", "True")):
        env = dict(environment)
        env.pop("BLITNOI_RAMP_DOWN", None)
        if down:
            env |= {
                "BLITNOI_RAMP_DOWN": down,
                "BLITNOI_RAMP_USERS": "20",
                "BLITNOI_RAMP_SPAWN_RATE": "10",
                "BLITNOI_RAMP_HOLD": "2",
            }
        done = subprocess.run(
            [sys.executable, "-c", check],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0, done.stderr
        assert done.stdout.strip().endswith(expected)
