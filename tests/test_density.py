# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The compact density, a Blitnoï extension (docs/specs/speci_issue_6867.md):
the option, its CSS, and the page Blitnoï serves with and without it."""

import re

import pytest
from test_margins_served import FRONTEND_INDEX, served_page

import blitnoi as bn
from blitnoi import _config, _density
from blitnoi.errors import StreamlitAPIException


@pytest.fixture(autouse=True)
def config():
    yield
    _config._reset()


def test_the_default_is_streamlit_s():
    assert _density.configured() == "comfortable"
    assert _density.css("comfortable") == ""
    assert _density.page_style() is None


def test_compact_gives_the_page_a_style():
    _config._update_config_with_toml('[blitnoi.layout]\ndensity = "compact"\n', "c")

    style = _density.page_style()

    assert style.startswith("<style data-blitnoi-density>@media screen{")
    assert ".stApp .stVerticalBlock,.stApp .stHorizontalBlock{gap:.5rem}" in style
    assert '.stApp [data-testid="stExpanderDetails"]{padding:.5rem}' in style
    assert "<script" not in style


def test_selectors_name_only_streamlit_classes_and_data_attributes():
    rules = _density.css("compact")
    selectors = re.findall(r"([^{}]+)\{", rules.removeprefix("@media screen{"))

    assert len(selectors) == len(_density._COMPACT) + 1
    for selector in selectors:
        assert "st-emotion-cache" not in selector
        for name in re.findall(r"\.([\w-]+)", selector):
            assert re.fullmatch(r"st[A-Z]\w*", name), name
        for attribute in re.findall(r"\[([\w-]+)", selector):
            assert attribute.startswith("data-"), attribute


def test_the_rules_apply_on_screen_only():
    assert _density.css("compact").startswith("@media screen{")
    assert _density.css("compact").endswith("}}")


def test_the_option_comes_from_flags():
    flags, _ = _config.options_from_command_line(["--blitnoi.layout.density=compact"])
    for key, value in flags.items():
        _config._set_option(key, value, "flag")

    assert bn.get_option("blitnoi.layout.density") == "compact"
    assert _density.configured() == "compact"


def test_another_value_stops_the_server():
    _config._update_config_with_toml('[blitnoi.layout]\ndensity = "cozy"\n', "c")

    with pytest.raises(ValueError, match=r"blitnoi\.layout\.density") as info:
        _density.page_style()

    assert str(info.value) == (
        "Config 'blitnoi.layout.density' expects 'comfortable' or 'compact'. "
        "Current value: cozy"
    )


def test_a_script_cannot_set_the_option():
    with pytest.raises(StreamlitAPIException) as info:
        bn.set_option("blitnoi.layout.density", "compact")

    assert info.value.error_id == "config-option-not-scriptable"


def test_the_served_page_is_streamlit_s_without_the_option(tmp_path):
    assert served_page(tmp_path) == FRONTEND_INDEX.read_bytes()


def test_the_served_page_gets_one_style_with_compact(tmp_path):
    page = served_page(tmp_path, {"STREAMLIT_BLITNOI_LAYOUT_DENSITY": "compact"})

    original = FRONTEND_INDEX.read_bytes()
    start = page.index(b"<style data-blitnoi-density>")
    end = page.index(b"</style>", start) + len(b"</style>")
    assert page[:start] + page[end:] == original
    assert page[end:].startswith(b"</head>")
    assert b"data-blitnoi-layout" not in page
    assert b"gap:.5rem" in page[start:end]


def test_the_density_s_style_comes_before_the_margins_(tmp_path):
    page = served_page(
        tmp_path,
        {
            "STREAMLIT_BLITNOI_LAYOUT_DENSITY": "compact",
            "STREAMLIT_BLITNOI_LAYOUT_MARGIN_LEFT": "20",
        },
    )

    density = page.index(b"<style data-blitnoi-density>")
    margins = page.index(b"<style data-blitnoi-layout>")
    assert density < margins
    assert page[margins:].startswith(b"<style data-blitnoi-layout>@media screen{")
    assert page.count(b"<style") == FRONTEND_INDEX.read_bytes().count(b"<style") + 2


SIDEBAR_HEADER = '.stApp [data-testid="stSidebarHeader"]{margin-bottom:.5rem}'


@pytest.mark.parametrize(
    ("toml", "kept"),
    [
        ("", True),
        ('[theme]\npaddingTop = "1rem"\n', False),
        ('[theme.sidebar]\npaddingTop = "0"\n', False),
        ('[theme.dark.sidebar]\npaddingTop = "16PX"\n', False),
        # Only the bottom, or a value Streamlit's frontend refuses and
        # replaces with its own spacing.
        ('[theme]\npaddingBottom = "1rem"\n', True),
        ('[theme]\npaddingTop = "5%"\n', True),
        ('[theme]\npaddingTop = "-1rem"\n', True),
        ("[theme]\npaddingTop = 0\n", True),
    ],
)
def test_a_theme_padding_top_wins_over_the_sidebar_rule(toml, kept):
    # 6867's G2: an explicit padding wins over the density (6336 §10).
    _config._update_config_with_toml(
        '[blitnoi.layout]\ndensity = "compact"\n' + toml, "config.toml"
    )

    style = _density.page_style()

    assert (SIDEBAR_HEADER in style) is kept
    assert '.stApp [data-testid="stExpanderDetails"]{padding:.5rem}' in style
