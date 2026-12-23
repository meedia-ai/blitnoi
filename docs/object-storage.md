# Files in object storage

A guide to running Blitnoï with a bucket: the stores, their credentials,
presigned downloads, housekeeping, and large uploads. The API itself is in
[Extensions](extensions/object-storage.md), and its reasons in the
[specification](specs/speci_issue_10827.md).

## Stores and credentials

| Store | Location | Credentials, when the connection gives none |
|---|---|---|
| Amazon S3 | `s3://bucket/prefix`, with `?region=eu-west-3` | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN`, profiles, instance and task roles |
| S3-compatible (MinIO, Ceph, …) | `s3://bucket/prefix?endpoint=http://minio:9000` | The same |
| A local directory | `file:///srv/data`, which must exist | None: the server's user's permissions |
| In memory, for tests | `memory://name` | None |

Google Cloud Storage (`gs://`) and Azure Blob Storage (`azblob://`) are to
come. A connection's credentials go in its table of
`.streamlit/secrets.toml`, or as arguments of `st.connection`; they never
appear in URLs, errors, logs or `repr`.

### An S3 server, to try it out

RustFS, for one, whose image has its client:

```bash
docker run -d --name rustfs -p 9000:9000 \
  -e RUSTFS_ACCESS_KEY=blitnoi -e RUSTFS_SECRET_KEY=change-me rustfs/rustfs:1.0.7
docker exec rustfs sh -c \
  "rc alias set local http://127.0.0.1:9000 blitnoi change-me && rc bucket create local/uploads"
```

```toml
# .streamlit/secrets.toml
[connections.uploads]
url = "s3://uploads/incoming"
endpoint = "http://127.0.0.1:9000"
access_key_id = "blitnoi"
secret_access_key = "change-me"
```

```python
uploads = bn.connection("uploads", type=StorageConnection)
scans = bn.file_uploader("Scans", accept_multiple_files=True, destination=uploads)
```

### The least an app needs

An uploader whose destination is `s3://acme-uploads/incoming` writes,
reads and deletes its objects, aborts the multipart uploads it gives up,
and lists nothing else. An IAM policy for it:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["s3:PutObject", "s3:GetObject", "s3:DeleteObject", "s3:AbortMultipartUpload"],
      "Resource": "arn:aws:s3:::acme-uploads/incoming/*"
    },
    {
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::acme-uploads",
      "Condition": {"StringLike": {"s3:prefix": "incoming/*"}}
    }
  ]
}
```

`blitnoi export` to a site needs `s3:ListBucket` and `s3:DeleteObject` on its
prefix too, to replace the objects of an earlier export.

## Presigned downloads

By default, Blitnoï copies a stored object to its own disk during the run
that shows it, and the browser fetches that copy;
`blitnoi.protocol.mediaSnapshotMaxBytes` (1 GiB) bounds these copies for the
process. With `blitnoi.storage.presignDownloads =
true`, download buttons and media elements get a URL signed by the store
instead, and the server carries none of the bytes. A signed URL is read by
whoever has it, without the session's authorization: Blitnoï issues one
only with a cache policy that allows that,
`private-fresh` or `public` ([cache policy](session-protocol.md#cache-policy));
with `private`, its default, Blitnoï serves the object.

```toml
# .streamlit/config.toml
[blitnoi.storage]
presignDownloads = true
presignExpiry = 900   # seconds; S3 signs for at most seven days

[blitnoi.protocol]
cachePolicy = "private-fresh"
```

What it costs:

- **A CORS rule.** Streamlit's download button fetches its URL once when
  it renders. Without a rule that allows `GET` from the app's origin, the
  browser logs an error (the download itself works):

  ```json
  [{"AllowedOrigins": ["https://app.example.com"], "AllowedMethods": ["GET"], "AllowedHeaders": ["*"], "MaxAgeSeconds": 3600}]
  ```

- **One more transfer per render** of each download button, for that
  fetch.
- **A bearer token.** Until it expires, whoever has the URL can read the
  object. URLs are signed again at each run, so a page left open keeps
  working only for `presignExpiry` seconds after its last run.
- **Signing credentials.** S3 signs with keys or a role. The download keeps
  its name and type: the URL asks the store for them. A store that cannot
  sign, and `file://` and `memory://`, are served by Blitnoï as before, and
  the server logs it once at debug level.

