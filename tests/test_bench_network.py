# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The benchmarks beyond loopback: network profiles for bench/shape.sh, the
servers' cores, deployed servers reached under a path, and the suite's plan
against them (bench/README.md, "Beyond loopback")."""

import argparse
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))
common = pytest.importorskip("common")
shaping = pytest.importorskip("shaping")
run_all = pytest.importorskip("run_all")


@pytest.mark.parametrize(
    ("text", "rtt", "down", "up", "label"),
    [
        ("0", 0, None, None, "loopback"),
        ("50", 50, None, None, "50 ms"),
        ("20:100", 20, 100, 100, "20 ms, 100/100 Mbit/s"),
        ("120:5:1", 120, 5, 1, "120 ms, 5/1 Mbit/s"),
    ],
)
def test_a_profile_is_a_round_trip_and_rates_down_and_up(text, rtt, down, up, label):
    profile = shaping.Profile.parse(text)
    assert (profile.rtt_ms, profile.down_mbit, profile.up_mbit) == (rtt, down, up)
    assert profile.label == label
    assert shaping.Profile.parse(profile.key) == profile


def test_a_profile_has_at_most_three_parts():
    with pytest.raises(ValueError, match="RTT"):
        shaping.Profile.parse("1:2:3:4")


def test_the_servers_cores_are_listed_or_ranged(monkeypatch):
    monkeypatch.delenv(common.SERVER_CPUS_VARIABLE, raising=False)
    assert common.server_cpus() is None
    monkeypatch.setenv(common.SERVER_CPUS_VARIABLE, "16,17,20-22")
    assert common.server_cpus() == {16, 17, 20, 21, 22}


def test_servers_listen_on_the_address_the_benchmarks_name(monkeypatch):
    monkeypatch.delenv(common.ADDRESS_VARIABLE, raising=False)
    assert common.server_address() == "127.0.0.1"
    monkeypatch.setenv(common.ADDRESS_VARIABLE, shaping.SHAPED_ADDRESS)
    command = common.Framework("blitnoi").server_command(Path("app.py"), 8501)
    assert command[command.index("--server.address") + 1] == "127.0.0.2"


def test_a_deployed_server_streams_under_its_app_s_path():
    url = "https://bench.osc-fr1.scalingo.io/hello"
    server = common.Server(common.Framework("streamlit"), None, url, None)
    assert server.stream_url == "wss://bench.osc-fr1.scalingo.io/hello/_stcore/stream"
    assert common.monitor_of(server) is None
    blitnoi = common.Server(common.Framework("blitnoi"), None, url, None)
    assert blitnoi.stream_url.endswith("/hello/_blitnoi/session")


def test_against_deployments_the_suite_measures_through_the_network_only():
    steps = run_all.plan(False, remote=True)
    benches = {step[0] for step in steps}
    assert benches == {"bench_page_load.py", "bench_load.py", "bench_ramp.py"}
    # App by app, so that each deployment switches apps once; the ramp-up
    # right after its app's page display.
    apps = [step[step.index("--app") + 1] for step in steps if "--app" in step]
    assert apps == sorted(apps)
    ramp = next(i for i, step in enumerate(steps) if step[0] == "bench_ramp.py")
    assert steps[ramp - 1][steps[ramp - 1].index("--app") + 1] == run_all.RAMP_APP


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({}, ""),
        ({"remote": "targets.json"}, "remote"),
        ({"network": shaping.Profile.parse("30:100:20")}, "net-30-100-20"),
        ({"server_cpus": "16,17", "cpu_mhz": 2000}, "cpus2-2000mhz"),
    ],
)
def test_a_run_s_directory_says_where_the_servers_ran(monkeypatch, options, expected):
    if "server_cpus" in options:
        monkeypatch.setenv(common.SERVER_CPUS_VARIABLE, options["server_cpus"])
    args = argparse.Namespace(
        **(
            {"remote": None, "network": None, "server_cpus": None, "cpu_mhz": None}
            | options
        )
    )
    assert run_all.where(args) == expected
