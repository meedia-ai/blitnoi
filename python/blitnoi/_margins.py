# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Page margins, a Blitnoï extension (docs/specs/speci_issue_6336.md): the
space left and right of the main content area, from the
`blitnoi.layout.marginLeft` and `marginRight` options and the `margin_left`
and `margin_right` parameters of `st.set_page_config`. Top and bottom are
Streamlit's `theme.paddingTop` and `theme.paddingBottom` (§10).

Both become one CSS, which Streamlit's frontend applies as it is: the
options as a style of the page Blitnoï serves, from the first frame, and a
run's parameters as a style-only `st.html` of the event container, which
ends with the run. While a run's style is there, the page's gives way to
it. The selectors name only Streamlit's `stXxx` classes and `data-*`
attributes, which the browser tests check against the pinned bundle.
"""

from __future__ import annotations

import html
import math
import re
from typing import Any

from blitnoi import _blitnoi, _config, _json
from blitnoi._state import current
from blitnoi.errors import StreamlitValueError

SIDES = ("left", "right")
AUTO = "auto"
OPTIONS = {side: f"blitnoi.layout.margin{side.capitalize()}" for side in SIDES}
_LENGTH = re.compile(r"(\d+(?:\.\d*)?|\.\d+)(px|rem)")
_VALID = [
    "a non-negative number of pixels",
    "a length in px or rem such as '20px' or '1.5rem'",
    "'auto'",
]
# Streamlit's centered column, padding included, and its side padding.
_CONTENT_MAX_WIDTH = "736px"
_SIDE_PADDING = "1rem"
# The attribute of a run's style, which carries its margins for AppTest.
RUN_ATTRIBUTE = "data-blitnoi-margins"
_RUN_STYLE = re.compile(rf'<style {RUN_ATTRIBUTE}="([^"]*)">')
# Where the rules apply: a run's style, and the page's while no run's is.
RUN_SCOPE = ".stApp"
PAGE_SCOPE = f":root:not(:has(style[{RUN_ATTRIBUTE}])) .stApp"


def _number(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else repr(float(value))


def _length(value: Any) -> str | None:
    """A value as "auto" or a length such as "20px"; None when it is
    neither."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if not math.isfinite(value) or value < 0:
            return None
        return f"{_number(value)}px"
    if isinstance(value, str):
        text = value.strip()
        if text == AUTO:
            return AUTO
        match = _LENGTH.fullmatch(text)
        if match:
            return f"{_number(float(match[1]))}{match[2]}"
    return None


def normalize(parameter: str, value: Any) -> str | None:
    """A margin parameter as "auto" or a length such as "20px"; None leaves
    the side as it is."""
    if value is None:
        return None
    length = _length(value)
    if length is not None:
        return length
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        detail = f"Got {type(value).__name__}."
    else:
        detail = f"Got {value!r}."
    error = StreamlitValueError(parameter, _VALID, detail=detail)
    error.error_id = "page-margin-invalid"
    raise error


def configured() -> dict[str, str]:
    """The margins the options give every run; an invalid value stops the
    server, as an invalid `client.toolbarMode` does."""
    margins = {}
    for side, key in OPTIONS.items():
        value = _config.get_option(key)
        length = _length(value)
        if length is None and isinstance(value, str):
            # Environment variables and flags give numbers as text.
            try:
                length = _length(float(value))
            except ValueError:
                length = None
        if length is None:
            raise ValueError(
                f"Config {key!r} expects a non-negative number of pixels, a "
                f"length in px or rem, or 'auto'. Current value: {value}"
            )
        margins[side] = length
    return margins


def css(margins: dict[str, str], *, scope: str) -> str:
    """The rules that give the main content area these margins, on screen;
    a side that is "auto" keeps Streamlit's."""
    left, right = (margins.get(side, AUTO) for side in SIDES)
    main = f"{scope} .stMainBlockContainer"
    rules = []
    if left != AUTO:
        rules.append(f"{main}{{padding-left:{left}}}")
    if right != AUTO:
        rules.append(f"{main}{{padding-right:{right}}}")
    if left != AUTO or right != AUTO:
        # The centered column keeps Streamlit's width, the margins around it.
        sides = " + ".join(
            _SIDE_PADDING if side == AUTO else side for side in (left, right)
        )
        rules.append(
            f'{scope} .stAppViewContainer[data-layout="narrow"] '
            f".stMainBlockContainer{{max-width:calc({_CONTENT_MAX_WIDTH} - 2 * "
            f"{_SIDE_PADDING} + {sides})}}"
        )
    return "@media screen{" + "".join(rules) + "}" if rules else ""


def page_style() -> str | None:
    """The style Blitnoï adds to the page it serves; None when the options
    leave every side to Streamlit, and the page stays Streamlit's."""
    rules = css(configured(), scope=PAGE_SCOPE)
    return f"<style data-blitnoi-layout>{rules}</style>" if rules else None


def run_style(margins: dict[str, str]) -> str:
    """A run's style, which also carries its margins."""
    carried = html.escape(_json.dumps(margins), quote=True)
    return f'<style {RUN_ATTRIBUTE}="{carried}">{css(margins, scope=RUN_SCOPE)}</style>'


def of_run_style(body: str) -> dict[str, str] | None:
    """The margins a run's style carries; None for any other HTML."""
    match = _RUN_STYLE.match(body)
    return _json.loads(html.unescape(match[1])) if match else None


def set_for_run(margins: dict[str, str]) -> None:
    """Gives the run these sides, over the options and the run's earlier
    calls, in one style that each call replaces."""
    context = current()
    if context is None:
        return
    base = context.margins if context.margins is not None else configured()
    context.margins = {**base, **margins}
    delta = _blitnoi.html(
        run_style(context.margins), unsafe_allow_javascript=False, width=None
    )
    if context.margins_dg is None:
        from blitnoi._delta_generator import event_dg  # noqa: PLC0415 (import cycle)

        context.margins_dg = event_dg._enqueue(delta)
    else:
        context.margins_dg._enqueue(delta)
