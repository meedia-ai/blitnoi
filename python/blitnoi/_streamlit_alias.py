# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`streamlit` imported as Blitnoï, in the process `blitnoi run` serves an app
from (docs/specs/streamlit_imports.md).

The packages of custom components, `streamlit-option-menu`, `streamlit-aggrid`,
`streamlit-folium` and the others, import `streamlit`. Under `blitnoi run`, the
real Streamlit, when installed, would give them its own runtime, which serves
no page: their components would show nothing, and return their defaults. So
`blitnoi run` installs this finder before the script runs, unless
`blitnoi.runner.streamlitAlias` is off: `import streamlit` and `import
streamlit.<module>` give Blitnoï's modules of the same names, and the app's
own `import streamlit as st` runs on Blitnoï too.

What Blitnoï does not have is not found, under Streamlit's name: a package
that needs one of Streamlit's internal modules Blitnoï does not mirror fails to
import, as it would on a Streamlit that removed it.
"""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.util
import sys
from typing import Any

OPTION = "blitnoi.runner.streamlitAlias"


def blitnoi_name(name: str) -> str:
    return "blitnoi" + name.removeprefix("streamlit")


class StreamlitAsBlitnoi(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Finds `streamlit` and its modules as Blitnoï's."""

    def __init__(self) -> None:
        self._specs: dict[str, Any] = {}

    def find_spec(self, name: str, path: Any = None, target: Any = None) -> Any:
        if name != "streamlit" and not name.startswith("streamlit."):
            return None
        try:
            found = importlib.util.find_spec(blitnoi_name(name))
        except ModuleNotFoundError:
            found = None
        return None if found is None else importlib.util.spec_from_loader(name, self)

    def create_module(self, spec: Any) -> Any:
        module = importlib.import_module(blitnoi_name(spec.name))
        self._specs[module.__name__] = module.__spec__
        return module

    def exec_module(self, module: Any) -> None:
        # Imported already; the import system gave it the alias's spec.
        module.__spec__ = self._specs.pop(module.__name__)


def installed() -> bool:
    return any(isinstance(finder, StreamlitAsBlitnoi) for finder in sys.meta_path)


def install() -> bool:
    """Makes `streamlit` import as Blitnoï from now on; returns whether it
    does. A `streamlit` imported before, the real one, is left alone: it
    cannot be replaced under the modules that hold it."""
    if installed():
        return True
    if any(
        name == "streamlit" or name.startswith("streamlit.") for name in sys.modules
    ):
        return False
    sys.meta_path.insert(0, StreamlitAsBlitnoi())
    from blitnoi import _app  # noqa: PLC0415 (import cycle)

    # A launcher's `streamlit.App` is Blitnoï's, which `blitnoi run` serves.
    _app._KNOWN_ASGI_APP_CLASSES += tuple(
        "streamlit" + name.removeprefix("blitnoi")
        for name in _app._KNOWN_ASGI_APP_CLASSES
        if name.startswith("blitnoi")
        and "streamlit" + name.removeprefix("blitnoi")
        not in _app._KNOWN_ASGI_APP_CLASSES
    )
    return True
