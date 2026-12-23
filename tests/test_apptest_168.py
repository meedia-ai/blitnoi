# Copyright (c) Streamlit Inc. (2018-2022) Snowflake Inc. (2022-2026)
# Copyright (c) 2026 meeDIA
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Parts adapted from Streamlit's
# `lib/tests/streamlit/testing/app_test_test.py` for Blitnoï.
"""AppTest behaviors of Streamlit 1.68,
ported from Streamlit's own tests (`app_test_test.py`,
`element_tree_test.py`, `proto_variant_parse_test.py`): `at.bottom` and the
icons kept in the options of pills and segmented controls (#18069),
`st.echarts_chart` (#18012), the reruns of only the fragment or dialog a
change is in (#17997), and the page order of the elements.

Not ported here, with the reason:
- `test_columns_divider`, the `show_divider` of `test_columns`, the gaps of
  `test_divider` and the datetime wire formats belong to the ports of
  `st.columns(divider=)`, `st.divider(gap=)` and the `st.datetime_input`
  step (#18094, #18107, #17962).
- `test_loading_blocks_parse_as_containers` belongs to `st.skeleton()`
  (#17920, #17924).

Adapted: `test_unregistered_fragment_falls_back_to_full_rerun` clears the
fragment storage of the session's runner, where Blitnoï keeps fragments,
instead of Streamlit's `at._fragment_storage`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd
import pytest

from blitnoi import _runner
from blitnoi.testing.v1 import AppTest, AppTestError
from blitnoi.testing.v1.element_tree import EChartsChart

if TYPE_CHECKING:
    from pathlib import Path


def test_out_of_order_blocks() -> None:
    # Regression test for #7711
    def script():
        import blitnoi as st

        container = st.container()
        with container:
            st.markdown("BarFoo")

            def button_one_clicked(cont):
                cont.info("Hi!")
                cont.markdown("FooBar")

            st.button("one", on_click=button_one_clicked, args=[container])

    at = AppTest.from_function(script).run()

    at.button[0].click().run()

    assert at.markdown.len == 2
    assert at.info[0].value == "Hi!"
    # The callback writes to the container from the previous run, past the
    # position of "BarFoo", so its output follows what the script body
    # writes.
    assert at.markdown.values == ["BarFoo", "FooBar"]


# at.bottom, and the icons of pills and segmented controls (#18069).


def test_bottom_container_query() -> None:
    """``at.bottom`` scopes queries to ``st.bottom``, like ``at.sidebar``."""

    def script() -> None:
        import blitnoi as st

        st.pills("Main", ["a", "b"], key="main")
        st.bottom.pills("Bottom", ["x", "y"], key="bottom")
        st.chat_input("Ask", key="chat")

    at = AppTest.from_function(script).run()

    assert [p.key for p in at.bottom.pills] == ["bottom"]
    assert [p.key for p in at.main.pills] == ["main"]
    assert len(at.pills) == 2
    assert at.bottom.chat_input(key="chat") is not None
    assert len(at.main.chat_input) == 0

    at.bottom.pills(key="bottom").select("y").run()
    assert at.bottom.pills(key="bottom").value == "y"


def test_bottom_container_empty() -> None:
    """``at.bottom`` is an empty block when the app writes nothing to ``st.bottom``."""

    def script() -> None:
        import blitnoi as st

        st.pills("Main", ["a", "b"])

    at = AppTest.from_function(script).run()

    assert len(at.bottom.pills) == 0
    assert at.bottom.type == "bottom"


@pytest.mark.parametrize("command", ["pills", "segmented_control"])
def test_button_group_options_keep_leading_icon(command: str) -> None:
    """Options list the full labels, including a leading icon, and set_value accepts them."""

    def script(command: str) -> None:
        import blitnoi as st

        choice = getattr(st, command)(
            "View",
            [":material/leaderboard: Compare regions", "🔥 Hot", ":material/map:"],
            key="view",
        )
        st.text(repr(choice))

    at = AppTest.from_function(script, args=(command,)).run()
    widget = getattr(at, command)(key="view")

    assert widget.options == [
        ":material/leaderboard: Compare regions",
        "🔥 Hot",
        ":material/map:",
    ]

    widget.set_value(widget.options[0]).run()
    assert at.text[0].value == "':material/leaderboard: Compare regions'"
    assert getattr(at, command)(key="view").indices == [0]


def test_button_group_set_value_rejects_unknown_option() -> None:
    """set_value rejects a value whose formatted label is not in ``options``."""

    def script() -> None:
        import blitnoi as st

        st.pills(
            "View",
            [":material/leaderboard: Compare regions", "Plain"],
            selection_mode="multi",
            key="view",
        )

    at = AppTest.from_function(script).run()
    pills = at.pills(key="view")

    with pytest.raises(AppTestError, match="'Compare regions'"):
        pills.set_value(["Plain", "Compare regions"])
    assert pills.value == []

    with pytest.raises(AppTestError, match="'Missing'"):
        pills.select("Missing")


def test_segmented_control_single_set_value_rejects_unknown_option() -> None:
    """Single-select set_value names the command and keeps the value unchanged."""

    def script() -> None:
        import blitnoi as st

        st.segmented_control(
            "View", [":material/map: Map", "Plain"], default="Plain", key="view"
        )

    at = AppTest.from_function(script).run()
    seg = at.segmented_control(key="view")

    with pytest.raises(
        AppTestError, match=r"Cannot set segmented_control \(key='view'\)"
    ):
        seg.set_value("Map")
    assert seg.value == "Plain"


def test_button_group_set_value_accepts_raw_option_and_label() -> None:
    """set_value accepts both the raw option and its formatted label."""

    def script() -> None:
        import blitnoi as st

        labels = {0: ":material/zoom_in: Zoom in", 1: ":material/zoom_out: Zoom out"}
        choice = st.pills("Zoom", [0, 1], format_func=labels.__getitem__, key="z")
        st.text(repr(choice))

    at = AppTest.from_function(script).run()

    at.pills(key="z").set_value(1).run()
    assert at.text[0].value == "1"

    at.pills(key="z").set_value(":material/zoom_in: Zoom in").run()
    assert at.text[0].value == "0"


# st.echarts_chart (#18012).


def test_echarts_chart_spec_and_parameters() -> None:
    """``st.echarts_chart`` is a typed node with a parsed spec and parameters."""

    def script():
        import blitnoi as st

        st.echarts_chart(
            {"xAxis": {"type": "category"}, "series": [{"type": "bar", "data": [1]}]},
            theme=None,
            renderer="svg",
            alt="Weekly sales",
        )
        st.sidebar.echarts_chart(
            {"series": [{"type": "line", "data": [2]}]}, key="sales"
        )

    at = AppTest.from_function(script).run()
    chart = at.echarts_chart[0]
    assert isinstance(chart, EChartsChart)
    assert chart.spec == {
        "xAxis": {"type": "category"},
        "series": [{"type": "bar", "data": [1]}],
    }
    assert chart.value == chart.spec
    assert chart.theme is None
    assert chart.renderer == "svg"
    assert chart.alt == "Weekly sales"
    assert chart.key is None
    assert not chart.selection_activated
    assert chart.datasets == {}

    # Mutating a returned spec does not change later reads.
    chart.spec["series"].clear()
    assert chart.spec["series"] == [{"type": "bar", "data": [1]}]

    # Block queries scope charts; the sidebar chart uses the defaults.
    assert len(at.main.echarts_chart) == 1
    sidebar_chart = at.sidebar.echarts_chart[0]
    assert sidebar_chart.key == "sales"
    assert at.echarts_chart(key="sales").spec == sidebar_chart.spec
    assert not sidebar_chart.selection_activated
    assert sidebar_chart.theme == "streamlit"
    assert sidebar_chart.renderer == "canvas"
    assert sidebar_chart.alt is None

    assert repr(chart).startswith("EChartsChart(")


def test_echarts_chart_selection() -> None:
    """A keyed selection chart keeps the spec as ``.value``."""

    def script():
        import blitnoi as st

        st.echarts_chart(
            {"series": [{"type": "bar", "selectedMode": "single", "data": [1, 2]}]},
            key="pick",
            on_select="rerun",
        )

    at = AppTest.from_function(script).run()
    chart = at.echarts_chart(key="pick")
    assert chart.selection_activated
    assert chart.value == {
        "series": [{"type": "bar", "selectedMode": "single", "data": [1, 2]}]
    }
    # The selection stays reachable through session state.
    assert at.session_state["pick"].selection.selected == []
    assert at.session_state["pick"].selection.areas == []
    with pytest.raises(AppTestError, match=r"set_value\(\) is not supported"):
        chart.set_value({"selection": {"selected": [], "areas": []}})


def test_echarts_chart_datasets() -> None:
    """A ``dataset.source`` frame is a spec placeholder resolved by ``.datasets``."""

    def script():
        import pandas as pd  # pylint: disable=reimported

        import blitnoi as st

        st.echarts_chart(
            {
                "dataset": {"source": pd.DataFrame({"x": ["a", "b"], "y": [1, 2]})},
                "series": [{"type": "bar"}],
            }
        )

    at = AppTest.from_function(script, default_timeout=30).run()
    chart = at.echarts_chart[0]
    source = chart.spec["dataset"]["source"]
    assert set(source) == {"name"}
    assert list(chart.datasets) == [source["name"]]
    pd.testing.assert_frame_equal(
        chart.datasets[source["name"]], pd.DataFrame({"x": ["a", "b"], "y": [1, 2]})
    )


# Reruns of only the fragment or dialog a change is in (#17997).


def _review_dialog_script() -> None:
    import blitnoi as st

    st.session_state.setdefault("decision", None)
    st.session_state.setdefault("main_runs", 0)
    st.session_state.main_runs += 1

    @st.dialog("Review")
    def review() -> None:
        with st.form("review_form"):
            note = st.text_input("Note", key="note")
            approve = st.form_submit_button("Approve", key="approve")
            reject = st.form_submit_button("Reject", key="reject")
        if approve or reject:
            st.session_state.decision = ("approve" if approve else "reject", note)
            st.rerun()
        if st.button("Ping", key="ping"):
            st.text("pong")

    st.title("Main")
    if st.button("Open", key="open"):
        review()
    st.text_input("Outside", key="outside")
    st.text(f"decision={st.session_state.decision}")


def test_dialog_form_submit_reruns_dialog_as_fragment() -> None:
    """Submitting a form in a dialog reruns the dialog, not the closed opener."""
    at = AppTest.from_function(_review_dialog_script).run()
    at.button(key="open").click().run()

    at.text_input(key="note").input("lgtm")
    at.button(key="approve").click().run()

    assert not at.exception
    assert at.session_state.decision == ("approve", "lgtm")
    # Open run, then the full rerun that st.rerun() requests. The dialog run
    # itself doesn't rerun the main script.
    assert at.session_state.main_runs == 3
    assert at.text[0].value == "decision=('approve', 'lgtm')"
    # The full rerun dropped the dialog the previous run rendered.
    assert [b.label for b in at.button] == ["Open"]


def test_dialog_rerun_keeps_dialog_and_page() -> None:
    """A dialog run redraws the dialog and keeps elements outside it."""
    at = AppTest.from_function(_review_dialog_script).run()
    at.text_input(key="outside").input("kept").run()
    at.button(key="open").click().run()

    at.button(key="ping").click().run()

    assert at.session_state.main_runs == 3
    assert [b.label for b in at.button] == ["Open", "Approve", "Reject", "Ping"]
    assert at.text.values == ["decision=None", "pong"]
    assert at.title[0].value == "Main"
    assert at.text_input(key="outside").value == "kept"


def test_change_inside_and_outside_dialog_reruns_whole_app() -> None:
    """Changes inside and outside a dialog take a full rerun, which closes it."""
    at = AppTest.from_function(_review_dialog_script).run()
    at.button(key="open").click().run()

    at.text_input(key="outside").input("outside")
    at.button(key="ping").click().run()

    assert at.session_state.main_runs == 3
    assert [b.label for b in at.button] == ["Open"]


def test_widget_in_fragment_reruns_only_fragment() -> None:
    """A fragment run updates the fragment in place and keeps the page around it."""

    def script() -> None:
        import blitnoi as st

        st.session_state.setdefault("main_runs", 0)
        st.session_state.main_runs += 1
        st.text("header")

        @st.fragment
        def details() -> None:
            if st.checkbox("Show details"):
                st.text("details")
            st.text("fragment end")

        details()
        st.text("footer")

    at = AppTest.from_function(script).run()

    at.checkbox[0].check().run()
    assert at.session_state.main_runs == 1
    assert at.text.values == ["header", "details", "fragment end", "footer"]

    at.checkbox[0].uncheck().run()
    assert at.session_state.main_runs == 1
    assert at.text.values == ["header", "fragment end", "footer"]

    # Without a staged interaction, run() reruns the whole app.
    at.run()
    assert at.session_state.main_runs == 2


def test_unregistered_fragment_falls_back_to_full_rerun() -> None:
    """A fragment the session no longer holds reruns the whole app instead."""

    def script() -> None:
        import blitnoi as st

        st.session_state.setdefault("main_runs", 0)
        st.session_state.main_runs += 1

        @st.fragment
        def frag() -> None:
            st.button("Inside")

        frag()

    at = AppTest.from_function(script).run()
    # Blitnoï's fragments live in the session's runner, not on AppTest.
    with _runner._sessions_lock:
        _runner._fragments[at._local_session().session_id].clear()

    at.button[0].click().run()

    assert not at.exception
    assert at.session_state.main_runs == 2
    assert len(at.button) == 1


def test_switch_page_after_fragment_run(tmp_path: Path) -> None:
    """A fragment run keeps the navigation registry that switch_page() resolves."""
    (tmp_path / "home.py").write_text(
        "import blitnoi as st\n"
        "@st.fragment\n"
        "def frag():\n"
        "    st.button('Inside', key='inside')\n"
        "frag()\n"
        "st.text('home page')\n",
        encoding="utf-8",
    )
    (tmp_path / "other.py").write_text(
        'import blitnoi as st\nst.text("other page")\n', encoding="utf-8"
    )
    (tmp_path / "app.py").write_text(
        "import blitnoi as st\n"
        "pg = st.navigation(\n"
        "    [st.Page('home.py'), st.Page('other.py', url_path='elsewhere')]\n"
        ")\n"
        "pg.run()\n",
        encoding="utf-8",
    )

    at = AppTest.from_file(tmp_path / "app.py").run()
    at.button(key="inside").click().run()
    assert at.text.values == ["home page"]

    # The staged click is ignored: switching pages reruns the whole app.
    at.button(key="inside").click()
    at.switch_page("other.py").run()

    assert at.text.values == ["other page"]


def test_switch_page_by_path_from_fragment(tmp_path: Path) -> None:
    """Page paths used inside a fragment resolve during a fragment run."""
    (tmp_path / "home.py").write_text(
        "import blitnoi as st\n"
        "@st.fragment\n"
        "def frag():\n"
        "    st.page_link('other.py')\n"
        "    st.checkbox('Refresh', key='refresh')\n"
        "    if st.button('Go', key='go'):\n"
        "        st.switch_page('other.py')\n"
        "frag()\n",
        encoding="utf-8",
    )
    (tmp_path / "other.py").write_text(
        'import blitnoi as st\nst.text("other page")\n', encoding="utf-8"
    )
    (tmp_path / "app.py").write_text(
        "import blitnoi as st\n"
        "st.navigation([st.Page('home.py'), st.Page('other.py')]).run()\n",
        encoding="utf-8",
    )

    at = AppTest.from_file(tmp_path / "app.py").run()
    at.checkbox(key="refresh").check().run()
    assert not at.exception

    at.button(key="go").click().run()

    assert not at.exception
    assert at.text.values == ["other page"]


def test_fragment_run_after_redirecting_page_switch(tmp_path: Path) -> None:
    """A page reached through an in-script switch_page() still gets fragment runs."""
    (tmp_path / "home.py").write_text(
        'import blitnoi as st\nst.text("home page")\n', encoding="utf-8"
    )
    (tmp_path / "redirect.py").write_text(
        "import blitnoi as st\nst.switch_page('target.py')\n", encoding="utf-8"
    )
    (tmp_path / "target.py").write_text(
        "import blitnoi as st\n"
        "st.session_state.setdefault('target_runs', 0)\n"
        "st.session_state.target_runs += 1\n"
        "@st.fragment\n"
        "def frag():\n"
        "    st.button('Inside', key='inside')\n"
        "frag()\n",
        encoding="utf-8",
    )
    (tmp_path / "app.py").write_text(
        "import blitnoi as st\n"
        "st.navigation(\n"
        "    [st.Page('home.py'), st.Page('redirect.py'), st.Page('target.py')]\n"
        ").run()\n",
        encoding="utf-8",
    )

    at = AppTest.from_file(tmp_path / "app.py").run()
    at.switch_page("redirect.py").run()
    assert at.session_state.target_runs == 1

    at.button(key="inside").click().run()

    assert at.session_state.target_runs == 1
    assert len(at.button) == 1


def test_outer_fragment_run_drops_stale_nested_fragment_output() -> None:
    """An outer fragment run removes what its nested fragment no longer renders."""

    def script() -> None:
        import blitnoi as st

        @st.fragment
        def inner(count: int) -> None:
            for i in range(count):
                st.text(f"inner {i}")
            st.button("Inner", key="inner")

        @st.fragment
        def outer() -> None:
            many = st.checkbox("Many", value=True, key="many")
            inner(3 if many else 1)

        outer()

    at = AppTest.from_function(script).run()
    at.checkbox(key="many").uncheck().run()

    assert at.text.values == ["inner 0"]
    assert len(at.button) == 1


def test_fragment_run_drops_previous_toasts() -> None:
    """A toast from an earlier run is not shown again after a fragment run."""

    def script() -> None:
        import blitnoi as st

        @st.fragment
        def notify() -> None:
            if st.button("Notify"):
                st.toast("saved")

        @st.fragment
        def other() -> None:
            st.checkbox("Other")

        notify()
        other()

    at = AppTest.from_function(script).run()
    at.button[0].click().run()
    assert at.toast.values == ["saved"]

    at.checkbox[0].check().run()

    assert not at.toast


def test_unsubmitted_form_outside_fragment_keeps_fragment_run() -> None:
    """A widget staged in an unsubmitted form doesn't widen a fragment run."""

    def script() -> None:
        import blitnoi as st

        st.session_state.setdefault("main_runs", 0)
        st.session_state.main_runs += 1
        with st.form("outside"):
            st.text_input("Draft", key="draft")
            st.form_submit_button("Save")

        @st.fragment
        def frag() -> None:
            st.button("Inside", key="inside")

        frag()

    at = AppTest.from_function(script).run()
    at.text_input(key="draft").input("pending")
    at.button(key="inside").click().run()

    assert at.session_state.main_runs == 1


