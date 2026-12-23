# Files in object storage

`bn.ext.storage` reads and writes the objects of S3 and of the stores
compatible with it (MinIO, Ceph), of a local directory, and of an in-memory
store for tests ([specification](../specs/speci_issue_10827.md)). Transfers run
without the interpreter lock; large objects are read by ranges and written
by parts, never whole in memory.

```python
import blitnoi as bn
from blitnoi.ext.storage import StorageConnection

reports = bn.connection("reports", type=StorageConnection)
sales = reports.read("sales/2025.csv", input_format="csv", ttl="1h")
bn.dataframe(sales)

with reports.open("exports/weekly.parquet", "wb") as f:
    sales.to_parquet(f)
bn.link_button("Share", reports.url("exports/weekly.parquet", expires=3600))
```

```toml
# .streamlit/secrets.toml
[connections.reports]
url = "s3://acme-reports/kpi"
region = "eu-west-3"
access_key_id = "AKIA..."
secret_access_key = "..."
```

- **Locations** are URLs: `s3://bucket/prefix`, with `?endpoint=…` and
  `region=…` for a store compatible with S3 (`s3://data/in?endpoint=http://minio:9000`);
  `file:///directory`, which must exist; `memory://name`, shared by the
  process, for tests. `gs://` and `azblob://` are to come. The
  [object storage guide](../object-storage.md) covers each store, presigned
  downloads, lifecycle rules and large uploads.
- **Credentials** come from the connection's settings, in its
  `[connections.<name>]` table or as arguments of `st.connection`
  (`url`, `access_key_id`, `secret_access_key`, `session_token`, `region`,
  `endpoint`), and otherwise from the provider's environment:
  `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, profiles and roles. They
  never appear in URLs, errors or logs.
- **A connection or a location** (`conn.location("sub")`) offers `read`
  (bytes, or with `input_format` `"csv"`, `"parquet"`, `"json"`,
  `"jsonl"` or `"text"` a DataFrame or a string; cached with
  `st.cache_data` when given a `ttl`), `open` (`"rb"`, `"r"`, `"wb"`,
  `"w"`; a `with` block that raises discards what it wrote), `write` (bytes,
  str, a path or a file object), `exists`, `stat`, `list`, `delete`, `file`
  and `url`, a presigned URL for stores that can sign.
- **The same functions take URLs**, with the environment's credentials:
  `bn.ext.storage.read("s3://…")`, `write`, `open`, and so on.
- **Failures** raise `bn.ext.storage.StorageError`, an `OSError`; a missing
  object raises `ObjectNotFoundError`, which is also a `FileNotFoundError`.
- A `StoredObject` pickles as its URL, without credentials.
- **Uploads to a store.** `st.file_uploader(..., destination=...)` takes
  `"memory"` (Streamlit's behavior), `"disk"` (the same as `on_disk=True`),
  a location URL, a `StorageLocation` or a `StorageConnection`. With a
  location, each upload goes to the store, under a random prefix for each
  widget value, with its sanitized name (`data.csv`, `data (2).csv`), and
  the widget returns `StoredUploadedFile` objects (`bn.ext.typing`). They
  have the `name`, `type`, `size` and `file_id` of an `UploadedFile`, the
  `url` and `key` of their object and `presign()`, and read from the store
  by ranges. An upload first goes to the server's disk as it arrives, as
  `on_disk` spools it, then to the store the first time the uploader returns
  it; an object is written once, and never replaces another. Removing a file
  from the uploader deletes its object; the end of the session does not.

  | Option | Default | Meaning |
  |---|---|---|
  | `blitnoi.storage.uploadChunkSize` | `8` | Megabytes in each part of an upload, at least 5 |
  | `blitnoi.storage.uploadConcurrency` | `2` | Parts of an upload sent at once |
  | `blitnoi.storage.deleteOnRemove` | `true` | Whether removing a file from its uploader deletes its object |
  | `blitnoi.storage.presignDownloads` | `false` | Serve stored downloads and media through presigned URLs |
  | `blitnoi.storage.presignExpiry` | `3600` | Seconds a presigned URL is valid, at most seven days |
  | `blitnoi.storage.timeout` | `30.0` | Seconds each request to a store may take, not a whole transfer |

- **Serving files where they are.** A `StoredObject`
  (`storage.file(url)`, `conn.file(path)`, what `write` returns) or a
  `DiskUploadedFile` given to `st.download_button`, `st.audio` or
  `st.video` is copied to Blitnoï's own disk during the run that shows it,
  never whole in memory, and the browser fetches that copy, by ranges as it
  asks; `blitnoi.protocol.mediaSnapshotMaxBytes` (1 GiB) bounds these copies
  for the process. A download is named after the object or the upload, and
  typed after its name unless `mime` is given. `st.image` reads the object,
  which it decodes.
- **Presigned downloads.** With `blitnoi.storage.presignDownloads = true`,
  the download buttons and media elements of stored objects get a URL
  signed by the store, valid `presignExpiry` seconds and signed again at
  each run, and the browser fetches the object from the store. The bucket
  then needs a CORS rule, and whoever has the URL can read the object until
  it expires: see the [guide](../object-storage.md#presigned-downloads).
  Blitnoï signs only with the `private-fresh` or `public` cache policy. Stores that cannot sign are served by Blitnoï.
