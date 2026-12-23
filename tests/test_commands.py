# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Commands outside a script run: argument checks, and no output."""

import collections

import pytest

import blitnoi as bn
from blitnoi import _blitnoi
from blitnoi.errors import StreamlitAPIException


def test_commands_do_nothing_outside_a_script_run():
    # As in Streamlit under plain `python app.py`.
    bn.title("Title")
    bn.markdown("**bold**")
    bn.write("a", 1)
    bn.code("x = 1")
    bn.exception(ValueError("oops"))


@pytest.mark.parametrize(
    "call",
    [
        lambda: bn.title("x", anchor=True),
        lambda: bn.header("x", divider="pink"),
        lambda: bn.subheader("x", width=0),
        lambda: bn.markdown("x", text_alignment="middle"),
        lambda: bn.markdown("<b>x</b>", unsafe_allow_html=True, wrap=False),
        lambda: bn.caption("x", width="auto"),
        lambda: bn.text("x", wrap="yes"),
        lambda: bn.code("x", height=-1),
        lambda: bn.exception(ValueError(), width="content"),
    ],
)
def test_invalid_arguments_are_rejected(call):
    with pytest.raises(StreamlitAPIException):
        call()


def test_write_shows_functions_and_classes_with_help(monkeypatch):
    types = []
    build = _blitnoi.help_info

    def record(**fields):
        types.append(fields["type"])
        return build(**fields)

    monkeypatch.setattr(_blitnoi, "help_info", record)

    bn.write(print, int)

    assert types == ["builtin_function_or_method", "class"]


def test_write_shows_json_like_values_with_json(monkeypatch):
    bodies = []
    build = _blitnoi.json

    def record(body, **fields):
        bodies.append(body)
        return build(body, **fields)

    monkeypatch.setattr(_blitnoi, "json", record)
    # What Streamlit writes as a tuple is a collections.namedtuple.
    point = collections.namedtuple("Point", "x y")  # noqa: PYI024

    bn.write({"a": 1}, [1, 2], point(3, 4))

    assert bodies == ['{"a": 1}', "[1, 2]", '{"x": 3, "y": 4}']
