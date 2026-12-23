# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`streamlit.runtime.metrics_util`'s `gather_metrics`, which packages of
components decorate their functions with (docs/specs/streamlit_imports.md).

Streamlit counts the commands a session calls; Blitnoï gathers no such
metrics, and the decorator gives the function back as it is.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

F = TypeVar("F", bound=Callable[..., Any])


def gather_metrics(
    name: str, func: F | None = None, *, _positional_arg_offset: int = 0
) -> Callable[[F], F] | F:
    """Gives `func` back: Blitnoï counts no command."""
    if func is None:
        return lambda function: function
    return func
