# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A whole folder uploaded to disk, its structure kept, and large files
written as they arrive (Blitnoï extension, docs/specs/speci_issue_904.md).

    uv run blitnoi run examples/bn-ext/uploads_on_disk_folder.py \
        --blitnoi.uploads.directory /tmp/blitnoi-uploads \
        --blitnoi.uploads.spoolThreshold 0

With these options, the files go under /tmp/blitnoi-uploads, and every
upload of this session goes to disk as it arrives, whatever its size, so
that the server's memory stays bounded.
"""

import os
from pathlib import Path

import pandas as pd

import blitnoi as bn

bn.title("A folder on disk")
uploads = bn.file_uploader(
    "A folder of photos or documents", accept_multiple_files="directory", on_disk=True
)
if not uploads:
    bn.info("Upload a folder: its files keep their places under one directory.")
    bn.stop()

paths = [Path(upload.path) for upload in uploads]
# The directory that holds the folder, as the browser sent it.
root = Path(os.path.commonpath([path.parent for path in paths]))

first, second = bn.columns(2)
first.metric("Files", len(uploads))
second.metric("Total", f"{sum(upload.size for upload in uploads) / 1e6:,.1f} MB")
bn.dataframe(
    pd.DataFrame(
        {
            "Path": [str(path.relative_to(root)) for path in paths],
            "Type": [upload.type for upload in uploads],
            "Bytes": [upload.size for upload in uploads],
        }
    ),
    hide_index=True,
)
bn.caption(f"On the server, under {root}")

images = [upload for upload in uploads if upload.type.startswith("image/")]
if images:
    bn.subheader("Photos")
    # st.image takes the files on disk as they are.
    bn.image(
        images[:12],
        caption=[image.name for image in images[:12]],
        width=160,
        alt=[f"Uploaded photo {image.name}" for image in images[:12]],
    )

chosen = bn.selectbox(
    "Download a file back", uploads, format_func=lambda upload: upload.name
)
bn.download_button("Download", data=chosen, file_name=chosen.name, mime=chosen.type)
