# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The sidebar and layout containers, run in-process.

No server runs here, so nothing reaches a browser; the tests record where
each element and block would go.
"""

from contextlib import contextmanager

import pytest

import blitnoi as bn
from blitnoi import _blitnoi
from blitnoi._state import RunContext, SessionState, set_current
from blitnoi.errors import (
    StreamlitDuplicateElementKey,
    StreamlitIncompatibleParametersError,
    StreamlitInvalidColumnSpecError,
    StreamlitInvalidParameterTypeError,
    StreamlitMissingRequiredParameterError,
    StreamlitValueError,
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


def test_the_sidebar_is_a_root_container_of_its_own(placed):
    with script_run():
        bn.text("main")
        bn.sidebar.text("side")
        with bn.sidebar:
            bn.text("side too")
        bn.text("main too")

    assert placed == [[0, 0], [1, 0], [1, 1], [0, 1]]


def test_columns_are_blocks_in_a_row(placed):
    with script_run():
        left, right = bn.columns([2, 1])
        right.text("right")
        with left:
            bn.text("left")
        bn.text("below")

    row, left_column, right_column = [0, 0], [0, 0, 0], [0, 0, 1]
    assert placed == [
        row,
        left_column,
        right_column,
        [*right_column, 0],
        [*left_column, 0],
        [0, 1],
    ]


def test_containers_nest(placed):
    with script_run():
        with bn.container(border=True):
            bn.text("outer")
            with bn.container(horizontal=True):
                bn.text("inner")
        bn.text("after")

    assert placed == [[0, 0], [0, 0, 0], [0, 0, 1], [0, 0, 1, 0], [0, 1]]


def test_the_same_widget_can_be_in_the_main_area_and_the_sidebar():
    with script_run():
        bn.slider("Same")
        bn.sidebar.slider("Same")


def test_container_keys_are_unique():
    with script_run():
        bn.container(key="box")
        with pytest.raises(StreamlitDuplicateElementKey):
            bn.container(key="box")


def test_layouts_follow_streamlits_rules():
    with script_run():
        for spec in (0, [], [1, 0]):
            with pytest.raises(StreamlitInvalidColumnSpecError):
                bn.columns(spec)
        with pytest.raises(StreamlitInvalidParameterTypeError):
            bn.columns("ab")
        with pytest.raises(StreamlitValueError):
            bn.columns(2, gap="huge")
        with pytest.raises(StreamlitValueError):
            bn.container(vertical_alignment="middle")
        with pytest.raises(StreamlitIncompatibleParametersError):
            bn.container(wrap=False)


def test_outside_a_run_layouts_do_nothing():
    left, _ = bn.columns(2)
    with left:
        bn.text("left")
    bn.sidebar.text("side")
    with bn.container():
        bn.text("inside")


@pytest.fixture
def widget_ids(monkeypatch):
    """The widget IDs of the expanders and popovers built, by label."""
    ids = {}
    for name in ("expandable", "popover"):

        def record(_build=getattr(_blitnoi, name), **fields):
            ids[fields["label"]] = fields["id"]
            return _build(**fields)

        monkeypatch.setattr(_blitnoi, name, record)
    return ids


def test_expanders_tabs_and_popovers_are_blocks(placed):
    with script_run():
        with bn.expander("More"):
            bn.text("inside")
        # pylint: disable-next=unbalanced-tuple-unpacking
        _, second = bn.tabs(["One", "Two"])
        second.text("second")
        with bn.popover("Menu") as menu:
            bn.text("in the menu")

    assert placed == [
        [0, 0], [0, 0, 0],
        [0, 1], [0, 1, 0], [0, 1, 1], [0, 1, 1, 0],
        [0, 2], [0, 2, 0],
    ]  # fmt: skip
    # Without on_change, a container does not report whether it is open.
    assert menu.open is None


def test_an_expander_with_on_change_is_a_widget(widget_ids):
    state = SessionState()
    calls = []

    def show():
        return bn.expander("More", on_change=calls.append, args=(1,))

    with script_run(state):
        assert show().open is False
    with script_run(state, [(widget_ids["More"], "bool_value", True)]):
        assert calls == [1]
        assert show().open is True


def test_tabs_with_on_change_report_the_open_tab():
    state = SessionState()
    with script_run(state):
        tabs = bn.tabs(["One", "Two"], on_change="rerun", key="tabs", default="Two")
        assert [tab.open for tab in tabs] == [False, True]
    with script_run(state):
        bn.session_state.tabs = "One"
        tabs = bn.tabs(["One", "Two"], on_change="rerun", key="tabs")
        assert [tab.open for tab in tabs] == [True, False]


def test_openable_containers_follow_streamlits_rules():
    with script_run():
        with pytest.raises(StreamlitValueError):
            bn.expander("More", type="huge")
        with pytest.raises(StreamlitValueError):
            bn.popover("Menu", on_change="later")
        with pytest.raises(StreamlitMissingRequiredParameterError):
            bn.tabs([])
        with pytest.raises(StreamlitInvalidParameterTypeError):
            bn.tabs(["One", 2])


def _decoded(delta):
    from blitnoi.proto.Delta_pb2 import Delta

    return Delta.FromString(delta.__reduce__()[1][0])


FLEX = {
    "direction": 1,
    "wrap": False,
    "border": False,
    "gap_size": 1,
    "pixel_gap": None,
    "scale": 1.0,
    "justify": 1,
    "align": 1,
    "allow_empty": True,
    "width": "stretch",
    "height": "content",
    "id": None,
    "autoscroll": None,
}


def test_a_flex_container_is_a_loading_block_only_when_asked():
    plain = _decoded(_blitnoi.flex_container(**FLEX)).add_block
    assert not plain.HasField("loading")
    loading = _decoded(_blitnoi.flex_container(**FLEX, loading=True)).add_block
    assert loading.HasField("loading")
    assert not loading.loading.HasField("skeleton_height")
    tall = _blitnoi.flex_container(**FLEX, loading=True, skeleton_height=120)
    assert _decoded(tall).add_block.loading.skeleton_height.pixel_height == 120
    stretch = _blitnoi.flex_container(**FLEX, loading=True, skeleton_height="stretch")
    assert _decoded(stretch).add_block.loading.skeleton_height.use_stretch
    # A skeleton height alone makes no loading block.
    ignored = _blitnoi.flex_container(**FLEX, skeleton_height=120)
    assert not _decoded(ignored).add_block.HasField("loading")


def test_a_spinner_says_whether_it_is_in_a_skeleton_slot():
    def spinner(**slot):
        delta = _blitnoi.spinner(
            "Wait", cache=False, show_time=True, width="content", **slot
        )
        return _decoded(delta).new_element.spinner

    assert not spinner().in_skeleton_slot
    assert spinner(in_skeleton_slot=True).in_skeleton_slot


def test_apptest_reads_divider_gaps_and_column_dividers():
    from blitnoi.testing.v1 import AppTest

    def script():
        import blitnoi as st  # pylint: disable=reimported

        st.columns(2, divider=True)
        st.columns(2)
        st.divider()
        st.divider(gap=None)
        st.divider(gap=12)
        st.divider(gap="large")

    at = AppTest.from_function(script).run()
    assert [column.show_divider for column in at.columns] == [True, True, False, False]
    assert [divider.gap for divider in at.divider] == ["medium", None, 12, "large"]
