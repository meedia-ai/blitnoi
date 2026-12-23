# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""How the page shows a run under way, a Blitnoï extension
(docs/specs/speci_issue_10126.md): the `blitnoi.ui.*` options, their CSS, the
page Blitnoï serves with and without them, and the patch that lets the stale
style read them."""

import re

import pytest
from test_margins_served import FRONTEND_INDEX, served_page

import blitnoi as bn
from blitnoi import _config, _run_display
from blitnoi.errors import StreamlitAPIException


@pytest.fixture(autouse=True)
def config():
    yield
    _config._reset()


def set_options(**options):
    lines = "".join(f"{key} = {value!r}\n" for key, value in options.items())
    _config._update_config_with_toml(f"[blitnoi.ui]\n{lines}".replace("'", '"'), "c")


def test_the_defaults_are_streamlit_s():
    assert _run_display.configured() == (0.33, 0.5, "running-man")
    assert _run_display.page_style() is None


def test_the_opacity_and_the_delay_set_the_custom_properties():
    set_options(staleOpacity=1, staleDelay=0)

    assert _run_display.page_style() == (
        "<style data-blitnoi-ui>:root{--blitnoi-stale-opacity:1;"
        "--blitnoi-stale-transition:1s ease-in 0s}</style>"
    )


def test_one_option_sets_one_property():
    set_options(staleOpacity=0.6)

    assert _run_display.page_style() == (
        "<style data-blitnoi-ui>:root{--blitnoi-stale-opacity:0.6}</style>"
    )


def test_the_spinner_replaces_the_running_man():
    set_options(runningIndicator="spinner")

    style = _run_display.page_style()

    assert '[data-testid="stStatusWidgetRunningIcon"]>*{display:none}' in style
    assert "@keyframes blitnoi-running" in style
    assert "prefers-reduced-motion:reduce" in style
    assert "<script" not in style


def test_none_hides_the_indicator():
    set_options(runningIndicator="none")

    assert _run_display.page_style() == (
        '<style data-blitnoi-ui>[data-testid="stStatusWidget"] '
        '[data-testid="stStatusWidgetRunningIcon"]{display:none}</style>'
    )


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (
            {"staleOpacity": 1.5},
            (
                "Config 'blitnoi.ui.staleOpacity' expects between 0 and 1. "
                "Current value: 1.5"
            ),
        ),
        (
            {"staleDelay": -1},
            (
                "Config 'blitnoi.ui.staleDelay' expects a number of seconds, 0 or "
                "more. Current value: -1"
            ),
        ),
        (
            {"runningIndicator": "dots"},
            (
                "Config 'blitnoi.ui.runningIndicator' expects 'running-man', "
                "'spinner' or 'none'. Current value: dots"
            ),
        ),
    ],
)
def test_a_wrong_value_stops_the_server(options, message):
    set_options(**options)

    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        _run_display.page_style()


def test_selectors_name_only_data_attributes_and_the_root():
    for indicator in _run_display.INDICATORS:
        rules = _run_display.css(0.5, 0, indicator)
        for selector in re.findall(r"([^{}@]+)\{", rules):
            if selector.startswith(("keyframes", "media", "to")):
                continue
            assert "st-emotion-cache" not in selector
            assert re.fullmatch(
                r':root|\[data-testid="stStatusWidget"\] '
                r'\[data-testid="stStatusWidgetRunningIcon"\](>\*|::after)?',
                selector,
            ), selector


def test_a_script_cannot_set_the_options():
    for name in ("staleOpacity", "staleDelay", "runningIndicator"):
        with pytest.raises(StreamlitAPIException) as info:
            bn.set_option(f"blitnoi.ui.{name}", 1)
        assert info.value.error_id == "config-option-not-scriptable"


def test_the_frontend_s_stale_style_reads_the_custom_properties():
    """The stale style (10126): one object, with Streamlit's values for
    fallbacks (FR-5)."""
    (text,) = (
        text
        for chunk in (FRONTEND_INDEX.parent / "static" / "js").glob("*.js")
        if "`1s ease-in 0.5s`" in (text := chunk.read_text(encoding="utf-8"))
    )

    assert text.count("var(--blitnoi-stale-opacity,") == 1
    assert re.search(
        r"\w+=\{opacity:`var\(--blitnoi-stale-opacity, \$\{\w+\.stale\}\)`,"
        r"transition:`opacity var\(--blitnoi-stale-transition, \$\{\w+\}\)`\}",
        text,
    )


def test_the_served_page_gets_one_style(tmp_path):
    page = served_page(tmp_path, {"STREAMLIT_BLITNOI_UI_STALE_OPACITY": "1"})

    original = FRONTEND_INDEX.read_bytes()
    start = page.index(b"<style data-blitnoi-ui>")
    end = page.index(b"</style>", start) + len(b"</style>")
    assert page[:start] + page[end:] == original
    assert page[start:end] == (
        b"<style data-blitnoi-ui>:root{--blitnoi-stale-opacity:1}</style>"
    )
