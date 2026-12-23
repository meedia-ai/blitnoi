# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Page margins, a Blitnoï extension (docs/specs/speci_issue_6336.md): the
values, the CSS, the options, and what AppTest shows. Left and right only:
top and bottom are Streamlit's theme.paddingTop and paddingBottom (§10)."""

import math
import re

import pytest

import blitnoi as bn
from blitnoi import _config, _margins
from blitnoi.errors import StreamlitAPIException
from blitnoi.testing.v1 import AppTest

MESSAGE = (
    "Invalid `{name}` value. Supported values: a non-negative number of pixels, "
    "a length in px or rem such as '20px' or '1.5rem', 'auto'. {got}"
)


@pytest.fixture(autouse=True)
def config():
    yield
    _config._reset()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (20, "20px"),
        (0, "0px"),
        (20.0, "20px"),
        (1.5, "1.5px"),
        ("20px", "20px"),
        (" 1.5rem ", "1.5rem"),
        (".5rem", "0.5rem"),
        ("0px", "0px"),
        ("auto", "auto"),
    ],
)
def test_values_are_lengths_or_auto(value, expected):
    assert _margins.normalize("margin_left", value) == expected


def test_none_leaves_the_side_as_it_is():
    assert _margins.normalize("margin_left", None) is None


@pytest.mark.parametrize(
    ("value", "got"),
    [
        (-1, "Got -1."),
        ("-4px", "Got '-4px'."),
        ("5%", "Got '5%'."),
        ("0", "Got '0'."),
        (True, "Got bool."),
        (math.nan, "Got nan."),
        (math.inf, "Got inf."),
        ([20], "Got list."),
    ],
)
def test_other_values_are_refused(value, got):
    with pytest.raises(StreamlitAPIException) as info:
        _margins.normalize("margin_right", value)

    assert str(info.value) == MESSAGE.format(name="margin_right", got=got)
    assert info.value.error_id == "page-margin-invalid"
    assert type(info.value).__name__ == "StreamlitValueError"


def test_set_page_config_checks_its_margins():
    with pytest.raises(StreamlitAPIException, match="Invalid `margin_left` value"):
        bn.set_page_config(margin_left="5%")


@pytest.mark.parametrize("side", ["top", "bottom"])
def test_top_and_bottom_are_the_theme_s(side):
    # Streamlit 1.66's theme.paddingTop and theme.paddingBottom replace them,
    # with no alias (§10).
    assert _margins.SIDES == ("left", "right")
    with pytest.raises(TypeError, match=f"margin_{side}"):
        bn.set_page_config(**{f"margin_{side}": 0})
    with pytest.raises(RuntimeError, match="not defined"):
        bn.get_option(f"blitnoi.layout.margin{side.capitalize()}")


def test_auto_sides_get_no_rule():
    assert _margins.css(dict.fromkeys(_margins.SIDES, "auto"), scope=".stApp") == ""


def test_the_rules_of_each_side():
    rules = _margins.css(
        {"left": "16px", "right": "auto"},
        scope=".stApp",
    )

    assert rules == (
        "@media screen{"
        ".stApp .stMainBlockContainer{padding-left:16px}"
        '.stApp .stAppViewContainer[data-layout="narrow"] .stMainBlockContainer'
        "{max-width:calc(736px - 2 * 1rem + 16px + 1rem)}"
        "}"
    )


def test_selectors_name_only_streamlit_classes_and_data_attributes():
    rules = _margins.css(
        dict.fromkeys(_margins.SIDES, "1rem"), scope=_margins.PAGE_SCOPE
    )
    selectors = re.findall(r"([^{}]+)\{", rules.removeprefix("@media screen{"))

    assert selectors
    for selector in selectors:
        assert "st-emotion-cache" not in selector
        for name in re.findall(r"\.([\w-]+)", selector):
            assert re.fullmatch(r"st[A-Z]\w*", name), name
        for attribute in re.findall(r"\[([\w-]+)", selector):
            assert attribute.startswith("data-"), attribute


def test_no_option_leaves_the_page_as_it_is():
    assert _margins.page_style() is None


def test_options_give_the_page_a_style():
    # page_style gives a string once an option is set.
    # pylint: disable=unsupported-membership-test
    _config._update_config_with_toml(
        '[blitnoi.layout]\nmarginLeft = 20\nmarginRight = "1rem"\n', "config.toml"
    )

    style = _margins.page_style()

    assert style.startswith("<style data-blitnoi-layout>@media screen{")
    assert (
        ":root:not(:has(style[data-blitnoi-margins])) .stApp .stMainBlockContainer{padding-left:20px}"
        in style
    )
    assert "padding-right:1rem" in style
    assert "<script" not in style


def test_options_from_the_environment_and_flags_are_numbers_as_text(monkeypatch):
    monkeypatch.setenv("STREAMLIT_BLITNOI_LAYOUT_MARGIN_RIGHT", "20")
    flags, _ = _config.options_from_command_line(["--blitnoi.layout.marginLeft=8"])
    for key, value in flags.items():
        _config._set_option(key, value, "flag")

    assert bn.get_option("blitnoi.layout.marginRight") == "20"
    assert _margins.configured() == {"left": "8px", "right": "20px"}


def test_an_invalid_option_stops_the_server():
    _config._update_config_with_toml('[blitnoi.layout]\nmarginLeft = "big"\n', "c")

    with pytest.raises(ValueError, match=r"blitnoi\.layout\.marginLeft") as info:
        _margins.page_style()

    assert str(info.value) == (
        "Config 'blitnoi.layout.marginLeft' expects a non-negative number of "
        "pixels, a length in px or rem, or 'auto'. Current value: big"
    )


def test_a_script_cannot_set_the_options():
    with pytest.raises(StreamlitAPIException) as info:
        bn.set_option("blitnoi.layout.marginLeft", 0)

    assert info.value.error_id == "config-option-not-scriptable"


SCRIPT = """\
import blitnoi as bn

{calls}
bn.text("first")
bn.toast("done")
"""


def test_apptest_shows_the_margins_of_the_last_run():
    _config._update_config_with_toml("[blitnoi.layout]\nmarginRight = 10\n", "c")
    calls = 'bn.set_page_config(margin_left=30)\nbn.set_page_config(page_title="x")'

    at = AppTest.from_string(SCRIPT.format(calls=calls)).run()

    assert at.page_config.margins == {"left": "30px", "right": "10px"}


def test_a_run_without_calls_gets_the_options():
    _config._update_config_with_toml('[blitnoi.layout]\nmarginLeft = "2rem"\n', "c")

    at = AppTest.from_string(SCRIPT.format(calls="")).run()

    assert at.page_config.margins["left"] == "2rem"
    assert at.page_config.margins["right"] == "auto"


def test_calls_add_up_and_the_last_wins():
    calls = "bn.set_page_config(margin_right=0, margin_left=4)\nbn.set_page_config(margin_right='auto')"

    at = AppTest.from_string(SCRIPT.format(calls=calls)).run()

    assert at.page_config.margins == {"left": "4px", "right": "auto"}


def test_margins_are_no_element_of_the_app():
    without = AppTest.from_string(SCRIPT.format(calls="")).run()
    with_margins = AppTest.from_string(
        SCRIPT.format(calls="bn.set_page_config(margin_left=0)")
    ).run()

    assert [text.value for text in with_margins.text] == ["first"]
    assert [toast.value for toast in with_margins.toast] == ["done"]
    assert len(with_margins.get("html")) == len(without.get("html")) == 0
