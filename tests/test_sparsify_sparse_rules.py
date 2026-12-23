# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Sparse label groups produce exactly the CSS of a full position scan."""

import math

import numpy as np
import pandas as pd
import pytest

from blitnoi import _sparsify


def compare_with_full_scan(monkeypatch, frame, rows, columns):
    actual = _sparsify.rules(frame, "same", rows=rows, columns=columns)
    with monkeypatch.context() as patch:
        patch.setattr(
            _sparsify, "_rule_positions", lambda hidden: range(len(hidden) - 1)
        )
        expected = _sparsify.rules(frame, "same", rows=rows, columns=columns)
    assert actual == expected


@pytest.mark.parametrize(
    ("rows", "columns"), [(True, False), (False, True), (True, True), (False, False)]
)
@pytest.mark.parametrize(
    "runs", [[], [(0, 2)], [(98, 100)], [(0, 2), (98, 100)], [(20, 30)], [(0, 100)]]
)
def test_group_edges_and_visibility(monkeypatch, rows, columns, runs):
    outer = np.arange(100)
    for start, stop in runs:
        outer[start:stop] = outer[start]
    index = pd.MultiIndex.from_arrays([outer, np.arange(100) // 2, np.arange(100)])
    frame = pd.DataFrame(index=index, columns=index)
    compare_with_full_scan(monkeypatch, frame, rows, columns)


def test_sparse_positions_include_group_starts_and_ends():
    outer = np.arange(1000)
    outer[1] = outer[0]
    outer[-1] = outer[-2]
    index = pd.MultiIndex.from_arrays([outer, np.arange(1000)])
    hidden = _sparsify._suppressed_index(index)
    assert list(_sparsify._rule_positions(hidden)) == [0, 1, 998, 999]


def test_random_group_densities_and_levels(monkeypatch):
    rng = np.random.default_rng(5370)
    size = 300
    for levels in range(2, 7):
        for probability in (0.0, 0.01, 0.1, 0.25, 0.5, 0.9, 1.0):
            outer = np.arange(size)
            for i in range(1, size):
                if rng.random() < probability:
                    outer[i] = outer[i - 1]
            index = pd.MultiIndex(
                levels=[range(size), *[range(8) for _ in range(levels - 1)]],
                codes=[
                    outer,
                    *[rng.integers(-1, 8, size=size) for _ in range(levels - 1)],
                ],
            )
            frame = pd.DataFrame(index=index, columns=index[:20])
            compare_with_full_scan(monkeypatch, frame, True, True)


@pytest.mark.parametrize(
    "index",
    [
        pd.MultiIndex.from_arrays([[], []]),
        pd.MultiIndex.from_tuples([("a", "only")]),
        pd.MultiIndex.from_arrays([["unique", "other"], [1, 2]]),
        pd.MultiIndex(
            levels=[["same", "same", "other"], range(100)],
            codes=[[0, 1, *[2] * 98], list(range(100))],
            verify_integrity=False,
        ),
        pd.MultiIndex(
            levels=[[math.nan, "value"], range(100)],
            codes=[[0, -1, *[1] * 98], list(range(100))],
            verify_integrity=False,
        ),
    ],
)
def test_empty_unique_and_noncanonical_indexes(monkeypatch, index):
    compare_with_full_scan(
        monkeypatch, pd.DataFrame(index=index, columns=index), True, True
    )
