# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The rules a form checks when it is submitted, a Blitnoï extension
(docs/specs/speci_issue_7165.md)."""

import re

import pytest

from blitnoi import _blitnoi_fields, _config, _i18n
from blitnoi.errors import StreamlitAPIException
from blitnoi.testing.v1 import AppTest
from blitnoi.testing.v1.util import patch_config_options

SUMMARY_ONE = (
    "This form was not submitted. Fix the 1 error in the form and submit again."
)


def test_hidden_required_widgets_do_not_block_submission():
    at = AppTest.from_string(
        "import blitnoi as st\n"
        "with st.form('f'):\n"
        "    if st.session_state.get('show', True):\n"
        "        st.multiselect('Name', ['a', 'b'], required=True, key='name')\n"
        "    sent = st.form_submit_button('Send')\n"
        "st.text(str(sent))\n"
    ).run()
    at.session_state["show"] = False
    at.run()
    at.button[0].click().run()
    assert not at.exception
    assert not at.error
    assert at.text[0].value == "True"


def test_removing_a_form_forgets_its_errors():
    at = AppTest.from_string(
        "import blitnoi as st\n"
        "if st.session_state.get('show', True):\n"
        "    with st.form('f'):\n"
        "        st.multiselect('Name', ['a', 'b'], required=True, key='name')\n"
        "        st.form_submit_button('Send')\n"
    ).run()
    at.button[0].click().run()
    assert len(at.error) == 2
    at.session_state["show"] = False
    at.run()
    at.session_state["show"] = True
    at.run()
    assert not at.error


def test_widget_rules_follow_the_latest_render_order():
    at = AppTest.from_string(
        "import blitnoi as st\n"
        "st.session_state.setdefault('checked', [])\n"
        "def check(value):\n"
        "    st.session_state.checked.append(value)\n"
        "with st.form('f'):\n"
        "    for name in st.session_state.get('order', ['a', 'b']):\n"
        "        st.text_area(name, value=name, key=name, validator=check)\n"
        "    st.form_submit_button('Send')\n"
    ).run()
    at.session_state["order"] = ["b", "a"]
    at.run()
    at.button[0].click().run()
    assert at.session_state["checked"] == ["b", "a"]


def test_fields_without_rules_are_not_deserialized_by_validation():
    from blitnoi._state import SessionState, WidgetMetadata

    state = SessionState()
    state.set_form_validator("f", None)
    calls = []
    state.register_widget(
        WidgetMetadata("plain", calls.append, "string_value", form_id="f"),
        None,
    )
    calls.clear()
    # Simulate a fresh, lazily decoded browser value.
    from blitnoi._state import _Serialized

    state._new_widget_state["plain"] = _Serialized("string_value", "large payload")
    assert state._form_rules_of("f") == (None, {})
    assert calls == []


def test_fragment_cleanup_keeps_other_forms_and_releases_removed_validators():
    from blitnoi._state import SessionState

    state = SessionState()
    for form_id, fragment_id in (("main", ""), ("a", "first"), ("b", "second")):
        state.set_form_validator(form_id, lambda: None, fragment_id=fragment_id)
        state.note_form_rules(form_id, True)
    state._form_errors = {key: {"field": "Error"} for key in ("main", "a", "b")}
    state._form_summaries = dict.fromkeys(("main", "a", "b"), SUMMARY_ONE)

    state.forget_forms_but([], ["first"])

    assert set(state._form_errors) == {"main", "b"}
    assert set(state._form_summaries) == {"main", "b"}
    assert set(state._form_validators) == {"main", "b"}
    assert set(state._form_widgets) == {"main", "b"}
    assert not state.form_had_rules("a")


def app(body: str, before: str = "") -> AppTest:
    """A one-form app, run once."""
    return AppTest.from_string(
        f"import blitnoi as st\n\n{before}\nwith st.form('f'):\n{body}\n"
    ).run()


def messages(at: AppTest) -> list[str]:
    return [error.value for error in at.error]


def test_a_required_field_refuses_the_submission():
    at = app(
        "    name = st.multiselect('Name', ['a', 'b'], required=True)\n"
        "    sent = st.form_submit_button('Send')\n"
        "st.text(f'sent={sent}')"
    )
    at.button[0].click().run()

    assert messages(at) == ["This field is required.", SUMMARY_ONE]
    assert at.text[0].value == "sent=False"


def test_a_refused_submission_keeps_what_the_user_typed():
    at = app(
        "    name = st.text_area('Name')\n"
        "    born = st.multiselect('Born', ['a', 'b'], required=True)\n"
        "    st.form_submit_button('Send')\n"
        "st.text(st.session_state.get('x', ''))"
    )
    at.text_area[0].set_value("Ada")
    at.button[0].click().run()

    assert at.text_area[0].value == "Ada"
    assert messages(at) == ["This field is required.", SUMMARY_ONE]


def test_a_ticked_box_is_not_taken_for_the_submission():
    at = app(
        "    st.checkbox('Terms', key='terms')\n"
        "    st.multiselect('Name', ['a', 'b'], required=True)\n"
        "    sent = st.form_submit_button('Send')\n"
        "st.text(f'sent={sent} terms={st.session_state.terms}')"
    )
    at.checkbox[0].set_value(True)
    at.button[0].click().run()

    # The box holds True as a submit button does; only the button submits.
    assert messages(at) == ["This field is required.", SUMMARY_ONE]
    assert at.text[0].value == "sent=False terms=True"


def test_required_takes_its_own_message():
    at = app(
        "    st.checkbox('Terms', required='You must accept the terms.')\n"
        "    st.form_submit_button('Send')"
    )
    at.button[0].click().run()

    assert messages(at)[0] == "You must accept the terms."


def test_a_validator_checks_a_value_that_is_there():
    at = app(
        "    st.number_input('Age', value=None, step=1,\n"
        "        validator=lambda v: 'Too young.' if v < 18 else None)\n"
        "    sent = st.form_submit_button('Send')\n"
        "st.text(f'sent={sent}')"
    )
    at.number_input[0].set_value(12)
    at.button[0].click().run()
    assert messages(at) == ["Too young.", SUMMARY_ONE]

    at.number_input[0].set_value(20)
    at.button[0].click().run()
    assert messages(at) == []
    assert at.text[0].value == "sent=True"


def test_a_validator_leaves_an_empty_optional_field_alone():
    at = app(
        "    st.text_area('Nickname', validator=lambda v: 'Too short.')\n"
        "    sent = st.form_submit_button('Send')\n"
        "st.text(f'sent={sent}')"
    )
    at.button[0].click().run()

    assert messages(at) == []
    assert at.text[0].value == "sent=True"


def test_skip_validation_submits_without_checking():
    at = app(
        "    st.multiselect('Name', ['a', 'b'], required=True)\n"
        "    sent = st.form_submit_button('Send')\n"
        "    left = st.form_submit_button('Cancel', skip_validation=True)\n"
        "st.text(f'sent={sent} left={left}')"
    )
    at.button[1].click().run()

    assert messages(at) == []
    assert at.text[0].value == "sent=False left=True"


def test_a_form_validator_speaks_for_the_form():
    at = AppTest.from_string(
        "import blitnoi as st\n\n"
        "def check():\n    return 'Tell us more.'\n\n"
        "with st.form('f', validator=check):\n"
        "    st.text_area('Name', key='name')\n"
        "    sent = st.form_submit_button('Send')\n"
        "st.text(f'sent={sent}')\n"
    ).run()
    at.button[0].click().run()

    assert messages(at) == ["Tell us more."]
    assert at.text[0].value == "sent=False"


def test_a_form_validator_names_widgets_by_key():
    at = AppTest.from_string(
        "import blitnoi as st\n\n"
        "def check():\n"
        "    return {'end': 'The end date must be after the start date.'}\n\n"
        "with st.form('f', validator=check):\n"
        "    st.text_area('Start', key='start')\n"
        "    st.text_area('End', key='end')\n"
        "    sent = st.form_submit_button('Send')\n"
        "st.text(f'sent={sent}')\n"
    ).run()
    at.button[0].click().run()

    assert messages(at) == [
        "The end date must be after the start date.",
        SUMMARY_ONE,
    ]
    assert at.text[0].value == "sent=False"


def test_errors_stay_until_the_next_submission():
    at = AppTest.from_string(
        "import blitnoi as st\n\n"
        "st.checkbox('Elsewhere', key='elsewhere')\n"
        "with st.form('f'):\n"
        "    st.multiselect('Name', ['a', 'b'], required=True)\n"
        "    st.form_submit_button('Send')\n"
    ).run()
    at.button[0].click().run()
    assert messages(at) == ["This field is required.", SUMMARY_ONE]

    # A rerun that is not a submission neither checks the rules again nor
    # forgets what the last submission found.
    at.checkbox[0].set_value(True).run()

    assert messages(at) == ["This field is required.", SUMMARY_ONE]


def test_forms_do_not_share_their_errors():
    at = AppTest.from_string(
        "import blitnoi as st\n\n"
        "with st.form('one'):\n"
        "    st.multiselect('Name', ['a', 'b'], required=True)\n"
        "    st.form_submit_button('Send one')\n"
        "with st.form('two'):\n"
        "    st.multiselect('Other', ['a', 'b'], required=True)\n"
        "    st.form_submit_button('Send two')\n"
    ).run()
    at.button[0].click().run()
    assert messages(at) == ["This field is required.", SUMMARY_ONE]

    at.button[1].click().run()

    assert messages(at) == [
        "This field is required.",
        SUMMARY_ONE,
        "This field is required.",
        SUMMARY_ONE,
    ]


def test_a_form_without_rules_is_unchanged():
    at = app(
        "    name = st.text_area('Name')\n"
        "    sent = st.form_submit_button('Send')\n"
        "st.text(f'sent={sent}')"
    )
    at.button[0].click().run()

    assert messages(at) == []
    assert at.text[0].value == "sent=True"


@pytest.mark.parametrize(
    ("widget", "message"),
    [
        (
            "st.multiselect('Name', ['a', 'b'], required=1)",
            "must be True, False or a message string, not int",
        ),
        (
            "st.multiselect('Name', ['a', 'b'], required='')",
            "cannot be an empty string",
        ),
        (
            "st.text_area('Name', validator='no')",
            "must be a callable or None, not str",
        ),
    ],
)
def test_the_parameters_are_checked(widget, message):
    at = app(f"    {widget}\n    st.form_submit_button('Send')")

    assert at.exception, "the call should have raised"
    assert message in at.exception[0].value


def test_the_rules_need_a_form():
    at = AppTest.from_string(
        "import blitnoi as st\n\nst.multiselect('Name', ['a', 'b'], required=True)\n"
    ).run()

    assert at.exception
    assert "only be used on widgets inside st.form" in at.exception[0].value


def test_a_widget_says_what_its_rules_are():
    at = app(
        "    st.multiselect('Name', ['a', 'b'], required='Tell us your name.')\n"
        "    st.text_area('Nickname')\n"
        "    st.form_submit_button('Send')"
    )

    assert at.multiselect[0].required == "Tell us your name."
    assert at.text_area[0].required is False
    assert at.multiselect[0].validation_error is None


def test_a_widget_says_what_the_last_submission_found():
    at = app(
        "    st.multiselect('Name', ['a', 'b'], required=True)\n    st.form_submit_button('Send')"
    )
    at.button[0].click().run()
    assert at.multiselect[0].validation_error == "This field is required."

    at.multiselect[0].set_value(["a"])
    at.button[0].click().run()

    assert at.multiselect[0].validation_error is None


def test_pills_keeps_streamlits_required():
    at = app(
        "    st.pills('Size', ['S', 'M'], required=True)\n"
        "    sent = st.form_submit_button('Send')\n"
        "st.text(f'sent={sent}')"
    )
    at.button[0].click().run()

    # Streamlit's `required` means "cannot deselect": it refuses nothing.
    assert at.button_group[0].required is True
    assert at.button_group[0].validation_error is None
    assert at.text[0].value == "sent=True"


def form_blocks(at: AppTest) -> list[tuple[bool, int | None]]:
    """The form blocks the last run sent, in order, as (clear_on_submit,
    blitnoi_form_clear), but for those that move focus (`focuses`)."""
    return [(clear, number) for clear, number, focus in _forms(at) if focus is None]


def focuses(at: AppTest) -> list[int]:
    """The numbers of the form blocks the last run sent to move focus."""
    return [focus for *_, focus in _forms(at) if focus is not None]


def _forms(at: AppTest) -> list[tuple[bool, int | None, int | None]]:
    blocks = []
    for message in at._last_messages:
        if message.WhichOneof("type") != "delta":
            continue
        if message.delta.WhichOneof("type") != "add_block":
            continue
        block = message.delta.add_block
        if block.WhichOneof("type") == "form":
            blocks.append(
                (
                    block.form.clear_on_submit,
                    _blitnoi_fields.varint(block, 1004),
                    _blitnoi_fields.varint(block, 1007),
                )
            )
    return blocks


CLEARING = (
    "import blitnoi as st\n\n"
    "with st.form('f', clear_on_submit=True):\n"
    "    name = st.multiselect('Name', ['a', 'b'], required=True)\n"
    "    comment = st.text_area('Comment')\n"
    "    sent = st.form_submit_button('Send')\n"
    "    st.form_submit_button('Cancel', skip_validation=True)\n"
    "st.text(f'sent={sent} name={name} comment={comment}')\n"
)


def test_a_form_with_rules_is_not_cleared_by_the_browser():
    at = AppTest.from_string(CLEARING).run()

    # Sent as asked, then again once the first rule says the server clears.
    assert form_blocks(at) == [(True, None), (False, None)]

    at.run()

    # The form had rules in its last run: it goes without the flag at once.
    assert form_blocks(at) == [(False, None)]


def test_a_form_validator_is_known_before_the_block_goes():
    at = AppTest.from_string(
        "import blitnoi as st\n\n"
        "with st.form('f', clear_on_submit=True, validator=lambda: None):\n"
        "    st.text_area('Name')\n"
        "    st.form_submit_button('Send')\n"
    ).run()

    assert not at.exception
    assert form_blocks(at) == [(False, None)]


def test_a_refused_submission_of_a_clearing_form_clears_nothing():
    at = AppTest.from_string(CLEARING).run()
    at.text_area[0].set_value("Hello")
    at.button[0].click().run()

    assert messages(at) == ["This field is required.", SUMMARY_ONE]
    assert at.text[0].value == "sent=False name=[] comment=Hello"
    assert form_blocks(at) == [(False, None)]
    assert at.text_area[0].value == "Hello"
    # The browser moves focus to the field in error.
    assert len(focuses(at)) == 1


def test_an_accepted_submission_clears_the_form_once_its_run_ends():
    at = AppTest.from_string(CLEARING).run()
    at.multiselect[0].set_value(["a"])
    at.text_area[0].set_value("Hello")
    at.button[0].click().run()

    # The run sees what was submitted; the browser clears the form after.
    assert messages(at) == []
    assert at.text[0].value == "sent=True name=['a'] comment=Hello"
    ((first, none), (last, clear)) = form_blocks(at)
    assert (first, none, last) == (False, None, False)
    assert clear is not None
    assert clear > 0

    at.multiselect[0].set_value(["b"])
    at.button[0].click().run()

    # Each clear has a number of its own, which the browser watches change.
    assert form_blocks(at)[-1][1] not in (None, clear)


def test_a_button_that_skips_the_rules_clears_the_form_too():
    at = AppTest.from_string(CLEARING).run()
    at.button[1].click().run()

    assert messages(at) == []
    assert form_blocks(at)[-1][1] is not None


def test_a_form_that_drops_its_rules_is_cleared_by_the_browser_again():
    at = AppTest.from_string(
        "import blitnoi as st\n\n"
        "rules = st.session_state.setdefault('rules', True)\n"
        "with st.form('f', clear_on_submit=True):\n"
        "    st.multiselect('Name', ['a', 'b'], required=rules)\n"
        "    st.form_submit_button('Send')\n"
    ).run()
    at.session_state["rules"] = False
    at.run()

    # Sent without the flag, as last time, then with it, as asked.
    assert form_blocks(at) == [(False, None), (True, None)]

    at.run()

    assert form_blocks(at) == [(True, None)]


def test_a_rerun_after_an_accepted_submission_still_clears_the_form():
    at = AppTest.from_string(
        "import blitnoi as st\n\n"
        "if st.session_state.pop('saved', False):\n"
        "    st.text('saved')\n"
        "with st.form('f', clear_on_submit=True):\n"
        "    name = st.multiselect('Name', ['a', 'b'], required=True)\n"
        "    if st.form_submit_button('Send'):\n"
        "        st.session_state.saved = True\n"
        "        st.rerun()\n"
    ).run()
    at.multiselect[0].set_value(["a"])
    at.button[0].click().run()

    assert at.text[0].value == "saved"
    assert not at.exception
    # The run that asked for the rerun showed the form, and cleared it.
    assert form_blocks(at) == [(False, None)]


def test_a_form_that_clears_without_rules_is_unchanged():
    at = AppTest.from_string(
        "import blitnoi as st\n\n"
        "with st.form('f', clear_on_submit=True):\n"
        "    name = st.multiselect('Name', ['a', 'b'], required=False, validator=None)\n"
        "    sent = st.form_submit_button('Send', skip_validation=True)\n"
        "st.text(f'sent={sent}')\n"
    ).run()
    assert form_blocks(at) == [(True, None)]

    at.button[0].click().run()

    assert not at.exception
    assert at.text[0].value == "sent=True"
    assert form_blocks(at) == [(True, None)]


@pytest.fixture
def config():
    yield _config
    _config._reset()


MARKED = (
    "    st.multiselect('Name', ['a', 'b'], required=True)\n"
    "    st.multiselect('Nickname', ['a', 'b'])\n"
    "    st.multiselect('Code', ['a', 'b'], required=True, label_visibility='collapsed')\n"
    "    st.checkbox('I accept the terms', required='Accept them.')\n"
    "    st.form_submit_button('Send')"
)


def test_a_required_label_shows_a_red_asterisk():
    at = app(MARKED)

    shown = [widget.proto.label for widget in (*at.multiselect, *at.checkbox)]
    assert shown == [
        "Name :red[\\*]",
        "Nickname",
        "Code",
        "I accept the terms :red[\\*]",
    ]
    # AppTest reports the label the app gave.
    assert [widget.label for widget in at.multiselect] == ["Name", "Nickname", "Code"]
    assert at.checkbox[0].label == "I accept the terms"
    assert at.multiselect[0].required is True


def test_the_marker_takes_no_part_in_the_widget_s_identity():
    at = app(
        "    st.multiselect('Name', ['a', 'b'], key='name',\n"
        "        required=st.session_state.get('required', False))\n"
        "    st.form_submit_button('Send')"
    )
    at.multiselect[0].set_value(["a"])
    at.button[0].click().run()
    plain = at.multiselect[0].id
    at.session_state["required"] = True
    at.run()

    assert at.multiselect[0].proto.label == "Name :red[\\*]"
    assert at.multiselect[0].id == plain
    assert at.multiselect[0].value == ["a"]


def test_the_option_turns_the_marker_off(config):
    config._update_config_with_toml(
        "[blitnoi.forms]\nshowRequiredMarker = false\n", "config.toml"
    )
    at = app(MARKED)

    assert at.multiselect[0].proto.label == "Name"
    assert at.multiselect[0].label == "Name"
    assert at.multiselect[0].required is True
    assert st_get_option("blitnoi.forms.showRequiredMarker") is False


def st_get_option(key):
    import blitnoi as bn

    return bn.get_option(key)


def test_the_option_is_read_but_not_set_by_scripts():
    import blitnoi as bn

    assert bn.get_option("blitnoi.forms.showRequiredMarker") is True
    with pytest.raises(StreamlitAPIException) as info:
        bn.set_option("blitnoi.forms.showRequiredMarker", False)
    assert info.value.error_id == "config-option-not-scriptable"


def test_a_datetime_input_takes_a_validator():
    at = app(
        "    import datetime\n"
        "    st.multiselect('When', ['a', 'b'], required=True)\n"
        "    st.datetime_input('Until', value=datetime.datetime(2026, 1, 1),\n"
        "        validator=lambda v: 'Too early.' if v.year < 2027 else None)\n"
        "    sent = st.form_submit_button('Send')\n"
        "st.text(f'sent={sent}')"
    )
    at.button[0].click().run()

    assert messages(at) == [
        "This field is required.",
        "Too early.",
        "This form was not submitted. Fix the 2 errors in the form and submit again.",
    ]
    assert at.text[0].value == "sent=False"


@pytest.mark.parametrize("command", ["pills", "segmented_control"])
@pytest.mark.parametrize("selection", ["single", "multi"])
def test_a_button_group_shows_its_error(command, selection):
    at = app(
        f"    st.{command}('Size', ['S', 'M'], default='S', "
        f"selection_mode={selection!r},\n"
        "        validator=lambda v: 'Pick another.')\n"
        "    st.form_submit_button('Send')"
    )
    at.button[0].click().run()

    assert messages(at) == ["Pick another.", SUMMARY_ONE]


def test_the_widgets_tell_the_browser_their_rules():
    at = app(
        "    st.multiselect('Name', ['a', 'b'], required=True)\n"
        "    st.text_area('Nickname')\n"
        "    st.form_submit_button('Send')"
    )
    name, nickname = at.multiselect[0].proto, at.text_area[0].proto

    # Option B: the message of `required`, then the error, for the patched
    # frontend; nothing on a widget without rules, which goes as on Streamlit.
    assert _blitnoi_fields.string(name, 1006) == "This field is required."
    assert _blitnoi_fields.string(name, 1005) is None
    assert _blitnoi_fields.string(nickname, 1005) is None
    assert _blitnoi_fields.string(nickname, 1006) is None

    at.button[0].click().run()

    name = at.multiselect[0].proto
    assert _blitnoi_fields.string(name, 1005) == "This field is required."
    field_alert, summary = (alert.proto for alert in at.error)
    assert _blitnoi_fields.string(field_alert, 1008) == at.multiselect[0].id
    assert _blitnoi_fields.string(summary, 1008) == ""


@pytest.mark.parametrize(
    "message",
    [
        "<img src=x onerror=alert(1)>",
        "[a link](https://example.com) and *stars* and `code` and $x$",
        ":red[colored] :smile: &amp; # heading",
        "1. a list\n- another\ntwo lines",
    ],
)
def test_a_message_is_shown_as_it_is_written(message):
    at = app(
        "    st.text_area('Name', value='x',\n"
        f"        validator=lambda v: {message!r})\n"
        "    st.form_submit_button('Send')"
    )
    at.button[0].click().run()

    assert at.error[0].value == message
    # Markdown that shows each character as it is: no markup is left bare.
    assert re.search(r"(?<!\\)[<>\[\]*`$:&]", at.error[0].proto.body) is None


COLUMNS_FORM = (
    "import blitnoi as st\n"
    "with st.form('f'):\n"
    "    st.multiselect('Name', ['a', 'b'], required=True, key='name')\n"
    "    with st.container():\n"
    "        st.text('before the buttons')\n"
    "    ok, cancel = st.columns(2)\n"
    "    ok.form_submit_button('Send')\n"
    "    cancel.form_submit_button('Cancel', skip_validation=True)\n"
)


def kinds(block):
    return [
        getattr(child, "type", type(child).__name__)
        for child in block.children.values()
    ]


def test_the_summary_spans_the_form_when_the_button_is_in_columns():
    at = AppTest.from_string(COLUMNS_FORM).run()
    at.button[0].click().run()

    form = at.main.children[0]
    # Right before the columns, in the form itself, not in the first column.
    assert kinds(form) == [
        "multiselect", "error", "empty", "flex_container", "error", "flex_container"
    ]  # fmt: skip
    assert form.children[4].value == SUMMARY_ONE
    columns = form.children[5]
    assert [kinds(column) for column in columns.children.values()] == [
        ["button"],
        ["button"],
    ]


def test_the_places_kept_for_a_summary_show_nothing():
    at = AppTest.from_string(COLUMNS_FORM).run()
    at.button[0].click().run()

    assert [alert.value for alert in at.error] == [
        "This field is required.",
        SUMMARY_ONE,
    ]
    assert at.text[0].value == "before the buttons"


def test_a_form_without_a_summary_keeps_no_place():
    at = AppTest.from_string(COLUMNS_FORM).run()

    assert kinds(at.main.children[0]) == [
        "multiselect",
        "flex_container",
        "flex_container",
    ]


def test_the_summary_stays_before_a_button_right_in_the_form():
    at = AppTest.from_string(
        "import blitnoi as st\n"
        "with st.form('f'):\n"
        "    with st.container():\n"
        "        st.multiselect('Name', ['a', 'b'], required=True, key='name')\n"
        "    st.form_submit_button('Send')\n"
    ).run()
    at.button[0].click().run()

    assert kinds(at.main.children[0]) == ["empty", "flex_container", "error", "button"]


@pytest.fixture
def no_catalogs():
    # Translations added by a script stay in the process: each test starts
    # and ends without any.
    _i18n.catalogs.clear()
    yield
    _i18n.catalogs.clear()


def test_the_texts_of_the_rules_follow_the_session_s_language(no_catalogs):
    script = (
        "import blitnoi as st\n"
        "st.ext.i18n.add_translations('fr', {\n"
        "    ('blitnoi', 'This field is required.'): 'Ce champ est obligatoire.',\n"
        "    ('blitnoi', 'This form was not submitted. Fix the {n} error in the form "
        "and submit again.'):\n"
        "        'Le formulaire n’a pas été envoyé : corrigez l’erreur ({n}).',\n"
        "    ('blitnoi', 'This form was not submitted. Fix the {n} errors in the form "
        "and submit again.'):\n"
        "        'Le formulaire n’a pas été envoyé : corrigez les {n} erreurs.',\n"
        "})\n"
        "with st.form('f'):\n"
        "    st.multiselect('Name', ['a', 'b'], required=True, key='name')\n"
        "    st.multiselect('City', ['a', 'b'], required=True, key='city')\n"
        "    st.form_submit_button('Send')\n"
    )
    with patch_config_options({"blitnoi.i18n.translateBuiltins": True}):
        at = AppTest.from_string(script)
        at.context = {"locale": "fr-FR"}
        at.run()
        at.button[0].click().run()

    assert (
        _blitnoi_fields.string(at.multiselect[0].proto, 1005)
        == "Ce champ est obligatoire."
    )
    assert [alert.value for alert in at.error] == [
        "Ce champ est obligatoire.",
        "Ce champ est obligatoire.",
        "Le formulaire n’a pas été envoyé : corrigez les 2 erreurs.",
    ]


def test_without_translation_the_texts_of_the_rules_stay_english(no_catalogs):
    with patch_config_options({"blitnoi.i18n.translateBuiltins": True}):
        at = AppTest.from_string(COLUMNS_FORM)
        at.context = {"locale": "fr-FR"}
        at.run()
        at.button[0].click().run()

    assert [alert.value for alert in at.error] == [
        "This field is required.",
        SUMMARY_ONE,
    ]


def test_the_texts_of_the_rules_are_in_the_template_of_the_catalogs():
    from pathlib import Path

    from blitnoi import _form_rules

    template = Path(__file__).parents[1] / "docs" / "i18n" / "blitnoi-builtins.pot"
    names = set(
        re.findall(
            r'^msgid "(.+)"$', template.read_text(encoding="utf-8"), re.MULTILINE
        )
    )
    texts = {
        _form_rules.REQUIRED_MESSAGE,
        _form_rules.SUMMARY_ONE,
        _form_rules.SUMMARY_MANY,
    }
    assert texts <= names


# Streamlit's own `required` on st.text_input and st.number_input, since 1.65,
# and on st.text_area, st.selectbox and the date and time inputs, since 1.67:
# a flag the browser checks, which replaces Blitnoï's on these widgets.

STREAMLIT_REQUIRED = {
    "text_area": "st.text_area('Field', required=True)",
    "selectbox": "st.selectbox('Field', ['a', 'b'], index=None, required=True)",
    "date_input": "st.date_input('Field', value=None, required=True)",
    "time_input": "st.time_input('Field', value=None, required=True)",
    "datetime_input": "st.datetime_input('Field', value=None, required=True)",
}


@pytest.mark.parametrize("command", sorted(STREAMLIT_REQUIRED))
def test_the_1_67_widgets_take_streamlit_s_required(command):
    call = STREAMLIT_REQUIRED[command]
    inner = call.replace("'Field'", "'Inner'")
    at = AppTest.from_string(
        "import blitnoi as st\n\n"
        f"{call}\n"
        "with st.form('f'):\n"
        f"    {inner}\n"
        "    sent = st.form_submit_button('Send')\n"
        "st.text(f'sent={sent}')\n"
    ).run()
    at.button[0].click().run()

    # Outside a form too, and nothing on the server refuses the submission.
    assert not at.exception
    widgets = at.get(command)
    assert [w.proto.required for w in widgets] == [True, True]
    assert messages(at) == []
    assert at.text[0].value == "sent=True"
    # No marker, no Blitnoï field: the browser marks the field itself.
    assert [w.proto.label for w in widgets] == ["Field", "Inner"]


@pytest.mark.parametrize("command", sorted(STREAMLIT_REQUIRED))
def test_a_1_67_required_message_is_refused(command):
    call = STREAMLIT_REQUIRED[command].replace("required=True", "required='Tell us.'")
    at = AppTest.from_string(f"import blitnoi as st\n\n{call}\n").run()

    assert at.exception[0].proto.message.startswith(
        f"`required` takes True or False on st.{command}"
    )
    assert "`validator`" in at.exception[0].value


def test_text_and_number_inputs_take_streamlit_s_required():
    at = AppTest.from_string(
        "import blitnoi as st\n\n"
        "st.text_input('Name', required=True)\n"
        "st.number_input('Age', value=None, required=True)\n"
        "with st.form('f'):\n"
        "    name = st.text_input('Nickname', required=True)\n"
        "    sent = st.form_submit_button('Send')\n"
        "st.text(f'sent={sent}')\n"
    ).run()
    at.button[0].click().run()

    # Outside a form too, and nothing on the server refuses the submission.
    assert not at.exception
    assert [w.proto.required for w in at.text_input] == [True, True]
    assert at.number_input[0].proto.required is True
    assert messages(at) == []
    assert at.text[0].value == "sent=True"
    # No marker, no Blitnoï field: the browser marks the field itself.
    assert [w.proto.label for w in at.text_input] == ["Name", "Nickname"]


def test_required_enters_the_id_of_an_unkeyed_input_only():
    at = AppTest.from_string(
        "import blitnoi as st\n\n"
        "required = st.session_state.get('required', False)\n"
        "st.text_input('Name', required=required)\n"
        "st.text_input('Keyed', key='k', required=required)\n"
        "st.number_input('Age', required=required)\n"
    ).run()

    def ids():
        return [w.id for w in (*at.text_input, *at.number_input)]

    unkeyed, keyed, number = ids()
    at.session_state["required"] = True
    at.run()

    assert ids()[0] != unkeyed
    assert ids()[1] == keyed
    assert ids()[2] != number


@pytest.mark.parametrize("widget", ["text_input('Name'", "number_input('Age'"])
def test_a_required_message_is_refused_with_a_pointer_to_validator(widget):
    at = AppTest.from_string(
        f"import blitnoi as st\n\nst.{widget}, required='Tell us.')\n"
    ).run()

    assert at.exception[0].proto.message.startswith(
        "`required` takes True or False on st."
    )
    assert "`validator`" in at.exception[0].value
