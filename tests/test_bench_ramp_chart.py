# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""bench/ramp_chart.py: one page, a ramp over time, Streamlit against
Blitnoï on each interpreter."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "bench"))

import ramp_chart


def _result(users_served: int, connect: float | None, memory: int) -> dict:
    return {
        "summary": {"users_served": users_served},
        "series": [
            {
                "seconds": second,
                "users": min(10 * second, 30),
                "open_p50_ms": 5.0,
                "connect_p50_ms": connect,
                "connect_failed": 0,
                "server_rss_bytes": memory,
            }
            for second in range(1, 6)
        ],
    }


def _record() -> dict:
    return {
        "app": "gdp-dashboard-template",
        "users": 30,
        "spawn_rate": 10,
        "think": "1,3",
        "hold": 10,
        "timeout": 30,
        "server_cpus": [16, 17],
        "cpu_mhz": 2000,
        "environment": {
            "date": "2026-11-24T14:00:00",
            "streamlit": "1.67.0",
            "blitnoi": "0.25.0",
        },
        "pythons": {
            "streamlit": "3.13.5",
            "streamlit-3.15t": "3.15.0t",
            "streamlit-nodelay": "3.13.5",
            "blitnoi": "3.13.5",
            "blitnoi-3.15t": "3.15.0t",
        },
        "frameworks": {
            "blitnoi-3.15t": _result(30, 12.0, 300_000_000),
            "blitnoi": _result(30, 10.0, 250_000_000),
            "streamlit-nodelay": _result(12, 900.0, 260_000_000),
            "streamlit-3.15t": _result(14, None, 280_000_000),
            "streamlit": _result(11, 30_000.0, 270_000_000),
        },
    }


def test_the_servers_come_streamlit_first_without_the_control():
    servers = ramp_chart.servers(_record())
    assert [(s["label"], s["python"]) for s in servers] == [
        ("Streamlit", "3.13"),
        ("Streamlit", "3.15t"),
        ("Blitnoï", "3.13"),
        ("Blitnoï", "3.15t"),
    ]
    assert [s["free"] for s in servers] == [False, True, False, True]
    # The time a user arriving waited, failed opens included; memory in MB.
    assert servers[0]["points"][0]["open"] == 30_000.0
    assert servers[2]["points"][0]["mb"] == 250.0


def test_an_older_run_falls_back_on_the_opens_that_ended():
    record = _record()
    for result in record["frameworks"].values():
        for point in result["series"]:
            del point["connect_p50_ms"], point["connect_failed"]
    assert ramp_chart.servers(record)[0]["points"][0]["open"] == 5.0


def test_the_page_stands_alone(tmp_path, monkeypatch):
    page = ramp_chart.page(_record())
    assert page.startswith("<!doctype html>")
    assert "30 users arrive, stay, then leave" in page
    assert "Streamlit 1.67.0" in page
    assert "Blitnoï 0.25.0" in page
    assert "2 cores fixed at 2 GHz" in page
    assert "protocol" not in page.lower()
    # No resource from elsewhere: it fits a web page as it is.
    assert "<script src" not in page
    assert "<link" not in page
    data = page.split("const DATA = ", 1)[1].split(";\n", 1)[0]
    assert len(json.loads(data)) == 4
    ramp = tmp_path / "ramp.json"
    ramp.write_text(json.dumps(_record()), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["ramp_chart.py", str(ramp)])
    ramp_chart.main()
    assert (tmp_path / "ramp-chart.html").read_text(encoding="utf-8") == page
