# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Forms, and where elements go on the page, run in-process.

No server runs here, so nothing reaches a browser; the tests record where
each element would go, and what the widget commands would send.
"""

from contextlib import contextmanager

import pytest

import blitnoi as bn
from blitnoi import _blitnoi
from blitnoi._state import RunContext, SessionState, set_current
from blitnoi.errors import (
    StreamlitDuplicateElementKey,
    StreamlitInvalidFormCallbackError,
    StreamlitInvalidLayoutContextError,
    StreamlitValueAssignmentNotAllowedError,
    StreamlitWidgetAlreadyInstantiatedError,
)


@contextmanager
def script_run(state=None, widget_states=()):
    """One run of a script, as the runner does it."""
    if state is None:
        state = SessionState()
    context = RunContext(state, "page")
    set_current(context)
    try:
        state.on_script_will_rerun(list(widget_states))
        yield context
        state.on_script_finished(context.widget_ids)
    finally:
        set_current(None)


@pytest.fixture
def placed(monkeypatch):
    """The delta path of each element and block sent, in order."""
    paths = []
    enqueue = _blitnoi.enqueue

    def record(delta, delta_path, fragment_id="", page_script_hash=None):
        paths.append(delta_path)
        enqueue(delta, delta_path, fragment_id, page_script_hash)

    monkeypatch.setattr(_blitnoi, "enqueue", record)
    return paths


@pytest.fixture
def sent(monkeypatch):
    """What some widget commands send to the browser, by label."""
    widgets = {}
    for name in ("button", "slider"):

        def record(widget_id, label, _build=getattr(_blitnoi, name), **fields):
            widgets[label] = {"id": widget_id, **fields}
            return _build(widget_id, label, **fields)

        monkeypatch.setattr(_blitnoi, name, record)
    return widgets


def test_elements_go_into_the_block_of_their_form(placed):
    with script_run():
        bn.text("before")
        with bn.form("f"):
            bn.text("inside")
            bn.form_submit_button()
        bn.text("after")

    assert placed == [[0, 0], [0, 1], [0, 1, 0], [0, 1, 1], [0, 2]]


def test_a_form_can_be_filled_out_of_order(placed):
    with script_run():
        form = bn.form("f")
        bn.text("outside")
        form.text("inside")
        form.form_submit_button()

    assert placed == [[0, 0], [0, 1], [0, 0, 0], [0, 0, 1]]


def test_the_element_a_command_returns_can_be_replaced(placed):
    with script_run():
        placeholder = bn.text("first")
        placeholder.text("second")
        bn.text("next")

    assert placed == [[0, 0], [0, 0], [0, 1]]


def test_widgets_belong_to_their_form(sent):
    with script_run():
        bn.slider("Outside")
        with bn.form("f"):
            bn.slider("Inside")
            bn.form_submit_button("Send")

    assert sent["Outside"]["form_id"] == ""
    assert sent["Inside"]["form_id"] == "f"
    assert sent["Send"]["form_id"] == "f"
    assert sent["Send"]["is_form_submitter"] is True
    assert sent["Send"]["id"].endswith("-FormSubmitter:f-Send")


def test_the_same_widget_can_be_in_and_out_of_a_form():
    with script_run():
        bn.slider("Same")
        with bn.form("f"):
            bn.slider("Same")
            bn.form_submit_button()


def test_a_submission_brings_the_values_and_the_click(sent):
    state = SessionState()
    calls = []

    def show():
        with bn.form("f"):
            level = bn.slider("Level", 0, 10, 5)
            submitted = bn.form_submit_button("Send", on_click=calls.append, args=(1,))
        return level, submitted

    with script_run(state):
        assert show() == (5, False)
    submission = [
        (sent["Level"]["id"], "double_array_value", [7.0]),
        (sent["Send"]["id"], "trigger_value", True),
    ]
    with script_run(state, submission):
        assert calls == [1]
        assert show() == (7, True)
        # Like Streamlit, the key given to the submit button shows.
        assert bn.session_state["FormSubmitter:f-Send"] is True


def test_forms_follow_streamlits_rules():
    with script_run():
        with bn.form("f"):
            with pytest.raises(StreamlitInvalidLayoutContextError):
                bn.button("Button")
            with pytest.raises(StreamlitInvalidFormCallbackError):
                bn.checkbox("Callback", on_change=print)
            with pytest.raises(StreamlitInvalidLayoutContextError):
                bn.form("nested")
            bn.form_submit_button()
        with pytest.raises(StreamlitInvalidLayoutContextError):
            bn.form_submit_button("Outside")
        with pytest.raises(StreamlitDuplicateElementKey):
            bn.form("f")
        with pytest.raises(StreamlitWidgetAlreadyInstantiatedError):
            bn.session_state["f"] = 1


def test_session_state_cannot_set_a_form_key():
    with script_run():
        bn.session_state["f"] = 1
        with pytest.raises(StreamlitValueAssignmentNotAllowedError):
            bn.form("f")


def test_outside_a_run_forms_do_nothing():
    with bn.form("f"):
        bn.text("inside")
        assert bn.form_submit_button() is False

    with script_run():
        bn.button("Not in a form")
