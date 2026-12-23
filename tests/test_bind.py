# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Widgets bound to query parameters, in-process."""

import pytest

from blitnoi._query_params import (
    QueryParams,
    coerce_value_for_query_url,
    parse_url_param,
)
from blitnoi._state import PersistedWidgetTracker, _sanitize_url_array


def test_url_values_become_widget_values():
    assert parse_url_param("true", "bool_value") is True
    assert parse_url_param(["1", "2.5"], "double_array_value") == [1.0, 2.5]
    assert parse_url_param(["x", "", "y"], "string_array_value") == ["x", "y"]
    assert parse_url_param("", "string_array_value") == []
    assert parse_url_param(["2024-01-02"], "double_array_value") == [1704153600000000.0]


def test_widget_values_become_url_values():
    assert coerce_value_for_query_url(True, "bool_value") == "true"
    assert coerce_value_for_query_url([2.0, 8.5], "double_array_value") == ["2", "8.5"]
    assert coerce_value_for_query_url(3.0, "double_value") == "3.0"


def test_url_lists_keep_what_the_widget_takes():
    assert _sanitize_url_array(
        ["a", "z", "a"], valid_options=["a"], max_length=None
    ) == ["a"]
    assert _sanitize_url_array(["a"], valid_options=["a"], max_length=None) is None


def test_bound_parameters_cannot_be_set_directly():
    params = QueryParams()
    params.bind_widget("k", "$$ID-x-k", "string_value", "hash")

    with pytest.raises(Exception, match="bound to a widget"):
        params["k"] = "v"


def test_page_scoped_values_go_with_their_page():
    tracker = PersistedWidgetTracker()
    tracker.register("w", "k", "page", "page1")

    assert tracker.should_preserve("w", "page1")
    assert not tracker.should_preserve("w", "page2")
    assert tracker.mark_page_switch_drops(
        "page2", {"w": "k"}, is_exempt=lambda _: False, is_stale=lambda _: True
    ) == ["k"]
    assert tracker.take_pending_drop("w", "k", "page2", is_bound=False)
