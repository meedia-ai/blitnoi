# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""ASGI integration of Blitnoï, as `streamlit.starlette`: the App class,
for running apps with any ASGI server (uvicorn, hypercorn, etc.).

Example
-------
>>> import blitnoi as bn
>>> app = bn.App("main.py")
"""

from blitnoi._app import App

__all__ = ["App"]
