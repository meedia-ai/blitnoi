# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The report of a run of bench/suite.py (bench/suite_report.py): two
pages, User experience and Scalability, from the results of its parts."""

import copy
import json
import sys
from pathlib import Path

import pytest

BENCH = Path(__file__).resolve().parents[1] / "bench"
sys.path.insert(0, str(BENCH))
report = pytest.importorskip("suite_report")
from test_bench_apps import _record, _result  # noqa: E402


def _apps(network: str | None = None) -> dict:
    record = _record()
    record["network"] = network
    record["memory_crowd"] = 323
    return record


def _data(network: str | None = None) -> dict:
    record = _apps(network)
    record["apps"] = {
        "support-tickets-template": _result(0.040, 0.110),
        "support-tickets-template@100000": _result(1.4, 14.6),
    }
    for result in record["apps"].values():
        result["source"] = "https://github.com/streamlit/support-tickets-template at 0"
    return record


def _capacity() -> dict:
    def served(users, saturated=True):
        return {
            "users": {"n": 1, "median": users},
            "saturated": saturated,
            "alone_seconds": 0.012,
            "predicted_users": users * 0.9,
            "client_cpu": 0.04,
            "last": {
                "interactions_per_second": users / 3,
                "server_cpu": 1.0,
                "median": 0.8,
                "cpu_seconds_per_interaction": 0.012,
            },
        }

    return {
        "environment": _record()["environment"],
        "apps": {
            "gdp-dashboard-template": {
                "source": "https://github.com/streamlit/gdp-dashboard-template at 0",
                "frameworks": {
                    "streamlit": served(15),
                    "blitnoi": served(279),
                },
            }
        },
        "runs": 1,
        "think_seconds": 2.0,
        "hold_seconds": 8.0,
        "limit_seconds": 1.0,
        "arrival_rate": 5.0,
    }


def _ramp() -> dict:
    def server(served, connect, memory, failures=0):
        curve = [
            {
                "way": way,
                "users": users,
                "opens": 10,
                "failed_opens": 0,
                "open_p50_ms": connect * (1 + users / 100),
                "server_rss_bytes": memory + users * 2**20,
            }
            for way in ("up", "down")
            for users in (0, 100, 200, 300)
        ]
        return {
            "summary": {
                "users_served": served,
                "failures": failures,
                "failures_on_the_way_down": 0,
                "open_p50_ms_at_the_start": connect,
                "open_p50_ms_at_the_bottom": connect,
                "top_p95_ms": 900.0,
                "server_memory_bytes_at_the_start": memory,
                "peak_server_memory_bytes": memory + 300 * 2**20,
                "server_memory_bytes_at_the_bottom": memory + 10 * 2**20,
            },
            "curve": curve,
        }

    return {
        "environment": _record()["environment"] | {"streamlit": "1.67.0"},
        "app": "gdp-dashboard-template",
        "source": "https://github.com/streamlit/gdp-dashboard-template at 0",
        "users": 300,
        "spawn_rate": 10,
        "hold": 10,
        "down": 10,
        "band": 25,
        "saturation_ms": 1000.0,
        "pythons": {
            "streamlit": "3.13.5",
            "blitnoi": "3.13.5",
            "blitnoi-3.15t": "3.15.0t",
        },
        "frameworks": {
            "streamlit": server(11, 1300.0, 220 * 2**20, failures=138),
            "blitnoi": server(220, 40.0, 200 * 2**20),
            "blitnoi-3.15t": server(230, 50.0, 290 * 2**20),
        },
    }


def _run(directory: Path, parts: dict[str, dict | None], skipped=()) -> Path:
    suite = {
        "commit": "abc1234",
        "started": "2026-11-20T04:12:52+00:00",
        "server_cpus": "16,17",
        "cpu_mhz": 2000,
        "minutes": 54.7,
        "parts": [],
    }
    for name, record in parts.items():
        done = {"part": name, "exit": 0 if record else 1, "skipped": []}
        if record:
            (directory / f"{name}.json").write_text(
                json.dumps(record), encoding="utf-8"
            )
            done["results"] = f"{name}.json"
        done["skipped"] = [what for part, what in skipped if part == name]
        suite["parts"].append(done)
    (directory / "suite.json").write_text(json.dumps(suite), encoding="utf-8")
    return directory


def _whole(directory: Path) -> Path:
    network = "50 ms, 20/5 Mbit/s"
    return _run(
        directory,
        {
            "near": _apps(),
            "network": _apps(network),
            "data": _data(),
            "data-network": _data(network),
            "capacity": _capacity(),
            "ramp": _ramp(),
        },
        skipped=[("near", "Interactive-Data-Explorer")],
    )


def test_a_run_makes_one_page_per_benchmark(tmp_path):
    written = report.write(_whole(tmp_path), printed=False)
    assert [path.name for path in written] == [
        "user-experience.html",
        "scalability.html",
    ]
    for path in written:
        page = path.read_text(encoding="utf-8")
        assert page.startswith("<!doctype html>")
        # Each page links to the other, and gives the command again.
        assert (
            'href="user-experience.html"' in page or 'href="scalability.html"' in page
        )
        assert "python bench/suite.py --server-cpus 16,17 --cpu-mhz 2000" in page


def test_the_user_experience_page_has_its_categories(tmp_path):
    run = report.Run(_whole(tmp_path))
    page = report.user_experience(run)
    assert "Benchmark 1 of 2 · User experience" in page
    assert "1. Responsiveness: each click, near the server" in page
    assert "2. Through a network of 50 ms, 20/5 Mbit/s" in page
    assert "3. As the data grows" in page
    assert "Which of Blitnoï's two protocols" not in page
    # 14.6 s against 1.4 s at 100,000 rows.
    assert "With 100,000 rows, through the network, Blitnoï answers sooner by" in page
    assert "100,000 rows" in page
    assert "Interactive-Data-Explorer, near the server" in page


def test_the_scalability_page_leads_with_the_users_a_server_holds(tmp_path):
    run = report.Run(_whole(tmp_path))
    page = report.scalability(run)
    assert "Benchmark 2 of 2 · Scalability" in page
    assert "Blitnoï holds ×19 as many users as Streamlit" in page
    assert "against 15 for Streamlit" in page
    assert "1. Capacity: users per server" in page
    assert "2. Ramp-up and down: 300 users, then none" in page
    assert "3. Footprint: CPU and memory per user" in page
    assert "4. What a server sends" in page
    assert "Endurance over hours (bench_soak.py)" in page


def test_a_run_with_parts_missing_still_makes_both_pages(tmp_path):
    run_directory = _run(tmp_path, {"near": _apps(), "network": None, "capacity": None})
    run = report.Run(run_directory)
    experience, scalability = report.user_experience(run), report.scalability(run)
    assert "2. Through a network" not in experience
    assert "3. As the data grows" not in experience
    assert "1. Capacity" not in scalability
    assert "all of capacity (exit 1)" in scalability
    assert "Ramp-up and down" not in scalability
    assert "Robustness, category 5, is not in this run" in scalability
    assert "3. Footprint: CPU and memory per user" in scalability


def test_a_first_visit_not_measured_leaves_its_tile_out(tmp_path):
    near = _apps()
    timed = copy.deepcopy(near)
    for result in timed["apps"].values():
        for figures in result["frameworks"].values():
            figures["open_seconds"] = {"median": 1.0}
        result["frameworks"]["streamlit"]["open_seconds"] = {"median": 2.0}
    without = report.user_experience(report.Run(_run(tmp_path, {"near": near})))
    assert "The first page is ready sooner by" not in without
    (tmp_path / "timed").mkdir()
    timed_page = report.user_experience(
        report.Run(_run(tmp_path / "timed", {"near": timed}))
    )
    assert "The first page is ready sooner by" in timed_page


def test_a_run_of_when_blitnoi_had_two_protocols_still_makes_both_pages(tmp_path):
    # Its results have a third framework, blitnoi-session, which the pages
    # leave out but in the ramp-up, where each server has its panels.
    near, ramp = _apps(), _ramp()
    for result in near["apps"].values():
        result["frameworks"]["blitnoi-session"] = result["frameworks"]["blitnoi"]
    ramp["pythons"]["blitnoi-session"] = "3.13.5"
    ramp["frameworks"]["blitnoi-session"] = ramp["frameworks"]["blitnoi"]
    run = report.Run(_run(tmp_path, {"near": near, "ramp": ramp}))
    assert "1. Responsiveness" in report.user_experience(run)
    page = report.scalability(run)
    assert "Blitnoï, session protocol <small>Python 3.13" in page
    assert "Blitnoï, session protocol on 3.13: 220" in page


def test_a_chain_of_one_unit_writes_it_once():
    assert report._chain(["11 KiB", "2 KiB", "2 KiB"]) == "11 → 2 → 2 KiB"
    assert report._chain(["3.3 MiB", "619 KiB"]) == "3.3 MiB → 619 KiB"


def test_the_ramp_shows_each_server_up_and_down(tmp_path):
    page = report.scalability(report.Run(_whole(tmp_path)))
    # One panel per server and measure, named by framework and Python.
    assert page.count('<figure class="panel">') == 2 * 3
    for name in (
        "Streamlit 1.67.0 <small>Python 3.13",
        "Blitnoï <small>Python 3.13",
        "Blitnoï <small>Python 3.15t",
    ):
        assert name in page
    assert "users leaving" in page
    assert 'stroke-dasharray="4 3"' in page
    assert "Users served in the ramp-up to 300" in page
    assert "against 11 for Streamlit" in page
    # Memory, start → peak → end.
    assert "200 → 500 → 210 MB" in page
    # The way down: each server connects as fast as at the start again,
    # and keeps some of the memory the ramp took.
    assert "Once the users have left, each of these servers connects" in page
    assert "Blitnoï on 3.13 10 of 300 MB" in page
    assert "Blitnoï on 3.15t: 230" in page


def test_one_pdf_prints_both_benchmarks_on_axes_from_zero(tmp_path):
    run = report.Run(_whole(tmp_path))
    printed = report.both(run)
    assert printed.index("1. Responsiveness") < printed.index('class="next"')
    assert printed.index('class="next"') < printed.index("1. Capacity")
    assert "logarithmic" not in printed
    high, ticks = pytest.importorskip("brief")._scale([0.0138, 0.154], 0.001)
    assert ticks[0] == 0
    assert high == ticks[-1] >= 0.154
