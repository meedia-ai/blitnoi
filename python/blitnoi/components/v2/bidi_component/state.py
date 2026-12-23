# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The state of components v2, and what mounting one returns."""

from __future__ import annotations

from typing import Any, TypedDict

from blitnoi._context import AttributeDictionary


class BidiComponentState(TypedDict, total=False):
    """The schema for the state of a bidirectional component: a flat mapping
    of state keys to values."""


class ComponentResult(AttributeDictionary):
    """The schema for the custom component result object: the component's
    trigger and state values, by key and by attribute."""

    def __init__(
        self,
        state_vals: dict[str, Any] | None = None,
        trigger_vals: dict[str, Any] | None = None,
    ) -> None:
        if state_vals is None:
            state_vals = {}
        if trigger_vals is None:
            trigger_vals = {}
        # Trigger values first: state values always win, as in Streamlit.
        super().__init__({**trigger_vals, **state_vals})


# Deprecated alias kept for backwards compatibility.
BidiComponentResult = ComponentResult


def unwrap_component_state(raw_state: Any) -> dict[str, Any]:
    """The state as a flat mapping; empty for anything else."""
    return dict(raw_state) if isinstance(raw_state, dict) else {}
