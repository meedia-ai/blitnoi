# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Uploads that go straight to a store, and are read back from it (Blitnoï
extension, docs/specs/speci_issue_10827.md).

    uv run blitnoi run examples/bn-ext/storage_uploads.py

`destination` takes "memory" (Streamlit's behavior), "disk" (the same as
`on_disk=True`), a location URL such as "s3://acme-uploads/in", a
`StorageLocation` or a `StorageConnection`. Each upload goes to the store
under a random prefix of its own, with its sanitized name, and the widget
returns `StoredUploadedFile` objects, which read from the store by ranges.
Removing a file from the uploader deletes its object.

The options say how uploads travel, and are given as flags or in
`[blitnoi.storage]`:

    uv run blitnoi run examples/bn-ext/storage_uploads.py \
        --blitnoi.storage.uploadChunkSize 8 \
        --blitnoi.storage.uploadConcurrency 2 \
        --blitnoi.storage.deleteOnRemove true
"""

import tempfile
from pathlib import Path

import pandas as pd

import blitnoi as bn
from blitnoi.ext.storage import StorageConnection

IMAGES = ("image/png", "image/jpeg", "image/gif", "image/webp")
FOLDER = Path(tempfile.gettempdir()) / "blitnoi-storage-uploads"
FOLDER.mkdir(exist_ok=True)

store = bn.connection("uploads", type=StorageConnection, url=FOLDER.as_uri())
# A location under the connection: uploads land in it, nothing else does.
incoming = store.location("incoming")

bn.title("Uploads in a store")
bn.caption(f"Uploads go to `{incoming.location_url}`")

uploads = bn.file_uploader(
    "Images and CSV files",
    type=["png", "jpg", "jpeg", "csv"],
    accept_multiple_files=True,
    destination=incoming,
)
if not uploads:
    bn.info(
        "Upload a file: it goes to the store as it arrives, and the page "
        "reads it back from there."
    )

for upload in uploads:
    # An UploadedFile's name, type and size, and the object's url and key.
    with bn.expander(f"{upload.name}, {upload.size:,} bytes", expanded=True):
        bn.code(f"{upload.url}\nkey {upload.key}", language=None)
        if upload.type in IMAGES:
            bn.image(upload, width=320, alt=f"The image {upload.name}")
        else:
            # pandas reads through the file object, which fetches the ranges
            # it needs and never the whole object unless asked.
            upload.seek(0)
            bn.dataframe(
                pd.read_csv(upload).head(20),
                width="stretch",
                alt=f"The first rows of {upload.name}",
            )
        bn.download_button(
            "Download it from the store",
            data=upload,
            file_name=upload.name,
            key=f"download-{upload.file_id}",
        )

if uploads:
    bn.subheader("What the store holds")
    bn.dataframe(
        pd.DataFrame(
            [
                {"Object": stored.path, "Bytes": stored.stat().size}
                for stored in incoming.list()
            ]
        ),
        hide_index=True,
        width="stretch",
        alt="The objects of the incoming location, one row per object",
    )
    bn.caption(
        "Remove a file from the uploader: its object goes with it, unless "
        "`blitnoi.storage.deleteOnRemove` says otherwise. The end of the "
        "session leaves the objects where they are."
    )
