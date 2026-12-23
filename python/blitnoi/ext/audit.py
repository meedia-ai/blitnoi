# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Blitnoï extension: the app's own events in the audit log
(docs/specs/gateway_contract.md, FR-20).

With `blitnoi.audit.enabled`, the runtime writes on the logger
`blitnoi.audit` who opened the app, the pages they went to and when they
left; an app adds what only it knows, such as an export or a change it
made:

    import blitnoi as bn

    if bn.button("Export the margins"):
        bn.ext.audit.record("margins-exported", rows=len(frame), region="north")

The record names the session's viewer, as `user` (`st.user.sub`) and
`username`, and its session. Without the option, the call checks its
arguments and writes nothing. On Streamlit, `st.ext` does not exist: a
script meant for both tests `hasattr(st, "ext")` first.
"""

from __future__ import annotations

from typing import Any

from blitnoi import _audit

__all__ = ["record"]


def record(event: str, **fields: Any) -> None:
    """Write an event of the app's in the audit log: a Blitnoï extension.

    Parameters
    ----------
    event : str
        The event's name: 1 to 64 characters among letters, digits, `-`,
        `_` and `.`, and none of the runtime's (`session-start`,
        `session-end`, `page`, `identity`, `control`).
    **fields : str, int, float, bool or None
        What the event says, under names of the app's choosing; `user`,
        `username`, `event` and `session_id` are the runtime's.
    """
    _audit.record(event, fields)
