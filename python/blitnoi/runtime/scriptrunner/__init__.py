# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`streamlit.runtime.scriptrunner`'s `get_script_run_ctx` and
`add_script_run_ctx`, which packages of components call
(docs/specs/streamlit_imports.md).

Blitnoï's runs have a context of their own; `get_script_run_ctx` gives a view
of it with the attributes those packages read, and None outside a run.
"""

from blitnoi.runtime.scriptrunner_utils.script_run_context import (
    ScriptRunContext,
    add_script_run_ctx,
    get_script_run_ctx,
)

__all__ = ["ScriptRunContext", "add_script_run_ctx", "get_script_run_ctx"]
