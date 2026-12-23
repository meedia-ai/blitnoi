# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`get_script_run_ctx` and `add_script_run_ctx`, as packages of components
use them (docs/specs/streamlit_imports.md)."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ScriptRunContext:
    """What a package reads of the run: its session, its page and its
    viewer. Not Streamlit's object: its other attributes are Streamlit's
    runtime, which Blitnoï does not have."""

    session_id: str
    page_script_hash: str
    main_script_path: str
    user_info: dict[str, Any]


def get_script_run_ctx(suppress_warning: bool = False) -> ScriptRunContext | None:
    """The context of the run this thread runs, or None outside one."""
    from blitnoi import _state  # noqa: PLC0415 (import cycle)

    context = _state.current()
    if context is None or context.session_id is None:
        return None
    return ScriptRunContext(
        session_id=context.session_id,
        page_script_hash=context.script_hash or "",
        main_script_path=context.main_script_path or "",
        user_info=dict(context.user_info or {}),
    )


def add_script_run_ctx(
    thread: threading.Thread | None = None, ctx: Any = None
) -> threading.Thread | None:
    """Gives the thread back. A thread of the script's own runs no command in
    Blitnoï: `bn.ext.background_task` is the way to work beside a run."""
    return thread if thread is not None else threading.current_thread()
