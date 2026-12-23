# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Callbacks must not force unrelated widget values before the script runs."""

import pytest

from blitnoi._state import SessionState, WidgetMetadata, _Serialized


@pytest.mark.parametrize(
    ("disabled", "callback"), [(False, None), (True, lambda: None)]
)
def test_inactive_callbacks_leave_values_lazy(disabled, callback):
    state = SessionState()
    reads = []
    state._metadata["$$ID-test-widget"] = WidgetMetadata(
        "$$ID-test-widget",
        lambda value: reads.append(value) or value,
        "string_value",
        disabled=disabled,
        callback=callback,
    )
    state.on_script_will_rerun([("$$ID-test-widget", "string_value", "new")])
    assert reads == []
    assert isinstance(state._new_widget_state["$$ID-test-widget"], _Serialized)
    assert state._widget_value("$$ID-test-widget") == "new"
    assert reads == ["new"]


def test_active_callbacks_still_read_and_compare_before_running():
    state = SessionState()
    events = []
    state._metadata["$$ID-test-widget"] = WidgetMetadata(
        "$$ID-test-widget",
        lambda value: events.append("read") or value,
        "string_value",
        callback=lambda: events.append("callback"),
    )
    state.on_script_will_rerun([("$$ID-test-widget", "string_value", "new")])
    assert events == ["read", "callback"]
    events.clear()
    state.on_script_will_rerun([("$$ID-test-widget", "string_value", "new")])
    assert events == ["read"]


def test_incoming_values_normalize_on_demand_with_previous_widget_metadata():
    state = SessionState()
    reads = []
    widget_id = "$$ID-required-pills"
    state._metadata[widget_id] = WidgetMetadata(
        widget_id,
        lambda value: reads.append(value) or (value[0] if value else "M"),
        "string_array_value",
        serializer=lambda value: [value],
    )
    state.on_script_will_rerun([(widget_id, "string_array_value", [])])
    assert reads == []
    assert state.incoming_value(widget_id, "string_value") is None
    assert reads == []
    assert state.incoming_value(widget_id, "string_array_value") == ["M"]
    assert state.incoming_value(widget_id, "string_array_value") == ["M"]
    assert reads == [[]]
