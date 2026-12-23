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
# `lib/tests/streamlit/testing/element_tree_test.py` for Blitnoï.
"""AppTest behaviors of Streamlit 1.65: form values that wait for their
submit button, `get()` by attribute name, `st.space`, single-valued query
parameters, and iconed expanders kept out of `at.status`."""

import pytest

from blitnoi.testing.v1 import AppTest
from blitnoi.testing.v1.element_tree import (
    AppTestError,
    Space,
    _form_clear_flags,
    _has_pending_value,
    _submitted_form_ids,
    _use_form_clear_defaults,
)

# Form values apply on submit only (#16972).


def test_form_values_apply_only_on_submit():
    def script():
        import blitnoi as st

        with st.form("name-form"):
            name = st.text_input("Name")
            flagged = st.checkbox("Flag")
            st.form_submit_button("Submit")
        st.text(f"submitted={name!r}|{flagged}")

    at = AppTest.from_function(script).run()
    assert at.text[0].value == "submitted=''|False"

    at.text_input[0].set_value("Ada")
    at.checkbox[0].check()
    # The staged values show, but are not sent until the form is submitted.
    assert at.text_input[0].value == "Ada"
    assert at.checkbox[0].value is True

    at = at.run()
    assert at.text[0].value == "submitted=''|False"
    assert at.text_input[0].value == ""
    assert at.checkbox[0].value is False

    at.text_input[0].set_value("Ada")
    at.checkbox[0].check()
    at.button[0].click().run()
    assert at.text[0].value == "submitted='Ada'|True"
    assert at.text_input[0].value == "Ada"
    assert at.checkbox[0].value is True


def test_widgets_outside_a_form_apply_without_submit():
    def script():
        import blitnoi as st

        outside = st.text_input("Outside")
        with st.form("inside-form"):
            inside = st.text_input("Inside")
            st.form_submit_button("Go")
        st.text(f"outside={outside!r}")
        st.text(f"inside={inside!r}")

    at = AppTest.from_function(script).run()
    at.text_input[0].set_value("now")
    at.text_input[1].set_value("later")
    at.run()
    assert at.text[0].value == "outside='now'"
    assert at.text[1].value == "inside=''"


def test_submitting_one_form_does_not_commit_another():
    def script():
        import blitnoi as st

        with st.form("form-a"):
            a = st.text_input("A")
            st.form_submit_button("Submit A")
        with st.form("form-b"):
            b = st.text_input("B")
            st.form_submit_button("Submit B")
        st.text(f"a={a!r}")
        st.text(f"b={b!r}")

    at = AppTest.from_function(script).run()
    at.text_input[0].set_value("Ada")
    at.text_input[1].set_value("Bob")
    at.button[0].click().run()
    assert at.text[0].value == "a='Ada'"
    assert at.text[1].value == "b=''"


def test_a_form_keeps_its_committed_value_on_an_unrelated_rerun():
    def script():
        import blitnoi as st

        with st.form("name-form"):
            name = st.text_input("Name")
            st.form_submit_button("Submit")
        st.button("Outside")
        st.text(f"submitted={name!r}")

    at = AppTest.from_function(script).run()
    at.text_input[0].set_value("Ada")
    at.button[0].click().run()
    at.button[1].click().run()
    assert at.text[0].value == "submitted='Ada'"


def test_clear_on_submit_sends_defaults_on_the_next_submit():
    def script():
        import blitnoi as st

        with st.form("name-form", clear_on_submit=True):
            name = st.text_input("Name")
            st.form_submit_button("Submit")
        st.text(f"submitted={name!r}")

    at = AppTest.from_function(script).run()
    at.text_input[0].set_value("Ada")
    at.button[0].click().run()
    assert at.text[0].value == "submitted='Ada'"

    at.button[0].click().run()
    assert at.text[0].value == "submitted=''"


