# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`streamlit.deprecation_util`'s `show_deprecation_warning`, which packages
of components call (docs/specs/streamlit_imports.md)."""

from __future__ import annotations

import logging

_LOGGER = logging.getLogger("streamlit")
_shown: set[str] = set()


def show_deprecation_warning(
    message: str, show_in_browser: bool = True, show_once: bool = False
) -> None:
    """Logs the warning, and shows it in the page when
    `client.showErrorDetails` is "full", as Streamlit does."""
    if show_once:
        if message in _shown:
            return
        _shown.add(message)
    _LOGGER.warning(message)
    if not show_in_browser:
        return
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    if _config.get_option("client.showErrorDetails") in {"full", True}:
        import blitnoi  # noqa: PLC0415

        blitnoi.warning(message)
