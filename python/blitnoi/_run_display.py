# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""How the page shows a run under way, a Blitnoï extension
(docs/specs/speci_issue_10126.md): the fading of what the run has not sent
again yet, and the indicator of the toolbar, from the `blitnoi.ui.*` options.

The stale style of the bundle takes its opacity and its transition from two
custom properties, which the patch `10126-stale-style` reads (Tier 3); the
page Blitnoï serves sets them, and replaces the running man, with a style
beside the margins' and the density's (Tier 1). With the defaults, which are
Streamlit's, the page gets no style at all. The selectors name only
Streamlit's `data-testid` attributes, and `:root` for the custom properties,
which are Blitnoï's own.
"""

from __future__ import annotations

import math

from blitnoi import _config

OPACITY = "blitnoi.ui.staleOpacity"
DELAY = "blitnoi.ui.staleDelay"
INDICATOR = "blitnoi.ui.runningIndicator"
# Streamlit 1.66's values: the opacity of `theme.opacities.stale`, and the
# transition of the stale style, `1s ease-in 0.5s`.
STREAMLIT_OPACITY = 0.33
STREAMLIT_DELAY = 0.5
RUNNING_MAN = "running-man"
SPINNER = "spinner"
NONE = "none"
INDICATORS = (RUNNING_MAN, SPINNER, NONE)
# The attribute of the page's style, which tells it from the others.
ATTRIBUTE = "data-blitnoi-ui"

# Inside the status widget: two attributes, which outweigh the one class of
# the bundle's own rule, inserted after this style.
_ICON = '[data-testid="stStatusWidget"] [data-testid="stStatusWidgetRunningIcon"]'
# A ring, in the color the icon's container gives its text, turning; slower
# for a viewer who asks for less motion.
_SPINNER = (
    f"{_ICON}{{display:flex;align-items:center;justify-content:center}}"
    f"{_ICON}>*{{display:none}}"
    f'{_ICON}::after{{content:"";box-sizing:border-box;width:1rem;height:1rem;'
    "border:2px solid currentColor;border-right-color:transparent;"
    "border-radius:50%;opacity:.6;animation:blitnoi-running 0.8s linear infinite}"
    "@keyframes blitnoi-running{to{transform:rotate(360deg)}}"
    "@media (prefers-reduced-motion:reduce)"
    f"{{{_ICON}::after{{animation-duration:2.4s}}}}"
)
_HIDDEN = f"{_ICON}{{display:none}}"


def _number(key: str, low: float, high: float) -> float:
    value = _config.get_option(key)
    if (
        isinstance(value, bool)
        or not isinstance(value, int | float)
        or not math.isfinite(value)
        or not low <= value <= high
    ):
        bound = "between 0 and 1" if high == 1 else "a number of seconds, 0 or more"
        raise ValueError(f"Config {key!r} expects {bound}. Current value: {value}")
    return float(value)


def configured() -> tuple[float, float, str]:
    """The opacity, the delay and the indicator the options give the page;
    an invalid value stops the server, as an invalid `client.toolbarMode`
    does (FR-4)."""
    opacity = _number(OPACITY, 0, 1)
    delay = _number(DELAY, 0, math.inf)
    indicator = _config.get_option(INDICATOR)
    if indicator not in INDICATORS:
        raise ValueError(
            f"Config {INDICATOR!r} expects 'running-man', 'spinner' or 'none'. "
            f"Current value: {indicator}"
        )
    return opacity, delay, indicator


def _seconds(value: float) -> str:
    return f"{value:g}s"


def css(opacity: float, delay: float, indicator: str) -> str:
    """The rules for these settings; none for Streamlit's."""
    properties = []
    if opacity != STREAMLIT_OPACITY:
        properties.append(f"--blitnoi-stale-opacity:{opacity:g}")
    if delay != STREAMLIT_DELAY:
        properties.append(f"--blitnoi-stale-transition:1s ease-in {_seconds(delay)}")
    rules = f":root{{{';'.join(properties)}}}" if properties else ""
    if indicator == SPINNER:
        rules += _SPINNER
    elif indicator == NONE:
        rules += _HIDDEN
    return rules


def page_style() -> str | None:
    """The style Blitnoï adds to the page it serves; None with Streamlit's
    settings, where the page stays Streamlit's."""
    rules = css(*configured())
    return f"<style {ATTRIBUTE}>{rules}</style>" if rules else None
