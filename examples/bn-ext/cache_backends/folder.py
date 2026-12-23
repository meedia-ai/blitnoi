# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A shared cache backend that keeps its entries in a folder, for the
shared-cache examples (docs/shared-cache.md, "Writing a backend").

    --blitnoi.cache.backend custom
    --blitnoi.cache.storageManager cache_backends.folder:factory

Blitnoï adds the script's folder to `sys.path` before it loads the factory,
so the examples name this module from `examples/bn-ext`. Every replica on
the host that points at the same folder shares its entries, which is enough
to see a value computed once for two `blitnoi run` processes, with no Redis
and no bucket. A deployment uses `backend = "redis"` or `"objectstore"`.

The folder is `BLITNOI_EXAMPLE_CACHE_DIR`, or `blitnoi-shared-cache` under the
system's temporary folder, with one subfolder per namespace and one per
cached function. The values Blitnoï hands over are opaque bytes it signed.
"""

import hashlib
import os
import shutil
import tempfile
import time
import uuid
from pathlib import Path

from blitnoi.ext.cache_storage import CacheStorageKeyNotFoundError


def root() -> Path:
    """The folder every replica of the examples shares."""
    folder = os.environ.get("BLITNOI_EXAMPLE_CACHE_DIR")
    if folder:
        return Path(os.path.expanduser(folder))
    return Path(tempfile.gettempdir()) / "blitnoi-shared-cache"


def namespace_of(function_key: str) -> str:
    """The namespace in `blitnoi:<namespace>:<format>:<function key>`."""
    parts = function_key.split(":")
    return parts[1] if len(parts) > 1 and parts[0] == "blitnoi" else "default"


class FolderStorage:
    """The entries of one cached function: one file per key."""

    def __init__(self, folder: Path, context):
        self._folder = folder
        self._max_entries = context.max_entries
        folder.mkdir(parents=True, exist_ok=True)
        # What the examples list: the function's name, beside its entries.
        (folder / "name").write_text(context.function_display_name, encoding="utf-8")

    def _path(self, key: str) -> Path:
        return self._folder / f"{key}.entry"

    def get(self, key):
        try:
            return self._path(key).read_bytes()
        except FileNotFoundError:
            raise CacheStorageKeyNotFoundError(key) from None

    def set(self, key, value):
        self._folder.mkdir(parents=True, exist_ok=True)
        # Written aside, then renamed: another replica never reads half an entry.
        partial = self._folder / f".{uuid.uuid4().hex}.partial"
        partial.write_bytes(value)
        partial.replace(self._path(key))
        if self._max_entries:
            entries = sorted(
                self._folder.glob("*.entry"), key=lambda path: path.stat().st_mtime
            )
            for old in entries[: -self._max_entries]:
                old.unlink(missing_ok=True)

    def delete(self, key):
        self._path(key).unlink(missing_ok=True)

    def clear(self):
        for entry in self._folder.glob("*.entry"):
            entry.unlink(missing_ok=True)


class FolderManager:
    """Streamlit's cache storage interface, met by its methods."""

    def __init__(self, folder: Path, namespace: str):
        self.folder, self.namespace = folder, namespace

    def create(self, context):
        key = context.function_key
        digest = hashlib.sha256(key.encode()).hexdigest()[:16]
        return FolderStorage(self.folder / namespace_of(key) / digest, context)

    def check_context(self, context):
        pass

    def clear_all(self):
        """`st.cache_data.clear()` and `blitnoi cache clear`: every entry of
        the namespace, and how many there were."""
        folder = self.folder / self.namespace
        removed = len(list(folder.glob("*/*.entry")))
        shutil.rmtree(folder, ignore_errors=True)
        return removed


def factory():
    import blitnoi as bn  # noqa: PLC0415 (read as the server starts)

    return FolderManager(root(), bn.get_option("blitnoi.cache.namespace"))


def entries(namespace: str) -> list[dict]:
    """What the folder holds for a namespace, newest first: for the pages."""
    rows = []
    for entry in (root() / namespace).glob("*/*.entry"):
        try:
            stat = entry.stat()
            name = (entry.parent / "name").read_text(encoding="utf-8")
        except FileNotFoundError:  # another replica just cleared it
            continue
        rows.append(
            {
                "Function": name.rpartition(".")[2],
                "Key": entry.stem[:12],
                "Size": f"{stat.st_size:,} bytes",
                "Written": f"{time.time() - stat.st_mtime:,.0f} s ago",
                "_mtime": stat.st_mtime,
            }
        )
    rows.sort(key=lambda row: row.pop("_mtime"), reverse=True)
    return rows
