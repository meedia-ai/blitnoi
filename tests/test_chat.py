# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Chat elements, run in-process."""

import pytest

import blitnoi as bn
from blitnoi import _blitnoi
from blitnoi._chat import ChatInputValue, _ChatInputSerde
from blitnoi.errors import StreamlitAPIException
from blitnoi.testing.v1 import AppTest


@pytest.fixture
def messages(monkeypatch):
    """The fields of each chat message block built."""
    built = []
    build = _blitnoi.chat_message
    monkeypatch.setattr(
        _blitnoi,
        "chat_message",
        lambda **fields: (built.append(fields), build(**fields))[1],
    )
    return built


def test_names_and_avatars(messages):
    bn.chat_message("user")
    bn.chat_message("AI")
    bn.chat_message("🦜")
    bn.chat_message("bot", avatar=":material/smart_toy:")

    assert [(m["avatar_type"], m["avatar"]) for m in messages] == [
        (2, "user"),
        (2, "assistant"),
        (1, "🦜"),
        (2, ":material/smart_toy:"),
    ]
    with pytest.raises(StreamlitAPIException, match="as an image"):
        bn.chat_message("x", avatar="not an image")


def test_chat_input_values_hold_what_was_accepted():
    value = ChatInputValue(text="hi", files=[], _include_files=True)

    assert dict(value) == {"text": "hi", "files": []}
    assert value["text"] == "hi"
    with pytest.raises(AttributeError, match="accept_audio=False"):
        _ = value.audio
    with pytest.raises(KeyError):
        value["audio"]


def test_messages_without_text_are_no_messages():
    serde = _ChatInputSerde(accept_files=False, accept_audio=False, allowed_types=None)

    assert serde.deserialize(None) is None
    assert serde.deserialize((None, None, None)) is None
    assert serde.deserialize(("hello", None, None)) == "hello"
    assert serde.serialize("hello") == ("hello", None, None)


def test_only_the_chat_input_moved_to_the_bottom_says_so():
    at = AppTest.from_string(
        "import blitnoi as st\n"
        "st.chat_input('Main')\n"
        "with st.container():\n"
        "    st.chat_input('Inline', key='inline')\n"
    ).run()

    flags = {
        chat.proto.placeholder: chat.proto.is_auto_positioned_at_bottom
        for chat in at.chat_input
    }
    assert flags == {"Main": True, "Inline": False}
