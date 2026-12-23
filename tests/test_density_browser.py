# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The compact density measured in a browser, on the pinned bundle
(docs/specs/speci_issue_6867.md, section 8). Every selector of its CSS must
match Streamlit's frontend (FR-5)."""

import re

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from test_margins_browser import browser, open_app  # noqa: E402, F401

from blitnoi import _density  # noqa: E402

MINIMAL = ["--client.toolbarMode", "minimal"]
COMPACT = {"STREAMLIT_BLITNOI_LAYOUT_DENSITY": "compact"}
# A page with each container the style names.
SCRIPT = """\
import blitnoi as bn
bn.sidebar.text("side")
bn.text("first")
bn.text("second")
bn.text_input("A label")
with bn.container(gap="large"):
    bn.text("g1")
    bn.text("g2")
left, right = bn.columns(2)
left.text("col1")
right.text("col2")
with bn.expander("Exp", expanded=True):
    bn.text("in expander")
tab, _ = bn.tabs(["T1", "T2"])
tab.text("in tab")
with bn.form("f"):
    bn.text_input("form field")
    bn.form_submit_button("Go")
with bn.chat_message("user"):
    bn.text("hello chat")
"""


def measure(page):
    """Distances and paddings, in pixels, of the containers the style names."""
    return page.evaluate(
        """() => {
            const q = (s) => document.querySelector(s);
            const px = (v) => parseFloat(v);
            const rect = (el) => el.getBoundingClientRect();
            const texts = [...document.querySelectorAll('[data-testid="stText"]')];
            const byText = (t) => texts.find((el) => el.textContent === t)
                .closest('[data-testid="stElementContainer"]');
            const apart = (a, b) => rect(byText(b)).top - rect(byText(a)).bottom;
            const header = q('[data-testid="stSidebarHeader"]');
            const sidebarFirst = q('[data-testid="stSidebarUserContent"] [data-testid="stElementContainer"]');
            const label = q('[data-testid="stWidgetLabel"]');
            const columns = [...document.querySelectorAll('[data-testid="stColumn"]')];
            return {
                blocks: apart('first', 'second'),
                largeGap: apart('g1', 'g2'),
                columns: rect(columns[1]).left - rect(columns[0]).right,
                label: px(getComputedStyle(label).marginBottom),
                sidebarSides: px(getComputedStyle(q('[data-testid="stSidebarContent"]')).paddingLeft),
                sidebarTop: rect(sidebarFirst).top - rect(header).bottom,
                expander: px(getComputedStyle(q('[data-testid="stExpanderDetails"]')).padding),
                tab: px(getComputedStyle(q('[data-testid="stTabPanel"]')).paddingTop),
                form: px(getComputedStyle(q('[data-testid="stForm"]')).padding),
                chat: px(getComputedStyle(q('[data-testid="stChatMessage"]')).padding),
                chatGap: px(getComputedStyle(q('[data-testid="stChatMessage"]')).gap),
            };
        }"""
    )


def matches(page, selector):
    return page.evaluate("(s) => document.querySelectorAll(s).length", selector)


def test_defaults_are_streamlit_s(open_app):  # noqa: F811 (test_margins_browser.open_app)
    page = open_app(SCRIPT, flags=MINIMAL)

    measured = measure(page)
    assert measured["blocks"] == 16
    assert measured["largeGap"] == 64
    assert measured["columns"] == 16
    assert measured["label"] == 4
    assert measured["sidebarSides"] == 20
    assert measured["sidebarTop"] == 16
    assert measured["expander"] == 16
    assert measured["tab"] == 16
    assert measured["form"] == 15
    assert (measured["chat"], measured["chatGap"]) == (16, 8)
    assert matches(page, "style[data-blitnoi-density]") == 0


def test_compact_halves_the_gaps_and_trims_the_paddings(open_app):  # noqa: F811
    page = open_app(SCRIPT, flags=MINIMAL, env=COMPACT)

    measured = measure(page)
    assert matches(page, "style[data-blitnoi-density]") == 1
    # Acceptance criteria 1 to 3.
    assert measured["blocks"] == 8
    assert measured["columns"] == 8
    assert measured["label"] == 2
    assert measured["sidebarSides"] == 10
    assert measured["sidebarTop"] == 8
    assert measured["expander"] == 8
    assert measured["tab"] == 8
    assert measured["form"] == 7
    assert (measured["chat"], measured["chatGap"]) == (8, 4)


@pytest.mark.parametrize("option", ["--theme.paddingTop", "--theme.sidebar.paddingTop"])
def test_the_theme_s_sidebar_padding_wins_over_compact(open_app, option):  # noqa: F811
    """6867's G2: the gap below the sidebar's header is the theme's when it
    sets one (Streamlit 1.66, #17350; 6336 §10), compact or not."""
    page = open_app(SCRIPT, flags=[*MINIMAL, option, "1.5rem"], env=COMPACT)

    measured = measure(page)
    assert measured["sidebarTop"] == 24
    assert measured["blocks"] == 8


def test_the_bundle_marks_no_explicit_gap_so_compact_applies_to_all(open_app):  # noqa: F811
    """FR-3: Streamlit 1.64 tells a block with `gap="large"` from the others
    by a generated class only, so the compact gap applies to it too, as the
    documentation says."""
    page = open_app(SCRIPT, flags=MINIMAL, env=COMPACT)

    assert measure(page)["largeGap"] == 8


def test_rem_scales_with_the_font_size(open_app):  # noqa: F811
    page = open_app(SCRIPT, flags=[*MINIMAL, "--theme.baseFontSize", "12"], env=COMPACT)

    assert measure(page)["blocks"] == 6


def test_printing_keeps_streamlit_s_spacing(open_app):  # noqa: F811
    page = open_app(SCRIPT, flags=MINIMAL, env=COMPACT)

    page.emulate_media(media="print")
    assert measure(page)["blocks"] == 16


def test_every_selector_matches_the_pinned_bundle(open_app):  # noqa: F811
    page = open_app(SCRIPT, flags=MINIMAL, env=COMPACT)

    rules = _density.css("compact").removeprefix("@media screen{")
    selectors = [
        part.strip()
        for group in re.findall(r"([^{}]+)\{", rules)
        for part in group.split(",")
    ]
    # The two selectors of the blocks' rule, and the sidebar header's.
    assert len(selectors) == len(_density._COMPACT) + 2
    for selector in selectors:
        assert matches(page, selector) >= 1, selector
