# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The real apps' benchmark (bench/suite.py): how the parts share the run,
and the budget past which a benchmark starts nothing new."""

import sys
from pathlib import Path

import pytest

BENCH = Path(__file__).resolve().parents[1] / "bench"
sys.path.insert(0, str(BENCH))
suite = pytest.importorskip("suite")
common = pytest.importorskip("common")


def test_the_parts_share_the_run_in_proportion_to_their_estimates():
    parts = suite.parts()
    shares = suite.budgets(parts, 90)
    assert sum(shares) == pytest.approx(90)
    estimates = [p.minutes for p in parts]
    assert [s / e for s, e in zip(shares, estimates, strict=True)] == pytest.approx(
        [90 / sum(estimates)] * len(parts)
    )


def test_the_parts_are_estimated_within_the_run():
    assert sum(p.minutes for p in suite.parts()) <= 90


def test_without_a_budget_nothing_is_left_out():
    budget = common.Budget(None)
    assert not budget.spent("an app")
    assert budget.skipped == []


def test_past_its_budget_a_benchmark_names_what_it_leaves_out(capsys):
    budget = common.Budget(0)
    assert budget.spent("an app")
    assert budget.spent("another")
    assert budget.skipped == ["an app", "another"]
    assert "Out of time: an app left out" in capsys.readouterr().err


def test_within_its_budget_nothing_is_left_out():
    budget = common.Budget(10)
    assert not budget.spent("an app")
    assert budget.skipped == []


def test_a_network_part_needs_tc_on_the_path(monkeypatch):
    chosen = suite.parts()
    monkeypatch.setenv("PATH", "/nowhere")
    assert suite.missing_tools(chosen) == ["tc"]
    near = [p for p in chosen if p.name == "near"]
    assert suite.missing_tools(near) == []