def test_ignored_widget_outside_fragment_keeps_fragment_run() -> None:
    """A widget with on_change="ignore" doesn't widen a fragment run."""

    def script() -> None:
        import blitnoi as st

        st.session_state.setdefault("main_runs", 0)
        st.session_state.main_runs += 1
        st.text_input("Note", key="note", on_change="ignore")

        @st.fragment
        def frag() -> None:
            st.button("Inside", key="inside")

        frag()

    at = AppTest.from_function(script).run()
    at.text_input(key="note").input("later")
    at.button(key="inside").click().run()

    assert at.session_state.main_runs == 1
    assert at.session_state.note == "later"


def test_file_only_chat_submit_reruns_dialog() -> None:
    """Files staged on a chat input inside a dialog rerun only the dialog."""

    def script() -> None:
        import blitnoi as st

        st.session_state.setdefault("main_runs", 0)
        st.session_state.main_runs += 1

        @st.dialog("Chat")
        def chat() -> None:
            submitted = st.chat_input("Ask", accept_file=True, key="ask")
            if submitted:
                st.text(f"files={[f.name for f in submitted.files]}")

        if st.button("Open", key="open"):
            chat()

    at = AppTest.from_function(script).run()
    at.button(key="open").click().run()
    at.chat_input(key="ask").upload("notes.txt", b"hi", "text/plain").run()

    assert at.session_state.main_runs == 2
    assert at.text.values == ["files=['notes.txt']"]


def test_interactions_in_two_fragments_rerun_whole_app() -> None:
    """Interactions staged in two fragments take a full rerun."""

    def script() -> None:
        import blitnoi as st

        st.session_state.setdefault("main_runs", 0)
        st.session_state.main_runs += 1

        @st.fragment
        def first() -> None:
            st.checkbox("First")

        @st.fragment
        def second() -> None:
            st.checkbox("Second")

        first()
        second()

    at = AppTest.from_function(script).run()
    at.checkbox[0].check()
    at.checkbox[1].check().run()

    assert at.session_state.main_runs == 2
    assert [c.value for c in at.checkbox] == [True, True]
