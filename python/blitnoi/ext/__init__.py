# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Blitnoï's extensions: the commands, widgets and modules Blitnoï adds to
Streamlit's, as `bn.ext.*` with `import blitnoi as bn`.

Streamlit has no `ext`, so a name here never collides with one Streamlit
adds later, and a script that uses an extension fails on Streamlit with an
`AttributeError`. A script meant for both tests `hasattr(st, "ext")` first.
Each extension is marked "Blitnoï extension" in its docstring. See
docs/specs/extensions_policy.md.
"""

from typing import TYPE_CHECKING as _TYPE_CHECKING

from blitnoi._background_tasks import (
    BackgroundTask,
    background_task,
    background_tasks,
    task_cancelled,
    task_progress,
)
from blitnoi._client_storage import cookies, local_storage
from blitnoi._container_end import end
from blitnoi._lazy_dataframe import lazy_source
from blitnoi._server_state import request_rerun, server_state
from blitnoi.ext import (
    audit,
    bundle,
    cache_storage,
    export,
    i18n,
    metrics,
    sessions,
    storage,
    typing,
)
from blitnoi.ext.cross_filter import cross_filter
from blitnoi.ext.grid import Grid, grid, grid_layout
from blitnoi.ext.image_annotator import (
    ImageAnnotationState,
    from_coco,
    from_yolo,
    image_annotator,
    to_coco,
    to_yolo,
)
from blitnoi.ext.occ_viewer import OccItem, OccShape, OccViewerState, occ_viewer

if _TYPE_CHECKING:
    from blitnoi.ext import auth as auth
else:
    # Not shown to them: it would make a name that does not exist an object.
    def __getattr__(name: str) -> object:
        # `auth` is loaded when first used: an app without sign-in providers
        # does not pay for it (docs/specs/speci_issue_8518.md, C-1).
        if name == "auth":
            import importlib

            return importlib.import_module("blitnoi.ext.auth")
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "BackgroundTask",
    "Grid",
    "ImageAnnotationState",
    "OccItem",
    "OccShape",
    "OccViewerState",
    "audit",
    "auth",
    "background_task",
    "background_tasks",
    "bundle",
    "cache_storage",
    "cookies",
    "cross_filter",
    "end",
    "export",
    "from_coco",
    "from_yolo",
    "grid",
    "grid_layout",
    "i18n",
    "image_annotator",
    "lazy_source",
    "local_storage",
    "metrics",
    "occ_viewer",
    "request_rerun",
    "server_state",
    "sessions",
    "storage",
    "task_cancelled",
    "task_progress",
    "to_coco",
    "to_yolo",
    "typing",
]
