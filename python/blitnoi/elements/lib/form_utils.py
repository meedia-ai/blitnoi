# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`streamlit.elements.lib.form_utils`'s `is_in_form` and `current_form_id`,
which packages of components call (docs/specs/streamlit_imports.md)."""

from __future__ import annotations

from typing import Any, cast


def current_form_id(dg: Any) -> str:
    """The ID of the form `dg` writes into, or "" outside a form."""
    return cast("str", dg._current_form_id())


def is_in_form(dg: Any) -> bool:
    """Whether `dg` writes into an `st.form`."""
    return current_form_id(dg) != ""
