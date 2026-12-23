# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Widgets and session state, run in-process.

No server runs here, so the native commands send nothing; the tests record
what each command would send instead.
"""

import hashlib
from contextlib import contextmanager
from enum import Enum
from types import SimpleNamespace

import pytest

import blitnoi as bn
from blitnoi import _blitnoi
from blitnoi._state import RunContext, SessionState, set_current
from blitnoi.errors import DuplicateWidgetID, StreamlitAPIException

WIDGETS = [
    "button",
    "checkbox",
    "slider",
    "text_input",
    "text_area",
    "number_input",
    "selectbox",
    "radio",
    "multiselect",
]


@pytest.fixture
def sent(monkeypatch):
    """What each widget command sends to the browser, by label."""
    widgets = {}
    for name in WIDGETS:

        def record(
            widget_id, label, _name=name, _build=getattr(_blitnoi, name), **fields
        ):
            widgets[label] = {"id": widget_id, "widget": _name, **fields}
            return _build(widget_id, label, **fields)

        monkeypatch.setattr(_blitnoi, name, record)
    return widgets


@contextmanager
def script_run(state, widget_states=(), script_hash="page"):
    """One run of a script, as the runner does it."""
    context = RunContext(state, script_hash)
    set_current(context)
    try:
        state.on_script_will_rerun(list(widget_states))
        yield context
        state.on_script_finished(context.widget_ids)
    finally:
        set_current(None)


def test_outside_a_run_widgets_return_their_defaults():
    assert bn.button("Go") is False
    assert bn.checkbox("Check", value=True) is True
    assert bn.toggle("Toggle") is False
    assert bn.slider("Level", 0, 10, 5) == 5
    assert bn.slider("Span", 0, 100, (20, 80)) == (20, 80)
    assert bn.text_input("Name", "Ada") == "Ada"
    assert bn.text_area("Bio") == ""
    assert bn.number_input("Count", value=3) == 3
    assert bn.number_input("Price") == 0.0
    assert bn.selectbox("Fruit", ["a", "b"], index=1) == "b"
    assert bn.radio("Size", ["S", "M"]) == "S"
    assert bn.multiselect("Tags", ["a", "b", "c"], default=["b"]) == ["b"]


def test_ids_match_streamlit(sent):
    # IDs Streamlit 1.65 gave these widgets in a script at this path; the
    # button's is 1.69's, whose `size` is part of it.
    path = "/srv/apps/widgets_app.py"
    script_hash = hashlib.blake2b(path.encode(), digest_size=16).hexdigest()

    with script_run(SessionState(), script_hash=script_hash):
        bn.button("Click me")
        bn.slider("Range", 0, 100, (20, 80))
        bn.multiselect("Multi", ["p", "q", "r"], default=["q"])
        bn.text_input("Keyed", key="my_key")

    assert sent["Click me"]["id"] == "$$ID-c0324152178bbfbff48fb0fb901132ea-None"
    assert sent["Range"]["id"] == "$$ID-7befbf9139b49af5b85e636629fe8d92-None"
    assert sent["Multi"]["id"] == "$$ID-aad13e5641b1ccf12d083c7686f69f92-None"
    assert sent["Keyed"]["id"] == "$$ID-dd1378beb8112de9c234f4559048b22c-my_key"


def test_widgets_take_the_browser_value_and_keep_it(sent):
    state = SessionState()
    with script_run(state):
        bn.slider("Level", 0, 10, 5)
    level = sent["Level"]["id"]

    with script_run(state, [(level, "double_array_value", [7.0])]):
        assert bn.slider("Level", 0, 10, 5) == 7
    with script_run(state):
        assert bn.slider("Level", 0, 10, 5) == 7


def test_a_click_counts_for_one_run_only(sent):
    state = SessionState()
    with script_run(state):
        bn.button("Go")
    go = sent["Go"]["id"]

    with script_run(state, [(go, "trigger_value", True)]):
        assert bn.button("Go") is True
    with script_run(state):
        assert bn.button("Go") is False


def test_callbacks_run_before_the_script_with_their_arguments(sent):
    state = SessionState()
    calls = []

    def on_change(*args, **kwargs):
        calls.append((args, kwargs, bn.session_state.name))

    def show():
        bn.text_input(
            "Name", key="name", on_change=on_change, args=(1,), kwargs={"x": 2}
        )

    with script_run(state):
        show()
    name = sent["Name"]["id"]

    with script_run(state, [(name, "string_value", "Grace")]):
        assert calls == [((1,), {"x": 2}, "Grace")]
        show()
    with script_run(state, [(name, "string_value", "Grace")]):
        show()
    assert len(calls) == 1  # The value did not change again.


def test_session_state_can_set_a_widget_before_it_is_shown(sent):
    with script_run(SessionState()):
        bn.session_state.name = "Preset"
        assert bn.text_input("Name", key="name") == "Preset"

    assert sent["Name"]["set_value"] is True
    assert sent["Name"]["value"] == "Preset"


def test_session_state_cannot_change_a_widget_already_shown():
    with script_run(SessionState()):
        bn.text_input("Name", key="name")
        with pytest.raises(StreamlitAPIException):
            bn.session_state.name = "Late"


def test_session_state_cannot_set_a_button():
    with script_run(SessionState()):
        bn.session_state.go = True
        with pytest.raises(StreamlitAPIException):
            bn.button("Go", key="go")


def test_session_state_shows_keyed_widgets_only():
    state = SessionState()
    with script_run(state):
        bn.slider("Level", 0, 10, 5, key="level")
        bn.checkbox("No key")
        bn.session_state["count"] = 1

    with script_run(state):
        assert bn.session_state.to_dict() == {"level": 5, "count": 1}
        assert bn.session_state.level == 5
        assert "level" in bn.session_state
        del bn.session_state.count
        assert "count" not in bn.session_state
        with pytest.raises(AttributeError):
            _ = bn.session_state.missing


def test_a_widget_reads_its_own_key_not_the_whole_state(monkeypatch):
    state = SessionState()
    with script_run(state):
        bn.slider("Level", 0, 10, 5, key="level")
        bn.session_state["count"] = 1
        bn.session_state["empty"] = None

    with script_run(state):
        for key in (None, "level", "count", "empty", "missing", "$$ID-x-level"):
            assert state.filtered_value(key, "none") == (
                state.filtered_state().get(key, "none")
            )

        # A page holds hundreds of keys: no widget presents them all.
        monkeypatch.setattr(SessionState, "filtered_state", None)
        assert bn.number_input("Weight", key="empty") is None
        assert bn.slider("Level", 0, 10, key="level") == 5
        assert bn.date_input("Day", key="day") is not None


def test_widgets_not_shown_lose_their_values(sent):
    state = SessionState()
    with script_run(state):
        bn.slider("Level", 0, 10, 5, key="level")
    level = sent["Level"]["id"]
    with script_run(state, [(level, "double_array_value", [9.0])]):
        assert bn.slider("Level", 0, 10, 5, key="level") == 9

    with script_run(state):
        pass  # The slider is not shown in this run.

    with script_run(state):
        assert bn.slider("Level", 0, 10, 5, key="level") == 5


def test_keyless_widgets_gone_for_two_runs_are_forgotten():
    # Streamlit keeps what every widget registered for the whole session. A
    # widget without a key is another one whenever its label changes, and
    # what it registered holds its callback and format_func, functions of
    # the script whose globals are all a run loaded: Blitnoï lets them go.
    state = SessionState()

    def metadata_of(run):
        with script_run(state):
            bn.selectbox(f"Choice {run}", ["a", "b"], format_func=str.upper)
            bn.text_input("Kept by its key", key="kept")
        return set(state._metadata)

    first = metadata_of(0)
    assert len(first) == 2
    # One run of grace: a value the browser sent meanwhile finds its widget.
    second = metadata_of(1)
    assert first < second
    third = metadata_of(2)
    assert len(third) == 3
    assert len(first & third) == 1  # The keyed widget only.
    for run in range(3, 20):
        assert len(metadata_of(run)) == 3

    # A keyed widget, a fragment's and a bound one stay, as in Streamlit.
    with script_run(state):
        pass
    with script_run(state):
        pass
    assert len(state._metadata) == 1
    assert state._id_to_key[next(iter(state._metadata))] == "kept"


def test_only_runs_of_its_page_forget_a_widget():
    # In Streamlit, a widget of a page left keeps its callback: a value the
    # browser still sends for it calls it, as `st.switch_page` in a callback
    # of the main page after two runs of others (mpa_basics.py).
    state = SessionState()

    @contextmanager
    def page_run(page, widget_states=()):
        with script_run(state, widget_states) as context:
            context.pages = SimpleNamespace(current_page_script_hash=page)
            yield

    with page_run("main"):
        bn.button("Go", on_click=lambda: None)
    go = next(iter(state._metadata))
    for _ in range(3):
        with page_run("other"):
            bn.checkbox("Elsewhere")
    assert go in state._metadata
    for _ in range(2):
        with page_run("main"):
            pass
    assert go not in state._metadata


def test_disabled_widgets_ignore_the_browser(sent):
    state = SessionState()
    with script_run(state):
        bn.checkbox("Agree", disabled=True)
    agree = sent["Agree"]["id"]

    with script_run(state, [(agree, "bool_value", True)]):
        assert bn.checkbox("Agree", disabled=True) is False
    assert sent["Agree"]["set_value"] is True


def test_duplicate_widgets_are_rejected():
    with script_run(SessionState()):
        bn.checkbox("Same")
        with pytest.raises(DuplicateWidgetID):
            bn.checkbox("Same")
        bn.checkbox("A", key="k")
        with pytest.raises(DuplicateWidgetID):
            bn.slider("B", key="k")


def test_selection_widgets_exchange_labels(sent):
    state = SessionState()

    def show():
        number = bn.selectbox("Number", [1, 2, 3], format_func=lambda n: f"#{n}")
        tags = bn.multiselect("Tags", ["a", "b", "c"])
        return number, tags

    with script_run(state):
        show()
    number, tags = sent["Number"]["id"], sent["Tags"]["id"]

    states = [(number, "string_value", "#3"), (tags, "string_array_value", ["c", "a"])]
    with script_run(state, states):
        assert show() == (3, ["c", "a"])


def test_number_input_refuses_values_out_of_bounds(sent):
    state = SessionState()
    with script_run(state):
        bn.number_input("Count", min_value=0, max_value=10, value=3)
    count = sent["Count"]["id"]

    with script_run(state, [(count, "double_value", 42.0)]):
        assert bn.number_input("Count", min_value=0, max_value=10, value=3) == 3
    with script_run(state, [(count, "double_value", 0.0)]):
        assert bn.number_input("Count", min_value=0, max_value=10, value=3) == 0


def test_bound_and_persisted_widgets_need_a_key():
    from blitnoi.errors import StreamlitMissingRequiredParameterError

    with pytest.raises(StreamlitMissingRequiredParameterError, match="query-params"):
        bn.slider("Level", bind="query-params")
    with pytest.raises(StreamlitMissingRequiredParameterError, match="persist_state"):
        bn.checkbox("Agree", persist_state="page")


def test_a_persisted_value_sent_just_before_a_page_switch_stays(sent):
    state = SessionState()

    def show():
        bn.text_input("Key", key="api_key", persist_state="session")

    # A default set before the widget is first shown, as apps do with
    # `setdefault` at the top of every page.
    with script_run(state):
        bn.session_state.setdefault("api_key", "")
    with script_run(state):
        show()
    key = sent["Key"]["id"]
    with script_run(state, [(key, "string_value", "sk-ant")]):
        show()

    # On a page switch, the runner drops the widgets of the previous page
    # before it applies what the browser sent: the value of the last run has
    # not been compacted yet.
    state.on_script_finished(set())
    with script_run(state):
        assert bn.session_state.api_key == "sk-ant"
    with script_run(state):
        show()
        assert bn.session_state.api_key == "sk-ant"


def test_a_keyed_widget_shown_late_adopts_its_stored_value(sent):
    """As in Streamlit 1.66: a key set before its widget is first shown makes
    the browser show that value, without `persist_state`."""
    state = SessionState()

    def show(visible=True):
        if visible:
            return bn.text_input("Name", key="name")
        return None

    with script_run(state):
        bn.session_state.setdefault("name", "Ada")
        show(visible=False)
    with script_run(state):
        assert show() == "Ada"
    assert sent["Name"]["set_value"] is True
    assert sent["Name"]["value"] == "Ada"

    # An ordinary rerun, where the browser sends the value, sets nothing.
    name = sent["Name"]["id"]
    with script_run(state, [(name, "string_value", "Grace")]):
        assert show() == "Grace"
    assert sent["Name"]["set_value"] is False

    # Hidden, then shown again: the value set on the key comes back, not the
    # last edit, which went with the widget.
    with script_run(state):
        show(visible=False)
    with script_run(state):
        assert show() == "Ada"
    assert sent["Name"]["set_value"] is True


def test_a_keyed_widget_first_shown_at_its_default_sets_nothing(sent):
    state = SessionState()

    with script_run(state):
        bn.session_state.setdefault("name", "")
    with script_run(state):
        assert bn.text_input("Name", key="name") == ""
    assert sent["Name"]["set_value"] is False


def test_enum_values_follow_the_class_of_the_run():
    state = SessionState()

    def show():
        # The script defines its classes again on each run.
        class Color(Enum):
            RED = 1
            GREEN = 2

        values = [
            bn.selectbox("One", Color),
            *bn.multiselect("Many", Color, default=[Color.GREEN]),
            bn.radio("Radio", Color),
            *bn.select_slider("Slide", list(Color), value=(Color.RED, Color.GREEN)),
            bn.pills("Pill", Color, default=Color.GREEN),
        ]
        return Color, values

    with script_run(state):
        show()
    with script_run(state):
        color_class, values = show()

    assert all(type(value) is color_class for value in values)


@pytest.mark.parametrize("accept_new", [False, True])
def test_multiselect_duplicate_labels_choose_first_option_and_preserve_order(
    sent, accept_new
):
    # Unhashable values are supported: only their formatted labels are indexed.
    options = [
        {"label": "same", "id": 1},
        {"label": "same", "id": 2},
        {"label": "other", "id": 3},
    ]
    state = SessionState()

    def show():
        return bn.multiselect(
            "Duplicates",
            options,
            default=[options[1]],
            format_func=lambda value: (
                value["label"] if isinstance(value, dict) else value
            ),
            accept_new_options=accept_new,
        )

    with script_run(state):
        assert show() == [options[1]]
    widget_id = sent["Duplicates"]["id"]
    selected = ["other", "same", "same", "new"]
    with script_run(state, [(widget_id, "string_array_value", selected)]):
        assert show() == [options[2], options[0], options[0]] + (
            ["new"] if accept_new else []
        )


def test_duplicate_labels_in_single_selection_widgets_still_choose_last(sent):
    state = SessionState()

    def show():
        return (
            bn.selectbox("Single", [1, 2], format_func=lambda _: "same"),
            bn.radio("Radio", [1, 2], format_func=lambda _: "same"),
        )

    with script_run(state):
        show()
    incoming = [
        (sent[label]["id"], "string_value", "same") for label in ("Single", "Radio")
    ]
    with script_run(state, incoming):
        assert show() == (2, 2)


def test_multiselect_duplicate_labels_do_not_scan_every_option_per_selection():
    class Label(str):  # noqa: FURB189 (a str the widget compares)
        __slots__ = ()
        comparisons = 0
        __hash__ = str.__hash__

        def __eq__(self, other):
            Label.comparisons += 1
            return super().__eq__(other)

    state = SessionState()
    with script_run(state):
        bn.multiselect(
            "Large", [*range(1000), 0], format_func=lambda i: Label(f"label-{i}")
        )
    deserialize = next(iter(state._metadata.values())).deserializer
    selected = [f"label-{i}" for i in range(500, 1000)]
    Label.comparisons = 0
    result = deserialize(selected)
    assert result == list(range(500, 1000))
    assert Label.comparisons <= 2 * len(selected)


@contextmanager
def history_run(state, query_string, widget_states=(), *, history=False):
    """A run the browser asked for with its URL, after its back or forward
    button when `history`."""
    context = RunContext(state, "page", is_history_navigation=history)
    set_current(context)
    try:
        state.query_params.set_initial_query_params(query_string)
        state.query_params.populate_from_query_string(query_string)
        state.on_script_will_rerun(list(widget_states), is_history_navigation=history)
        yield context
        state.on_script_finished(context.widget_ids)
    finally:
        set_current(None)


def test_back_and_forward_restore_bound_widgets_from_the_url(sent):
    state = SessionState()
    calls = []

    def show():
        return bn.checkbox(
            "Agree", key="agree", bind="query-params", on_change=lambda: calls.append(1)
        ), bn.checkbox("Other", key="other", bind="query-params")

    with history_run(state, "agree=true&other=true"):
        assert show() == (True, True)
    agree, other = sent["Agree"]["id"], sent["Other"]["id"]
    # The viewer unticks both, then goes back to the first URL, whose
    # parameters the browser's stale widget values must not override.
    with history_run(
        state, "", [(agree, "bool_value", False), (other, "bool_value", False)]
    ):
        assert show() == (False, False)
    calls.clear()
    with history_run(
        state,
        "agree=true",
        [(agree, "bool_value", False), (other, "bool_value", False)],
        history=True,
    ):
        # The URL wins, a missing parameter giving the default, and no
        # callback runs, as on a first load.
        assert show() == (True, False)
    assert calls == []


def test_history_navigation_wins_over_the_script_s_own_value(sent):
    state = SessionState()
    with history_run(state, "level=4"):
        bn.number_input("Level", key="level", bind="query-params")
    with history_run(state, "level=4", history=True):
        state["level"] = 9
        assert bn.number_input("Level", key="level", bind="query-params") == 4


def test_compaction_updates_old_widget_ids_sharing_a_session_key():
    state = SessionState()
    previous = "$$ID-old-choice"
    current = "$$ID-new-choice"
    state._old_state.update({previous: 1, "choice": 2, "unrelated": 3})
    state._id_to_key.update({previous: "choice", current: "choice"})
    state._key_to_id["choice"] = current
    state["choice"] = 4
    state.on_script_will_rerun(None)
    assert state._old_state == {
        previous: 4,
        current: 4,
        "choice": 2,
        "unrelated": 3,
    }
