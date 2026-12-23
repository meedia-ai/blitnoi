# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Blitnoï extension: what the app knows of the bundle it runs from
(docs/specs/speci_issue_1370.md, FR-23).

`blitnoi bundle` makes a folder, or a file, that runs the app on a machine
with nothing installed. The folder may be where the user cannot write, as
under `Program Files`; the launcher gives the app a data directory of the
user's own:

    import blitnoi as bn

    info = bn.ext.bundle.info()
    folder = info.data_dir if info else Path(".")     # None under blitnoi run
    (folder / "notes.txt").write_text(text)

`__file__` and paths relative to the app's folder need nothing special: the
app's files are real files, as `blitnoi run` sees them.

On Streamlit, `st.ext` does not exist: a script meant for both tests
`hasattr(st, "ext")` first.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

__all__ = ["BundleInfo", "info"]

# What the launcher sets: the manifest's path, and the data directory.
_MANIFEST_ENV = "BLITNOI_BUNDLE"
_DATA_ENV = "BLITNOI_BUNDLE_DATA"


@dataclass(frozen=True)
class BundleInfo:
    """Blitnoï extension: the bundle the app runs from."""

    # The launcher's name, as `blitnoi bundle --name` gave it.
    name: str
    # The version of Blitnoï the bundle holds.
    version: str
    # The platform it was built for, such as "x86_64-pc-windows-msvc".
    target: str
    # A folder the user can write, kept between runs and builds of the
    # same app: `$XDG_DATA_HOME/blitnoi/<name>` or `%LOCALAPPDATA%\\blitnoi\\<name>`.
    data_dir: Path


_cached: tuple[str, BundleInfo] | None = None


def info() -> BundleInfo | None:
    """Blitnoï extension: the bundle the app runs from, or `None` when it
    does not run from one, as under `blitnoi run`."""
    global _cached  # noqa: PLW0603
    manifest = os.environ.get(_MANIFEST_ENV)
    if not manifest:
        return None
    if _cached is not None and _cached[0] == manifest:
        return _cached[1]
    data = json.loads(Path(manifest).read_text(encoding="utf-8"))
    found = BundleInfo(
        name=data["name"],
        version=data["blitnoi"]["version"],
        target=data["target"],
        data_dir=Path(os.environ.get(_DATA_ENV) or Path(manifest).parent),
    )
    _cached = (manifest, found)
    return found
