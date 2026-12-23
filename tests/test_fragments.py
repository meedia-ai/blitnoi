# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Fragments and st.rerun scopes, run in-process."""

from types import SimpleNamespace

import pytest

import blitnoi as bn
from blitnoi import _blitnoi
from blitnoi._fragment import FragmentStorage, _FragmentLifetime, run_fragments
from blitnoi._state import RunContext, SessionState, set_current
from blitnoi.errors import (
    StreamlitAPIException,
    StreamlitInvalidParameterTypeError,
    StreamlitMissingRequiredParameterError,
    StreamlitValueError,
)


def storage_with(*fragments: tuple[str, str | None]) -> FragmentStorage:
    storage = FragmentStorage()
    for fragment_id, parent in fragments:
        storage.register(fragment_id, lambda: None, parent_fragment_id=parent)
    return storage


def test_outer_fragments_run_first():
    storage = storage_with(("outer", None), ("inner", "outer"), ("other", None))

    assert storage.order_fragment_ids(["inner", "other", "outer"]) == [
        "other",
        "outer",
        "inner",
    ]
    assert storage.has_ancestor_in("inner", {"outer"})


def test_fragments_a_run_did_not_show_again_are_forgotten():
    storage = storage_with(("outer", None), ("kept", "outer"), ("gone", "outer"))
    before = storage.registration_sequence()
    storage.register("kept", lambda: None, parent_fragment_id="outer")

    removed = storage.clear_stale_descendants(
        "outer", storage.ids_registered_after(before)
    )

    assert removed == ["gone"]
    assert storage.contains("kept")
    storage.clear(frozenset({"outer"}))
    assert not storage.contains("kept")


def test_a_dialog_a_callback_opened_outlives_the_fragment_run():
    # A callback of a widget in `outer` opened a dialog before `outer` ran:
    # the dialog's content is inside `outer`, and its buttons rerun it.
    storage = storage_with(("outer", None), ("dialog", "outer"), ("gone", "outer"))
    context = SimpleNamespace(fragment_storage=storage, new_fragment_ids={"dialog"})

    run_fragments(context, ["outer"])

    assert storage.contains("dialog")
    assert not storage.contains("gone")


def test_a_dialog_outlives_a_rerun_of_the_fragment_that_opened_it():
    """As in Streamlit 1.66: the dialog's content is forgotten by a full run
    only, and keeps what is inside it; the stale fragments inside a forgotten
    one go with it."""
    storage = storage_with(("outer", None), ("gone", "outer"), ("gone_inner", "gone"))
    storage.register(
        "dialog",
        lambda: None,
        parent_fragment_id="outer",
        lifetime=_FragmentLifetime.FULL_APP_SCOPED,
    )
    storage.register("in_dialog", lambda: None, parent_fragment_id="dialog")
    before = storage.registration_sequence()
    storage.register("outer", lambda: None)

    removed = storage.clear_stale_descendants(
        "outer", storage.ids_registered_after(before)
    )

    assert sorted(removed) == ["gone", "gone_inner"]
    assert storage.contains("dialog")
    assert storage.contains("in_dialog")
    # A run of the dialog itself still forgets what it did not show again.
    assert storage.clear_stale_descendants("dialog", frozenset()) == ["in_dialog"]
    storage.clear(frozenset({"outer"}))
    assert not storage.contains("dialog")


def test_keys_name_fragments():
    storage = FragmentStorage()
    storage.register("a", lambda: None, target_key="charts")

    assert storage.resolve_target(["charts"]) == ["a"]
    with pytest.raises(StreamlitAPIException, match="No fragment found"):
        storage.resolve_target("tables")


@pytest.mark.parametrize(
    ("scope", "error"),
    [
        ("", StreamlitValueError),
        ([], StreamlitValueError),
        (["app"], StreamlitValueError),
        ([""], StreamlitValueError),
        (b"x", StreamlitInvalidParameterTypeError),
        (1.5, StreamlitInvalidParameterTypeError),
    ],
)
def test_rerun_scopes_are_checked_as_in_streamlit(scope, error):
    with pytest.raises(error):
        bn.rerun(scope=scope)


def test_fragments_and_dialogs_do_nothing_outside_a_run():
    calls = []

    @bn.fragment
    def part():
        calls.append("part")

    @bn.dialog("Title")
    def window():
        calls.append("window")

    assert part() is None
    assert window() is None
    assert calls == []
    with pytest.raises(StreamlitMissingRequiredParameterError):
        bn.dialog("")(lambda: None)


@pytest.mark.parametrize(
    ("position", "number"), [("center", 0), ("left", 1), ("right", 2)]
)
def test_a_dialog_takes_a_position(monkeypatch, position, number):
    """As in Streamlit 1.66, `position` places the dialog."""
    blocks = []
    build = _blitnoi.dialog
    monkeypatch.setattr(
        _blitnoi, "dialog", lambda **fields: (blocks.append(fields), build(**fields))[1]
    )

    @bn.dialog("Title", position=position)
    def window():
        bn.text("inside")

    context = RunContext(SessionState(), "page")
    context.fragment_storage = FragmentStorage()
    set_current(context)
    try:
        window()
    finally:
        set_current(None)

    assert {fields["position"] for fields in blocks} == {number}


def test_a_dialog_refuses_an_unknown_position():
    @bn.dialog("Title", position="top")
    def window():
        pass

    set_current(RunContext(SessionState(), "page"))
    try:
        with pytest.raises(StreamlitValueError, match="position"):
            window()
    finally:
        set_current(None)
