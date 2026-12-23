# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Typing utilities for the `st.components.v2` API."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from blitnoi.components.v2.bidi_component.state import ComponentResult

BidiComponentKey = str | None
BidiComponentData = Any | None
BidiComponentDefaults = dict[str, Any] | None
ComponentIsolateStyles = bool


class ComponentRenderer(Protocol):
    """Signature of the mounting command `st.components.v2.component` returns."""

    def __call__(
        self,
        *,
        key: BidiComponentKey = None,
        data: BidiComponentData = None,
        default: BidiComponentDefaults = None,
        width: Any = "stretch",
        height: Any = "content",
        **callbacks: Any,
    ) -> ComponentResult: ...
