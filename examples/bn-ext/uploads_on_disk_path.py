# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Uploaded files as paths on the server's disk, for the tools that take a
path and not bytes, such as sqlite3 (Blitnoï extension,
docs/specs/speci_issue_904.md).

    uv run blitnoi run examples/bn-ext/uploads_on_disk_path.py

Each file is written once, in a directory only the server's user can read,
and goes when the viewer removes it or the session ends.
"""

import hashlib
import sqlite3
import zipfile
from pathlib import Path

import pandas as pd

import blitnoi as bn


@bn.cache_data
def read_table(upload) -> pd.DataFrame:
    # cache_data hashes an uploaded file on disk by a digest of its
    # content, without reading it.
    return pd.read_csv(upload.path)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


bn.title("Files as paths")
uploads = bn.file_uploader(
    "CSV, ZIP or SQLite files",
    type=["csv", "zip", "db", "sqlite"],
    accept_multiple_files=True,
    on_disk=True,
)
if not uploads:
    bn.info("Upload a file: this page reads it from its path on the server.")

for upload in uploads:
    path = Path(upload.path)
    with bn.expander(f"{upload.name}, {upload.size:,} bytes", expanded=True):
        bn.code(f"{path}\nsha256 {sha256(path)}", language=None)
        suffix = path.suffix.lower()
        if suffix == ".csv":
            bn.dataframe(read_table(upload).head(100))
        elif suffix == ".zip":
            with zipfile.ZipFile(path) as archive:
                bn.dataframe(
                    pd.DataFrame(
                        [
                            (entry.filename, entry.file_size)
                            for entry in archive.infolist()
                        ],
                        columns=["Name", "Bytes"],
                    ),
                    hide_index=True,
                )
        else:
            # sqlite3 needs a file: bytes in memory would not do.
            with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as database:
                tables = database.execute(
                    "select name from sqlite_master where type = 'table' order by name"
                ).fetchall()
            bn.write("Tables:", ", ".join(name for (name,) in tables) or "none")