def test_clear_on_submit_selectbox_uses_its_option_default():
    def script():
        import blitnoi as st

        with st.form("choice-form", clear_on_submit=True):
            choice = st.selectbox("Choice", ["a", "b"], index=0)
            st.form_submit_button("Submit")
        st.text(f"choice={choice!r}")

    at = AppTest.from_function(script).run()
    at.selectbox[0].select("b")
    at.button[0].click().run()
    assert at.text[0].value == "choice='b'"

    at.button[0].click().run()
    assert at.text[0].value == "choice='a'"


def test_clear_on_submit_keeps_an_explicit_none_pending():
    def script():
        import blitnoi as st

        with st.form("choice-form", clear_on_submit=True):
            st.selectbox("Choice", ["a", "b"], index=0)
            st.form_submit_button("Submit")

    at = AppTest.from_function(script).run()
    at.selectbox[0].select("b")
    at.button[0].click().run()
    cleared = set(at._cleared_form_ids)
    assert cleared == {"choice-form"}
    # Serializing does not consume the clear.
    at._tree.get_widget_states()
    assert at._cleared_form_ids == cleared

    at.selectbox[0].select_index(None)
    at.button[0].click()
    assert _has_pending_value(at.selectbox[0])
    assert not _use_form_clear_defaults(
        at.selectbox[0],
        submitted=_submitted_form_ids(at._tree),
        cleared=at._cleared_form_ids,
        form_clears=_form_clear_flags(at._tree),
    )


def test_clear_on_submit_follows_the_current_form_config():
    def script():
        import blitnoi as st

        should_clear = st.checkbox("Clear")
        with st.form("name-form", clear_on_submit=should_clear):
            name = st.text_input("Name")
            st.form_submit_button("Submit")
        st.text(f"submitted={name!r}")

    at = AppTest.from_function(script).run()
    at.checkbox[0].check().run()
    at.text_input[0].set_value("Ada")
    at.button[0].click().run()
    assert at.text[0].value == "submitted='Ada'"

    at.checkbox[0].uncheck().run()
    at.button[0].click().run()
    assert at.text[0].value == "submitted='Ada'"


def test_form_uploads_apply_only_on_submit():
    def script():
        import blitnoi as st

        with st.form("upload-form", clear_on_submit=True):
            uploaded = st.file_uploader("File")
            st.form_submit_button("Submit")
        st.button("Outside")
        st.text("yes" if uploaded is not None else "no")

    at = AppTest.from_function(script).run()
    at.file_uploader[0].set_value([("a.txt", b"hi", "text/plain")])
    at.run()
    assert at.text[0].value == "no"

    at.file_uploader[0].set_value([("a.txt", b"hi", "text/plain")])
    at.button[0].click().run()
    assert at.text[0].value == "yes"

    at.button[1].click().run()
    assert at.text[0].value == "yes"

    at.button[0].click().run()
    assert at.text[0].value == "no"


def test_clear_on_submit_does_not_run_format_func_on_the_default():
    def script():
        import blitnoi as st

        with st.form("choice-form", clear_on_submit=True):
            choice = st.selectbox("Choice", [1, 2], format_func=lambda x: f"#{x}")
            st.form_submit_button("Submit")
        st.text(f"choice={choice!r}")

    at = AppTest.from_function(script).run()
    at.selectbox[0].set_value(2)
    at.button[0].click().run()
    assert at.text[0].value == "choice=2"

    at.button[0].click().run()
    assert at.text[0].value == "choice=1"


def test_clear_on_submit_pills_without_default():
    def script():
        import blitnoi as st

        with st.form("choice-form", clear_on_submit=True):
            choice = st.pills("Choice", ["a", "b"])
            st.form_submit_button("Submit")
        st.text(f"choice={choice!r}")

    at = AppTest.from_function(script).run()
    at.pills[0].select("a")
    at.button[0].click().run()
    assert at.text[0].value == "choice='a'"

    at.button[0].click().run()
    assert at.text[0].value == "choice=None"


