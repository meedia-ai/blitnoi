# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Button groups, run in-process: how option labels become protobufs."""

from blitnoi._button_group import _as_text_format, _split_icon


def test_an_icon_followed_by_a_space_is_shown_apart():
    assert _split_icon("🔥 Hot") == ("Hot", "🔥")
    assert _split_icon(":material/star: Starred") == ("Starred", ":material/star:")
    assert _split_icon("🔥") == ("", "🔥")


def test_other_labels_stay_whole():
    assert _split_icon("🍎Apple") == ("🍎Apple", None)
    assert _split_icon("Plain text") == ("Plain text", None)
    assert _split_icon(":material/not_an_icon: x") == (":material/not_an_icon: x", None)


def test_options_hash_as_protobuf_shows_them():
    # As Python shows a list of ButtonGroup.Option protobufs.
    options = [("a", None), ("q\"u\\o'te\nnl\ttab", "🔥"), ("", ":material/home:")]
    assert _as_text_format(options) == (
        '[content: "a"\n, '
        'content: "q\\"u\\\\o\\\'te\\nnl\\ttab"\ncontent_icon: "🔥"\n, '
        'content_icon: ":material/home:"\n]'
    )
