# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A run under way, in a browser, on the pinned bundle
(docs/specs/speci_issue_10126.md, section 8): the opacity of what the run
has not sent again, the indicator of the toolbar, and `bn.ext.end()`, which
takes the extra elements of a shorter run off the page at once."""

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from test_margins_browser import browser, open_app  # noqa: E402, F401

# A click reruns the script, which shows fewer lines, then waits: the lines
# it has not sent again, and "last", stay stale meanwhile.
SCRIPT = """\
import time

import blitnoi as bn

bn.text("first")
clicked = bn.button("Shorter")
for i in range(1 if clicked else 4):
    bn.text(f"line {i}")
if END:
    bn.ext.end()
if clicked:
    time.sleep(4)
bn.text("last")
"""


def start(open_app, *, end=False, env=None):  # noqa: F811 (test_margins_browser.open_app)
    page = open_app(SCRIPT.replace("END", str(end)), env=env)
    page.get_by_text("line 3").wait_for()
    page.get_by_role("button", name="Shorter").click()
    return page


def opacity_of(page, text):
    return page.evaluate(
        """(t) => {
            const el = [...document.querySelectorAll('[data-testid="stText"]')]
                .find((e) => e.textContent === t)
                .closest('[data-testid="stElementContainer"]');
            return [el.dataset.stale, parseFloat(getComputedStyle(el).opacity)];
        }""",
        text,
    )


def visible_lines(page):
    return page.evaluate(
        """() => [...document.querySelectorAll('[data-testid="stText"]')]
            .filter((e) => e.textContent.startsWith('line') && e.offsetParent)
            .map((e) => e.textContent)"""
    )


def test_stale_elements_fade_as_in_streamlit(open_app):  # noqa: F811
    page = start(open_app)
    page.wait_for_timeout(2000)

    stale, opacity = opacity_of(page, "last")
    assert stale == "true"
    assert opacity == pytest.approx(0.33, abs=0.01)


def test_the_opacity_and_the_delay_come_from_the_options(open_app):  # noqa: F811
    page = start(
        open_app,
        env={
            "STREAMLIT_BLITNOI_UI_STALE_OPACITY": "0.6",
            "STREAMLIT_BLITNOI_UI_STALE_DELAY": "0",
        },
    )
    # The fade starts at once, and lasts a second.
    page.wait_for_timeout(1400)

    assert opacity_of(page, "last") == ["true", pytest.approx(0.6, abs=0.01)]


def test_an_opacity_of_one_keeps_stale_elements_as_they_are(open_app):  # noqa: F811
    page = start(open_app, env={"STREAMLIT_BLITNOI_UI_STALE_OPACITY": "1"})
    page.wait_for_timeout(2000)

    assert opacity_of(page, "last") == ["true", 1]


def test_end_takes_the_extra_lines_off_at_once(open_app):  # noqa: F811
    page = start(open_app, end=True)
    page.wait_for_timeout(800)

    # The run still waits: the extra lines went, and so did "last", which
    # came after them; the run sends it again once it has waited.
    assert visible_lines(page) == ["line 0"]
    assert page.get_by_text("last").count() == 0
    page.get_by_text("last").wait_for(timeout=10000)
    assert visible_lines(page) == ["line 0"]


def test_without_end_the_extra_lines_stay_until_the_run_ends(open_app):  # noqa: F811
    page = start(open_app)
    page.wait_for_timeout(800)

    assert visible_lines(page) == ["line 0", "line 1", "line 2", "line 3"]


def indicator(page):
    return page.evaluate(
        """() => {
            const icon = document.querySelector(
                '[data-testid="stStatusWidgetRunningIcon"]');
            if (!icon) return null;
            const man = icon.querySelector(
                '[data-testid="stStatusWidgetRunningManIcon"]');
            return {
                shown: icon.checkVisibility(),
                man: !!man && man.checkVisibility(),
                spinner: getComputedStyle(icon, '::after').animationName,
            };
        }"""
    )


def test_the_running_man_runs_by_default(open_app):  # noqa: F811
    page = start(open_app)
    page.wait_for_timeout(600)

    assert indicator(page) == {"shown": True, "man": True, "spinner": "none"}


def test_a_spinner_replaces_the_running_man(open_app):  # noqa: F811
    page = start(open_app, env={"STREAMLIT_BLITNOI_UI_RUNNING_INDICATOR": "spinner"})
    page.wait_for_timeout(600)

    assert indicator(page) == {
        "shown": True,
        "man": False,
        "spinner": "blitnoi-running",
    }


def test_the_indicator_can_be_hidden(open_app):  # noqa: F811
    page = start(open_app, env={"STREAMLIT_BLITNOI_UI_RUNNING_INDICATOR": "none"})
    page.wait_for_timeout(600)

    assert indicator(page)["shown"] is False
