# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A compact density, a Blitnoï extension (docs/specs/speci_issue_6867.md):
the spacing inside the page, from the `blitnoi.layout.density` option.

With `"compact"`, the page Blitnoï serves gets one style, beside the margins'
(`_margins`), which halves the gaps between elements and trims the paddings
of Streamlit's own containers. With `"comfortable"`, the default, the page
stays Streamlit's. The selectors name only Streamlit's `stXxx` classes and
`data-testid` attributes, which the browser tests check against the pinned
bundle (FR-5).
"""

from __future__ import annotations

import re
from typing import cast

from blitnoi import _config

OPTION = "blitnoi.layout.density"
COMFORTABLE = "comfortable"
COMPACT = "compact"
DENSITIES = (COMFORTABLE, COMPACT)
# Where the rules apply: the app, which outweighs the one class of
# Streamlit's own rules.
SCOPE = ".stApp"
# The attribute of the page's style, which tells it from the margins'.
ATTRIBUTE = "data-blitnoi-density"

# The rules of the compact density (FR-2), against Streamlit 1.66's values:
# blocks 1rem apart, labels 0.25rem above their control, the sidebar 1.25rem
# from its sides and 1rem below its header, expanders and tabs padded 1rem,
# forms 1rem less their border, chat messages padded 1rem with 0.5rem
# between the avatar and the text.
_COMPACT = (
    (".stVerticalBlock,{scope} .stHorizontalBlock", "gap:.5rem"),
    ('[data-testid="stWidgetLabel"]', "margin-bottom:.125rem"),
    ('[data-testid="stSidebarContent"]', "padding-left:.625rem;padding-right:.625rem"),
    ('[data-testid="stExpanderDetails"]', "padding:.5rem"),
    ('[data-testid="stTabPanel"]', "padding-top:.5rem"),
    (".stForm", "padding:calc(.5rem - 1px)"),
    (".stChatMessage", "padding:.5rem;gap:.25rem"),
)


# The sidebar's gap below its header, which `theme.paddingTop` sets when it
# reaches the sidebar (Streamlit 1.66, #17350): an explicit padding wins over
# the density (G2), so the rule goes then.
_SIDEBAR_HEADER = ('[data-testid="stSidebarHeader"]', "margin-bottom:.5rem")
# The sections whose paddingTop the sidebar takes: its own, or the theme's,
# which it inherits, in either mode.
_PADDING_TOP_OPTIONS = tuple(
    f"theme.{section}paddingTop"
    for section in (
        "",
        "sidebar.",
        "light.",
        "dark.",
        "light.sidebar.",
        "dark.sidebar.",
    )
)
# A length Streamlit's frontend takes for a padding: a non-negative number,
# in rem or px, or bare for pixels.
_PADDING = re.compile(r"\+?(\d+\.?\d*|\.\d+)(e[+-]?\d+)?(rem|px)?", re.IGNORECASE)


def sidebar_padding_top_set() -> bool:
    """Whether the theme gives the sidebar its top padding, as a value
    Streamlit's frontend takes."""
    for key in _PADDING_TOP_OPTIONS:
        value = _config.get_option(key)
        if isinstance(value, str) and _PADDING.fullmatch(value.strip()):
            return True
    return False


def configured() -> str:
    """The density the option gives the page; an invalid value stops the
    server, as an invalid `client.toolbarMode` does (FR-1)."""
    value = _config.get_option(OPTION)
    if value not in DENSITIES:
        raise ValueError(
            f"Config {OPTION!r} expects 'comfortable' or 'compact'. "
            f"Current value: {value}"
        )
    return cast("str", value)


def css(density: str, *, scope: str = SCOPE, sidebar_header: bool = True) -> str:
    """The rules of a density, on screen (FR-4); none for the comfortable
    one, which is Streamlit's. Without `sidebar_header`, the sidebar keeps
    the gap below its header that the theme gives it."""
    if density != COMPACT:
        return ""
    compact = (*_COMPACT, _SIDEBAR_HEADER) if sidebar_header else _COMPACT
    rules = "".join(
        f"{scope} {selector.format(scope=scope)}{{{declarations}}}"
        for selector, declarations in compact
    )
    return f"@media screen{{{rules}}}"


def page_style() -> str | None:
    """The style Blitnoï adds to the page it serves; None with the
    comfortable density, where the page stays Streamlit's."""
    rules = css(configured(), sidebar_header=not sidebar_padding_top_set())
    return f"<style {ATTRIBUTE}>{rules}</style>" if rules else None
