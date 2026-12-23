# Copyright (c) Streamlit Inc. (2018-2022) Snowflake Inc. (2022-2026)
# Copyright (c) 2026 meeDIA
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Parts adapted from Streamlit's
# `streamlit.elements.iframe` for Blitnoï.
"""`st.components.v1`, as in Streamlit 1.66: custom components, and the
deprecated `html` and `iframe`, which show an iframe."""

from __future__ import annotations

import functools
import logging
from typing import Any

from blitnoi.components.v1.component_registry import declare_component

_LOGGER = logging.getLogger("blitnoi.deprecation_util")

__all__ = [
    "declare_component",
    "html",
    "iframe",
]


def _check_tab_index(tab_index: Any) -> None:
    from blitnoi.errors import (  # noqa: PLC0415
        StreamlitInvalidParameterTypeError,
        StreamlitValueError,
    )

    if tab_index is None:
        return
    if isinstance(tab_index, bool) or not isinstance(tab_index, int):
        raise StreamlitInvalidParameterTypeError(
            "tab_index", type(tab_index).__name__, ["int"]
        )
    if tab_index < -1:
        raise StreamlitValueError("tab_index", ["None", "-1", "a non-negative integer"])


def _iframe_element(
    dg: Any,
    *,
    src: str | None,
    srcdoc: str | None,
    width: int | None,
    height: int | None,
    scrolling: bool,
    tab_index: int | None,
    agent_props: str | None,
) -> Any:
    from blitnoi import _blitnoi  # noqa: PLC0415

    _check_tab_index(tab_index)
    return dg._enqueue(
        _blitnoi.iframe(
            src=src,
            srcdoc=srcdoc,
            tab_index=tab_index,
            width=width if width is not None else "stretch",
            height=height if height is not None else 150,
            scrolling=bool(scrolling),
        ),
        agent_props=agent_props,
    )


def _html(
    self: Any,
    html: str,
    width: int | None = None,
    height: int | None = None,
    scrolling: bool = False,
    *,
    tab_index: int | None = None,
) -> Any:
    """Display an HTML string in an iframe."""
    from blitnoi import _agent_spec  # noqa: PLC0415

    return _iframe_element(
        self,
        src=None,
        srcdoc=html,
        width=width,
        height=height,
        scrolling=scrolling,
        tab_index=tab_index,
        # It exists to run scripts, which the agent API does not: the source
        # is reported, not what renders (Streamlit 1.67).
        agent_props=(
            _agent_spec.element(
                "components.v1.html", support="browser_required", html=html
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )


def _iframe(
    self: Any,
    src: str,
    width: int | None = None,
    height: int | None = None,
    scrolling: bool = False,
    *,
    tab_index: int | None = None,
) -> Any:
    """Load a remote URL in an iframe."""
    from blitnoi import _agent_spec  # noqa: PLC0415

    return _iframe_element(
        self,
        src=src,
        srcdoc=None,
        width=width,
        height=height,
        scrolling=scrolling,
        tab_index=tab_index,
        agent_props=(
            _agent_spec.element("components.v1.iframe", src=src or None)
            if _agent_spec.ACTIVE
            else None
        ),
    )


_IFRAME_SCROLLING_NOTE = (
    "`st.iframe` always allows scrolling, so drop the `scrolling` argument."
)


def _deprecated(
    method: Any, old_name: str, removal_date: str, extra_message: str
) -> Any:
    """As Streamlit's `deprecate_func_name` wraps a method of its main
    container: the method runs there, and a warning is logged. Its
    signature, as in Streamlit, is the method's, `self` included."""

    @functools.wraps(method)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        from blitnoi._delta_generator import main_dg  # noqa: PLC0415 (import cycle)

        result = method(main_dg, *args, **kwargs)
        _LOGGER.warning(
            "Please replace `st.%s` with `st.iframe`.\n\n"
            "`st.%s` will be removed after %s.\n\n%s",
            old_name,
            old_name,
            removal_date,
            extra_message,
        )
        return result

    wrapped.__name__ = old_name
    return wrapped


html = _deprecated(
    _html,
    "components.v1.html",
    "2026-06-01",
    f"{_IFRAME_SCROLLING_NOTE} To render static HTML directly in the app "
    "instead, use `st.html`, which sizes to its content and has no `height`.",
)
iframe = _deprecated(
    _iframe, "components.v1.iframe", "2026-06-01", _IFRAME_SCROLLING_NOTE
)

# Streamlit's docstrings, for what Streamlit documents (blitnoi/_docs.py).
from blitnoi import _docs  # noqa: E402

_docs.document(__name__)
