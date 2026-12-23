# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The capacity benchmark on real apps (bench/bench_capacity.py): its
levels, when a server keeps up, and the users it is said to serve."""

import argparse
import sys
from pathlib import Path

import pytest

BENCH = Path(__file__).resolve().parents[1] / "bench"
sys.path.insert(0, str(BENCH))
capacity = pytest.importorskip("bench_capacity")


def _level(users, median, *, failures=0, opening=0, interactions=50, cpu=0.1):
    return {
        "users": users,
        "interactions": interactions,
        "median": median,
        "p95": median * 2,
        "failures": failures,
        "opening": opening,
        "interactions_per_second": interactions / 20,
        "cpu_seconds_per_interaction": cpu,
        "server_cpu": 1.0,
        "client_cpu": 0.05,
    }


def test_the_crowd_grows_by_half_up_to_the_most_asked_for():
    assert capacity.levels(30) == [1, 2, 3, 4, 6, 9, 14, 21, 30]
    assert capacity.levels(1) == [1]


def test_a_server_keeps_up_while_load_adds_less_than_the_limit():
    assert capacity.kept_up(_level(10, 1.05), base=0.1, limit=1.0)
    assert not capacity.kept_up(_level(10, 1.2), base=0.1, limit=1.0)
    # An app that is slow for one user is not saturated by one user.
    assert capacity.kept_up(_level(1, 2.5), base=2.5, limit=1.0)
    assert not capacity.kept_up(_level(10, 0.2, failures=1), base=0.1, limit=1.0)
    assert not capacity.kept_up(_level(10, 0.2, opening=3), base=0.1, limit=1.0)
    assert not capacity.kept_up(_level(10, 0.0, interactions=0), base=0.1, limit=1.0)


def test_the_users_served_are_where_the_median_crosses_the_limit():
    done = [_level(1, 0.1), _level(10, 0.1), _level(20, 0.6), _level(30, 1.6)]
    result = capacity.served(done, limit=1.0)
    # The limit is 1.1 s: halfway between 0.6 s at 20 and 1.6 s at 30.
    assert (result["users"], result["saturated"]) == (25, True)
    assert result["last"]["users"] == 20


def test_users_who_fail_leave_the_last_level_that_held():
    done = [_level(1, 0.1), _level(20, 0.3), _level(30, 0.4, failures=4)]
    assert capacity.served(done, limit=1.0)["users"] == 20
    done = [_level(1, 0.1), _level(20, 0.3), _level(30, 0.0, opening=9)]
    assert capacity.served(done, limit=1.0)["users"] == 20


def test_a_server_that_kept_up_to_the_end_serves_at_least_that():
    done = [_level(1, 0.1), _level(20, 0.3), _level(30, 0.4)]
    result = capacity.served(done, limit=1.0)
    assert (result["users"], result["saturated"]) == (30, False)
    assert capacity.served([], limit=1.0)["users"] == 0


def test_one_core_predicts_the_users_from_the_cpu_of_an_interaction():
    # A user comes back every 2.1 s, and each time costs 0.1 s of CPU.
    assert capacity.predicted(_level(20, 0.1), think=2.0) == pytest.approx(21)
    assert capacity.predicted(None, think=2.0) is None
    assert capacity.predicted(_level(20, 0.1, cpu=None), think=2.0) is None


def test_an_interaction_still_under_way_past_the_limit_counts():
    level = capacity.level_of(
        8,
        took=[0.2, 0.3],
        late=[4.0, 5.0, 6.0],
        failures=0,
        opening=0,
        seconds=10.0,
        cpu_seconds=1.0,
        client_cpu_seconds=0.5,
    )
    assert (level["interactions"], level["late"]) == (2, 3)
    assert level["median"] == 4.0
    assert level["interactions_per_second"] == pytest.approx(0.2)
    assert level["cpu_seconds_per_interaction"] == pytest.approx(0.5)


def test_a_ratio_is_a_floor_when_only_streamlit_saturated():
    args = argparse.Namespace(limit=1.0, think=2.0)
    held = [_level(1, 0.1), _level(40, 0.2)]
    gave_up = [_level(1, 0.1), _level(10, 0.2), _level(20, 2.2)]
    summary = capacity.summarize({"streamlit": [gave_up], "blitnoi": [held]}, args)
    ratio = summary["comparisons"]["blitnoi vs streamlit"]
    assert ratio["at_least"]
    assert ratio["median"] == pytest.approx(40 / 14)
    assert summary["frameworks"]["blitnoi"]["predicted_users"] == pytest.approx(22)
    # Nothing to say when Streamlit itself kept up to the end.
    summary = capacity.summarize({"streamlit": [held], "blitnoi": [held]}, args)
    assert summary["comparisons"] == {}