Blitnoï never makes an object public: a presigned URL is the only way it
gives a browser direct access to a store.

## Housekeeping

Objects outlive their sessions: removing a file from its uploader deletes
its object (`blitnoi.storage.deleteOnRemove`), the end of a session does
not. A lifecycle rule deletes what an app forgets, and aborts the
multipart uploads a crash leaves behind:

```json
{
  "Rules": [
    {
      "ID": "uploads-expire",
      "Filter": {"Prefix": "incoming/"},
      "Status": "Enabled",
      "Expiration": {"Days": 30},
      "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 1}
    }
  ]
}
```

## A shared cache in a bucket

With `blitnoi.cache.backend = "objectstore"`, the replicas of an app share
`st.cache_data` through a bucket (see
[Extensions](extensions/shared-cache.md)):

```toml
[blitnoi.cache]
backend = "objectstore"
objectStoreUrl = "s3://acme-cache/sales?endpoint=https://minio.internal:9000"
namespace = "sales-dashboard"
signingKey = "env:BLITNOI_CACHE_SIGNING_KEY"
```

- Its entries are objects under `sales/blitnoi/<namespace>/`. The replicas
  need `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject` and
  `s3:ListBucket` on that prefix, and conditional writes, which S3 and
  recent MinIO releases support.
- A lifecycle rule on that prefix deletes what nobody reads again: the
  entries a clear left behind, and those whose `ttl` passed that no replica
  met.
- Each hit reads the generations and the entry, a few requests of 10 to
  100 ms each on a cloud store: a bucket suits values that take seconds to
  compute. `blitnoi.cache.localTtl` spares the store the values read on every
  rerun.
- Requests are billed: each hit makes a few reads, each miss a write, and
  a clear a listing and deletions. The metrics count them
  (`blitnoi_cache_storage_requests_total`).
- Entries are signed, not encrypted: whoever can read the prefix can read
  the values. The bucket's own encryption at rest, SSE-S3 or SSE-KMS with a
  key the app's role may use, protects them on disk, and the bucket's
  permissions decide who reads them.

## Large uploads

- The frontend sends each file in one HTTP request: nothing resumes it, and
  a dropped connection means uploading again.
- Behind nginx, let that request through and stream it:

  ```nginx
  client_max_body_size 20g;
  proxy_request_buffering off;
  proxy_read_timeout 3600s;
  ```

- The server writes the upload to its disk as it arrives, then sends it to
  the store in parts of `blitnoi.storage.uploadChunkSize` megabytes,
  `blitnoi.storage.uploadConcurrency` at a time. Its disk needs room for the
  uploads in flight.
- S3 takes at most 10,000 parts of at most 5 GB each: with the default
  8 MB parts, an object can reach 80 GB. Raise `uploadChunkSize` for larger
  files.
- `blitnoi.storage.timeout` (30 seconds) limits each request to the store,
  and each part of a transfer, not a whole transfer.

## Moving from `FilesConnection`

`StorageConnection` takes the names of `st-files-connection`, so that most
apps change their connection type and their settings, not their calls.

| `FilesConnection` | `StorageConnection` |
|---|---|
| `conn.read(path, input_format=..., ttl=...)` | The same, with `csv`, `parquet`, `json`, `jsonl` and `text` |
| `conn.open(path, mode)` | The same, for `rb`, `r`, `wb` and `w` |
| `conn.fs` (an fsspec file system) | None: `write`, `exists`, `stat`, `list`, `delete`, `file` and `url` instead |

What differs:

- Paths are relative to the connection's URL (`"sales/2025.csv"` under
  `s3://acme/kpi`), not `bucket/key` paths.
- `read` returns bytes when `input_format` is not given, and passes no
  further arguments to pandas: open the object and call the reader yourself
  for those.
- Settings are `url`, `access_key_id`, `secret_access_key`, `session_token`,
  `region` and `endpoint`, not fsspec's.