def test_clear_on_submit_pills_keeps_an_explicit_none():
    def script():
        import blitnoi as st

        with st.form("choice-form", clear_on_submit=True):
            choice = st.pills("Choice", ["a", "b"], default="a")
            st.form_submit_button("Submit")
        st.text(f"choice={choice!r}")

    at = AppTest.from_function(script).run()
    at.pills[0].select("b")
    at.button[0].click().run()
    assert at.text[0].value == "choice='b'"

    at.pills[0].set_value(None)
    at.button[0].click().run()
    assert at.text[0].value == "choice=None"


def test_form_uploads_clear_after_clear_on_submit_is_turned_on():
    def script():
        import blitnoi as st

        should_clear = st.checkbox("Clear")
        with st.form("upload-form", clear_on_submit=should_clear):
            uploaded = st.file_uploader("File")
            st.form_submit_button("Submit")
        st.text("yes" if uploaded is not None else "no")

    at = AppTest.from_function(script).run()
    at.file_uploader[0].set_value([("a.txt", b"hi", "text/plain")])
    at.button[0].click().run()
    assert at.text[0].value == "yes"

    at.checkbox[0].check().run()
    assert at.text[0].value == "yes"

    at.button[0].click().run()
    assert at.text[0].value == "yes"

    at.button[0].click().run()
    assert at.text[0].value == "no"


# A form with rules and `clear_on_submit` is cleared by the server once a
# submission is accepted (docs/specs/speci_issue_7165.md, FR-17): its block
# goes without the flag, and AppTest still sends the defaults next time.
RULED = (
    "import blitnoi as st\n"
    "with st.form('f', clear_on_submit=True):\n"
    "    name = st.text_input('Name', validator=lambda v: 'Too short.' if len(v) < 2 else None)\n"
    "    comment = st.text_input('Comment')\n"
    "    sent = st.form_submit_button('Send')\n"
    "st.text(f'sent={sent} name={name!r} comment={comment!r}')\n"
)


def test_an_accepted_submission_of_a_form_with_rules_clears_it():
    at = AppTest.from_string(RULED).run()
    at.text_input[0].set_value("Ada")
    at.text_input[1].set_value("Hello")
    at.button[0].click().run()
    assert at.text[0].value == "sent=True name='Ada' comment='Hello'"
    assert at._cleared_form_ids == {"f"}

    # An unrelated rerun keeps the clear for the next submission.
    at.run()
    at.button[0].click().run()
    assert at.text[0].value == "sent=True name='' comment=''"


def test_a_refused_submission_of_a_form_with_rules_keeps_what_it_sent():
    at = AppTest.from_string(RULED).run()
    at.text_input[0].set_value("A")
    at.text_input[1].set_value("Hello")
    at.button[0].click().run()
    assert at.text[0].value == "sent=False name='A' comment='Hello'"
    assert at._cleared_form_ids == set()

    at.text_input[0].set_value("Ada")
    at.button[0].click().run()
    assert at.text[0].value == "sent=True name='Ada' comment='Hello'"


# `get()` by attribute name (#17000).


def test_get_accepts_public_attribute_names():
    def script():
        import blitnoi as st

        st.datetime_input("When", key="when")
        st.pills("Pills", options=["A", "B"], key="pills")
        st.segmented_control("Seg", options=["X", "Y"], key="seg")
        st.help("Hello")
        with st.container(key="filters"):
            st.text("inside")
        with st.container(horizontal=True, key="toolbar"):
            st.text("tools")
        left, right = st.columns(2)
        left.text("left")
        right.text("right")
        # pylint: disable-next=unbalanced-tuple-unpacking
        tab_one, tab_two = st.tabs(["One", "Two"])
        tab_one.text("tab-one")
        tab_two.text("tab-two")

    at = AppTest.from_function(script).run()

    assert list(at.get("datetime_input")) == list(at.datetime_input)
    assert list(at.get("date_time_input")) == list(at.datetime_input)
    assert len(at.datetime_input) == 1

    assert list(at.get("pills")) == list(at.pills)
    assert list(at.get("segmented_control")) == list(at.segmented_control)
    assert len(at.get("button_group")) == 2
    assert at.get("pills")[0].key == "pills"
    assert at.get("segmented_control")[0].key == "seg"

    assert list(at.get("columns")) == list(at.columns)
    assert list(at.get("column")) == list(at.columns)
    assert len(at.get("columns")) == 2

    assert list(at.get("help")) == list(at.get("help_info"))
    assert len(at.get("help")) == 1
    assert at.get("help")[0].type == "help_info"

    assert list(at.get("container")) == list(at.container)
    assert {node.key for node in at.get("container")} == {"filters", "toolbar"}

    assert list(at.get("tabs")) == list(at.tabs)
    assert list(at.get("tab")) == list(at.tabs)
    assert len(at.get("tabs")) == 2
    assert list(at.get("not_an_element")) == []


