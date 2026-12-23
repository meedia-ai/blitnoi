# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Icons, validated as Streamlit validates them."""

import pytest

from blitnoi._commands import _icon
from blitnoi.errors import StreamlitAPIException


def test_emojis_material_icons_and_the_spinner_are_icons():
    assert _icon(None) == ""
    # As of Streamlit 1.64, a blank value means no icon.
    assert _icon("") == ""
    assert _icon("   ") == ""
    assert _icon("spinner") == "spinner"
    assert _icon("🔥") == "🔥"
    assert _icon("⚙️") == "⚙️"
    assert _icon(":material/thumb_up:  ") == ":material/thumb_up:"


@pytest.mark.parametrize(
    "icon",
    [
        "x",
        "🔥🔥",
        ":material/thumb_upp:",
        ":materials/home:",
        ":material/",
        ":rocket:",
        "https://example.com/icon.png",
        "data:image/png;base64,AAAA",
    ],
)
def test_anything_else_is_refused(icon):
    with pytest.raises(StreamlitAPIException):
        _icon(icon)
