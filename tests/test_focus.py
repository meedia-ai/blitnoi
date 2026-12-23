# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Focus on a widget, a Blitnoï extension (docs/specs/speci_issue_3899.md):
`focus=True` sends one field on the element, which the patched bundle reads;
without it, the element is Streamlit's, byte for byte."""

import pytest

import blitnoi as bn
from blitnoi import _blitnoi, _blitnoi_fields, _focus
from blitnoi.errors import StreamlitAPIException
from blitnoi.testing.v1 import AppTest


def _bytes(delta) -> bytes:
    return delta.__reduce__()[1][0]


def _button():
    return _blitnoi.button(
        "id",
        "label",
        help="",
        is_form_submitter=False,
        form_id="",
        button_type="secondary",
        disabled=False,
        icon="",
        icon_position=0,
        shortcut="",
        wrap=None,
        width="content",
        size=0,
    )


def test_without_focus_the_element_is_streamlit_s_byte_for_byte():
    delta = _button()
    stock = _bytes(delta)

    assert _focus.mark(delta, False) is delta
    assert _bytes(delta) == stock


def test_with_focus_the_element_ends_with_the_field():
    delta = _button()
    stock = _bytes(delta)
    _focus.mark(delta, True)

    marked = _bytes(delta)
    assert marked != stock
    # Field 1010, varint, true: tag 1010 << 3 | 0 = 8080, then 1 (FR-2).
    assert marked.endswith(b"\x90\x3f\x01")


@pytest.mark.parametrize("value", ["yes", 1, None])
def test_a_non_bool_focus_raises(value):
    with pytest.raises(StreamlitAPIException) as error:
        _focus.check(value)
    assert error.value.error_id == "focus-not-bool"

    at = AppTest.from_string(
        f"import blitnoi as bn\nbn.text_input('q', focus={value!r})"
    ).run()
    assert "focus-not-bool" in str(at.exception[0].value) or (
        at.exception and "focus" in at.exception[0].value
    )


SCRIPT = """
import blitnoi as bn
bn.text_input("q", focus=True)
bn.text_input("r")
bn.text_area("ta", focus=True)
bn.number_input("n", focus=True)
bn.selectbox("s", ["a"], focus=True)
bn.multiselect("m", ["a"], focus=True)
bn.date_input("d", focus=True)
bn.time_input("t", focus=True)
bn.datetime_input("dt", focus=True)
bn.slider("sl", focus=True)
bn.select_slider("ss", ["a", "b"], focus=True)
bn.checkbox("c", focus=True)
bn.toggle("tg", focus=True)
bn.radio("rd", ["a"], focus=True)
bn.color_picker("cp", focus=True)
bn.file_uploader("f", focus=True)
bn.audio_input("ai", focus=True)
bn.camera_input("ci", focus=True)
bn.pills("p", ["a"], focus=True)
bn.segmented_control("sc", ["a"], focus=True)
bn.feedback("thumbs", focus=True)
bn.button("b", focus=True)
bn.download_button("db", data=b"x", focus=True)
bn.chat_input("say", focus=True)
with bn.form("form"):
    bn.text_input("in form", focus=True)
    bn.form_submit_button("ok", focus=True)
"""


def test_every_command_of_the_specification_takes_focus_and_apptest_shows_it():
    at = AppTest.from_string(SCRIPT).run()

    assert not at.exception
    assert [w.focus for w in at.text_input] == [True, False, True]
    for kind in (
        "text_area",
        "number_input",
        "selectbox",
        "multiselect",
        "date_input",
        "time_input",
        "slider",
        "select_slider",
        "checkbox",
        "toggle",
        "radio",
        "color_picker",
        "button",
        "chat_input",
    ):
        assert all(w.focus for w in getattr(at, kind)), kind
    for kind in ("date_time_input", "file_uploader", "button_group", "download_button"):
        found = at.get(kind)
        assert found, kind
        assert all(w.focus for w in found), kind
    # AppTest wraps these as unknown elements, as Streamlit's does: the
    # field is read all the same.
    for kind in ("audio_input", "camera_input"):
        found = at.get(kind)
        assert found, kind
        assert all(w._focus for w in found), kind


def test_the_field_is_on_the_element_message():
    at = AppTest.from_string(
        "import blitnoi as bn\nbn.text_input('q', focus=True)\nbn.text_input('r')"
    ).run()
    focused, plain = at.text_input

    assert focused.focus is True
    assert plain.focus is False
    # The wrapper's proto is the widget's; the field is the element's.
    assert _blitnoi_fields.varint(focused.proto, 1010) is None


@pytest.mark.parametrize("name", _focus.COMMANDS)
def test_the_docstrings_document_focus(name):
    assert "focus : bool" in getattr(bn, name).__doc__
    assert "Blitnoï extension" in getattr(bn, name).__doc__
