# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Reports written to and read from a store: S3 and what speaks its
protocol, a directory, or memory (Blitnoï extension,
docs/specs/speci_issue_10827.md).

    uv run blitnoi run examples/bn-ext/storage_reports.py

So that it runs with no bucket, this example points its connection at a
directory of its own. A deployment names its store in secrets instead, and
nothing else changes:

    # .streamlit/secrets.toml
    [connections.reports]
    url = "s3://acme-reports/kpi"
    region = "eu-west-3"
    access_key_id = "AKIA..."
    secret_access_key = "..."

Transfers run without the interpreter lock; objects are read by ranges and
written by parts, never whole in memory.
"""

import datetime
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

import blitnoi as bn
from blitnoi.ext.storage import ObjectNotFoundError, StorageConnection, StorageError

REGIONS = ["North", "South", "East", "West"]
# A file:// location must exist; a bucket is named as it is.
FOLDER = Path(tempfile.gettempdir()) / "blitnoi-storage-reports"
FOLDER.mkdir(exist_ok=True)

reports = bn.connection("reports", type=StorageConnection, url=FOLDER.as_uri())


def sales_of(year: int) -> pd.DataFrame:
    """The figures a nightly job would compute."""
    generator = np.random.default_rng(year)
    return pd.DataFrame(
        {
            "Month": pd.date_range(f"{year}-01-01", periods=12, freq="MS"),
            **{region: generator.integers(80, 260, 12) * 100 for region in REGIONS},
        }
    )


bn.title("Sales reports")
bn.caption(f"Connected to `{reports.location_url}`")

year = bn.selectbox("Year", [2024, 2025, 2026])
path = f"sales/{year}.csv"

if bn.button("Publish the report", type="primary"):
    # A `with` block writes by parts, and one that raises leaves no object.
    with reports.open(path, "w") as file:
        sales_of(year).to_csv(file, index=False)
    # A read with a ttl is an st.cache_data entry: an app that writes what it
    # reads clears the caches, or waits for the ttl to pass.
    bn.cache_data.clear()
    bn.toast(f"{path} written")

try:
    # With a ttl, the read goes through st.cache_data: the page below is
    # drawn from the cache until the entry expires.
    sales = reports.read(path, input_format="csv", ttl="5m")
except ObjectNotFoundError:
    bn.info(f"No `{path}` yet. Publish the report to write it.")
else:
    information = reports.stat(path)
    bn.caption(
        f"{information.size:,} bytes, written "
        f"{information.last_modified:%Y-%m-%d %H:%M} UTC"
        + (f", {information.content_type}" if information.content_type else "")
    )
    bn.line_chart(
        sales.set_index("Month"),
        alt=f"Monthly sales of {year}, one line per region",
    )
    left, right = bn.columns(2)
    # A stored object is served from its store, by ranges as the browser
    # asks: the script makes no request and holds no bytes.
    left.download_button(
        "Download the report",
        data=reports.file(path),
        file_name=f"sales-{year}.csv",
        width="stretch",
    )
    if right.button("Delete it", width="stretch"):
        reports.delete(path)
        bn.cache_data.clear()
        bn.rerun()

objects = reports.list("sales")
if objects:
    bn.subheader("In the store")
    bn.dataframe(
        pd.DataFrame(
            [
                {
                    "Object": stored.path,
                    "Bytes": stored.stat().size,
                    "URL": stored.url,
                }
                for stored in objects
            ]
        ),
        hide_index=True,
        width="stretch",
        alt="The objects of the store, one row per object",
    )

try:
    # Stores that can sign hand the browser a URL of their own; the others
    # raise, and Blitnoï serves the object itself.
    signed = reports.url(path, expires=600)
except (StorageError, NotImplementedError):
    signed = None
bn.caption(
    f"Presigned for ten minutes: `{signed}`"
    if signed
    else "This store cannot sign URLs; a bucket would, and "
    "`blitnoi.storage.presignDownloads` would let the browser fetch from it."
)
bn.caption(f"Today: {datetime.date.today():%Y-%m-%d}")