# `st.space` (#17208).


def test_space():
    def script():
        import blitnoi as st

        st.space()
        st.space("stretch")
        st.space(100)
        with st.container(key="box"):
            st.space("large")

    at = AppTest.from_function(script).run()
    assert not at.exception
    assert at.space.len == 4
    assert isinstance(at.space[0], Space)
    expected = ["small", "stretch", 100, "large"]
    assert [s.value for s in at.space] == expected
    assert [s.size for s in at.space] == expected
    assert list(at.get("space")) == list(at.space)
    assert at.container("box").space[0].value == "large"
    assert "size='small'" in repr(at.space[0])

    with pytest.raises(AppTestError, match="set_value"):
        at.space[0].set_value("large")


@pytest.mark.parametrize(
    "size", ["xxsmall", "xsmall", "small", "medium", "large", "xlarge", "xxlarge"]
)
def test_space_named_size(size):
    at = AppTest.from_string(f"import blitnoi as st\nst.space({size!r})").run()
    assert not at.exception
    assert at.space[0].value == size
    assert at.space[0].size == size


# Multi-select pills take `set_value(None)` as no selection.


def test_button_group_multi_set_value_none():
    def script():
        import blitnoi as st

        choice = st.pills(
            "p", options=["a", "b"], selection_mode="multi", default=["a"]
        )
        st.text(repr(choice))

    at = AppTest.from_function(script).run()
    assert at.pills[0].value == ["a"]
    at.pills[0].set_value(None).run()
    assert at.pills[0].value == []
    assert at.text[0].value == "[]"


# Single-valued query parameters (#17191).


def test_query_params_set_on_apptest_reach_the_script_as_strings():
    def script():
        import blitnoi as st

        st.json(st.query_params.to_dict())

    at = AppTest.from_function(script)
    at.query_params["foo"] = 5
    at.query_params["bar"] = "baz"
    at.run()
    assert at.json[0].value == '{"foo": "5", "bar": "baz"}'
    assert at.query_params["foo"] == "5"
    assert at.query_params["bar"] == "baz"


def test_query_params_set_by_the_app_stay_strings():
    def script():
        import blitnoi as st

        st.query_params["foo"] = "bar"

    at = AppTest.from_function(script).run()
    assert at.query_params["foo"] == "bar"


def test_query_params_round_trip():
    def script():
        import blitnoi as st

        st.query_params["from_app"] = "bar"

    at = AppTest.from_function(script)
    at.query_params["x"] = "1"
    at.query_params["one"] = ["solo"]
    at.query_params["tags"] = ["a", "b"]
    at.query_params["empty"] = ""
    at.run()

    expected = {
        "x": "1",
        "one": "solo",
        "tags": ["a", "b"],
        "empty": "",
        "from_app": "bar",
    }
    assert at.query_params == expected
    # The next run encodes the collapsed values again: they stay as they are.
    at.run()
    assert at.query_params == expected


# Iconed expanders stay out of `at.status` (#17162).


def test_an_expander_with_an_icon_is_not_a_status():
    def script():
        import blitnoi as st

        st.expander("expander with a status-like icon", icon=":material/check:")
        with st.status("Working", state="complete"):
            st.text("done")

    at = AppTest.from_function(script).run()
    assert len(at.expander) == 1
    assert at.expander[0].label == "expander with a status-like icon"
    assert at.expander[0].icon == ":material/check:"
    assert len(at.status) == 1
    assert at.status[0].state == "complete"
