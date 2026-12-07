# Functional specification: files in object storage (uploads to a bucket, downloads and exports from it)

| | |
|---|---|
| Source request | [streamlit/streamlit#10827](https://github.com/streamlit/streamlit/issues/10827), "Upload files to S3 with `st.file_uploader`" |
| Related requests | [#10828](https://github.com/streamlit/streamlit/issues/10828) (upload files to disk), [#904](https://github.com/streamlit/streamlit/issues/904) (return a path, 189 👍), [#9218](https://github.com/streamlit/streamlit/issues/9218) (large uploads kill the server), [#6999](https://github.com/streamlit/streamlit/issues/6999) (multipart uploads), [#5938](https://github.com/streamlit/streamlit/issues/5938) (uploads of 4.5 GB and more), [#5053](https://github.com/streamlit/streamlit/issues/5053) (deferred download data), [PR #14902](https://github.com/streamlit/streamlit/pull/14902) (spec: custom storage API for `st.App`), [streamlit/files-connection](https://github.com/streamlit/files-connection) |
| Status | Delivered on 2026-09-15 ([Object storage](../object-storage.md)) |
| Date | 2026-09-14 |
| Baseline | Streamlit 1.68.0 |
| Written against | Streamlit 1.63.0, where the behavior this document reports and the evidence in it were checked |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |
| Builds on | [904](speci_issue_904.md) (uploads on disk), [611](speci_issue_611.md) (static snapshots), [5849](speci_issue_5849.md) (its storage layer, H8 and H9) |

---

## 1. Summary

Streamlit keeps every uploaded file whole in server memory, and every file a
page serves (a download, a video) too. Large files crash servers (#9218),
and files written to the server's disk vanish when it restarts (#10827).
Teams keep their data in object storage (S3, Google Cloud Storage, Azure
Blob Storage, MinIO), but Streamlit's only bridge to it, the
`FilesConnection` package, has been frozen at 0.1.0 since 2023.

Blitnoï adds, as extensions:

- **`destination` on `st.file_uploader`**, the name Streamlit's maintainers
  proposed in #10827 and #10828: `"memory"` (the default, Streamlit's
  behavior), `"disk"` (the same as 904's `on_disk=True`), or a storage
  location. With a location, an upload goes through the server into the
  bucket, never whole in memory, and the widget returns
  `StoredUploadedFile` objects that read from the bucket.
- **`bn.ext.storage`**: a `StorageConnection` for `st.connection`, whose
  credentials live in `secrets.toml` as for Streamlit's other connections,
  and functions that read, write, list, delete and sign objects.
- **Stored objects wherever a file is shown or downloaded**
  (`st.download_button`, `st.image`, `st.audio`, `st.video`, `st.pdf`):
  Blitnoï serves them from the bucket by ranges, never whole in memory, or,
  when the deployment asks, as presigned URLs the browser fetches itself.
- **Exports to a bucket**: `blitnoi export app.py -o s3://reports/kpi.zip`
  and `AppTest.export("s3://...")`.

The storage layer is Rust: Apache OpenDAL, built with rustls on `ring`
alone, as the rest of Blitnoï (5849, H8). Transfers run on Blitnoï's runtime,
without the interpreter lock. A script that uses none of this behaves
exactly as on Streamlit.

---

## 2. Understanding the need

### 2.1 Demand signals

Counted on 2026-09-14.

- **Large uploads** are the strongest signal:
  - #904, "Let file_uploader return path, instead of reading the file in",
    open since 2020, 189 👍 and 89 comments: "large files (up to
    GBs)…reading them directly into memory is not acceptable". jrieke,
    maintainer, 2023-03-04: "not a super easy issue to fix
    engineering-wise".
  - #9218, "file_uploader with large file results in server getting
    killed", open, 24 👍. kajarenc, maintainer: "uploaded files are stored
    in RAM (not on disk)", so the crash is expected; each file is even held
    twice.
  - #8983 (413 errors behind proxies, 42 👍), #5938 (a `uint32` size field
    breaks uploads of 4.5 GB and more, 17 👍), #6999 (multipart uploads for
    Cloudflare's 100 MB limit, 11 👍).
  - Forum: "Bypassing the 200MB size limit" (14,730 views); "Big datasets
    (tens of GB)" (2026, staff: `st.file_uploader` is "not recommended" at
    that size).
- **Uploading to object storage** has been asked by the maintainers
  themselves:
  - #10827, opened by jrieke on 2025-03-18, 21 👍: "upload files directly
    to S3 or other external file storages. This should not store the file
    in memory." Proposed API: "a parameter
    `destination="memory"|"disk"|"s3"`", with the S3 secrets "tied in
    with `st.connection`", and possibly "your own mechanism".
  - #10828, its twin for the disk (10 👍), the same parameter, and
    jrieke's note that it needs "bigger changes to our server framework".
  - PR #14902 (spec, open) proposes `media_file_storage` and
    `uploaded_file_manager` hooks on `st.App`.
  - No issue asks for presigned upload URLs.
- **Large downloads** are a moderate signal: #5053 (171 👍) was answered in
  1.52 by a callable `data`, which still produces the bytes in memory;
  forum "Download button without storing data in memory" (1,988 views,
  answered with a raw `<a>` link in `st.markdown`). Nobody asks for
  presigned downloads by name.
- **`FilesConnection`** is weak: one release, 0.1.0 of 2023-09-26; no push
  since 2024-06-28; files-connection#6 ("Download a file from S3": passing
  its file object to `st.download_button` fails) unanswered; an encoding PR
  unmerged since 2024-06-28. Forum answers tell users to call s3fs or
  gcsfs directly.

### 2.2 Who needs it

| Persona | Need |
|---|---|
| **App developer** receiving large files (videos, scans, meshes, datasets) | Accept them without crashing the server, and keep them after the session. |
| **Platform engineer** running containers without persistent disks, or several replicas | Files that survive restarts and that every replica can read; credentials from the platform (roles, workload identity), not from code. |
| **Data team** publishing reports | Write exports and outputs to the bucket where they are shared. |
| **Security reviewer** | Credentials out of code and logs; no public objects; signed URLs that expire. |

### 2.3 Needs derived from the discussion

- **N1. Uploads that never sit whole in memory**, whatever their size.
- **N2. Files that outlive the server**, in the store the team already uses.
- **N3. Credentials as Streamlit apps already hold them**: `st.connection`
  and `secrets.toml`, or the platform's own identity.
- **N4. Serving large files without loading them**: downloads and media
  read from the store by ranges.
- **N5. Writing outputs to the store**: exports, generated files.
- **N6. Replicas share the files**: an object stored by one replica is
  readable by all.
- **N7. The widgets look and behave as they do**: same frontend, same
  errors, same limits.
- **N8. Failures are clear**: a store that refuses an upload shows an error
  on the file row, and the log says why, without secrets.

### 2.4 What Streamlit 1.63 and Blitnoï do today

**Streamlit 1.63.0**:

- **Uploads.** The frontend sends each file in one multipart `PUT`
  (`uploadFileUploaderFile` builds a `FormData` in the pinned bundle's
  `index` chunk), to the URL the server gave in `FileURLsResponse`. The
  server keeps the file in memory for the session.
- **The server does not know the widget** a file is for:
  `FileURLsRequest` carries only `request_id`, `file_names` and
  `session_id` (`Common.proto`, lines 56-60).
- **Upload URLs are the server's**: a URL that does not start with
  `/_stcore/upload_file` is used as given (`buildFileUploadURL`).
- **Downloads and media.** `st.download_button` and the media commands hand
  bytes to the media file manager, in memory. The download button clicks an
  `<a>` element; it uses absolute URLs as given (`buildDownloadUrl`), and on
  render it fetches the URL once with a `GET` to report a broken source
  (`checkSourceUrlResponse`). A callable `data` (1.52) is called on click
  (`requestDeferredFile`), and its bytes are served the same way.
- **Object storage** only through `st.connection` and the separate
  `FilesConnection` package (fsspec).

**Blitnoï today**:

- 904's `on_disk=True` streams uploads to a private local directory in
  spooling sessions, and returns `DiskUploadedFile` objects with a path.
- Media files are kept in memory, as `Bytes` (`crates/blitnoi-server/src/media.rs`).
  A `DiskUploadedFile` given to `st.video`, `st.audio` or
  `st.download_button` becomes a path, and its file is read whole into
  memory to be served (`python/blitnoi/_media.py`).
- `blitnoi export` and `AppTest.export()` write local paths only.
- There is no storage connection, and OpenDAL is not a dependency yet.

---

## 3. Goals and non-goals

### Goals

- **G1.** `destination` on `st.file_uploader`, with Streamlit's proposed
  values, and storage locations that take uploads without holding them in
  memory.
- **G2.** A storage connection and functions under `bn.ext.storage`, with
  Streamlit's `st.connection` idiom for credentials.
- **G3.** Stored objects served by ranges wherever Blitnoï serves a file,
  with presigned URLs as an option.
- **G4.** Exports written to a bucket.
- **G5.** S3 and S3-compatible stores, Google Cloud Storage, Azure Blob
  Storage, a local directory, and an in-memory store for tests.
- **G6.** Every valid Streamlit 1.63 script behaves exactly as on Streamlit
  (P-1, P-2).

### Non-goals

- **Uploads straight from the browser to the bucket.** The frontend sends a
  multipart body, which a presigned `PUT` would store as it is, envelope
  included; a presigned `POST` form needs another request shape. Both need
  a patch of the bundle (Tier 3) (§9, Q4).
- **Resumable or chunked uploads** (#6999): the frontend sends one request
  per file.
- **Replacing sticky sessions.** The upload request must still reach the
  replica that holds the session. What becomes shared is the stored file.
- **Streamlit's own media store in a bucket** (PR #14902's
  `media_file_storage`): the files Blitnoï generates for a page (images,
  pyplot figures) stay in memory. Only objects the script names are served
  from the store.
- **A general filesystem layer** replacing fsspec, and dataframe readers for
  every format.
- **Encryption** beyond the store's own, and object lifecycle management.

---

## 4. Functional requirements

### 4.1 Locations and credentials

**FR-1. Locations.** A location is a URL:

| Scheme | Store | Example |
|---|---|---|
| `s3://` | S3 and S3-compatible stores | `s3://acme-uploads/scans`, `s3://data/in?endpoint=https://minio.internal:9000` |
| `gs://` | Google Cloud Storage | `gs://acme-reports/kpi` |
| `azblob://` | Azure Blob Storage | `azblob://uploads/scans?account=acmestore` |
| `file://` | A local directory, which must exist | `file:///srv/shared/uploads` |
| `memory://` | An in-memory store, for tests | `memory://uploads` |

- The path after the bucket is a prefix. Query parameters: `endpoint` and
  `region` for S3, `account` for Azure. Any other parameter is refused
  (FR-17).
- A `StorageLocation` (FR-3) is the same thing as an object, with its
  connection's credentials.

**FR-2. Credentials.**

- **For a URL**, credentials come from where each provider's own tools take
  them:
  - S3: `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN`,
    profiles, and instance or pod roles;
  - Google Cloud Storage: `GOOGLE_APPLICATION_CREDENTIALS` and workload
    identity;
  - Azure: `AZURE_STORAGE_ACCOUNT_KEY`, `AZURE_STORAGE_SAS_TOKEN` or a
    managed identity.
- **For a connection** (FR-3), from its secrets, as Streamlit's other
  connections take theirs: a `[connections.<name>]` table of
  `secrets.toml`, or keyword arguments of `st.connection`.

  ```toml
  # .streamlit/secrets.toml
  [connections.uploads]
  url = "s3://acme-uploads/scans"
  region = "eu-west-3"
  access_key_id = "AKIA..."
  secret_access_key = "..."
  ```

  Keys: `url`, and for S3 `access_key_id`, `secret_access_key`,
  `session_token`, `region`, `endpoint`; for Google Cloud Storage
  `credential` (the JSON of a service account, or the path to it); for
  Azure `account_name`, `account_key`, `sas_token`. Keys left out fall back
  to the provider's environment, as for a URL.
- Credentials never appear in logs, errors, protobufs, metrics or `repr`.

**FR-3. The storage connection.** `bn.ext.storage.StorageConnection`, a
`BaseConnection` (A-2), is created with `st.connection`:

```python
import blitnoi as bn
from blitnoi.ext.storage import StorageConnection

uploads = bn.connection("uploads", type=StorageConnection)
```

It offers:

| Member | Meaning |
|---|---|
| `location(path="")` | A `StorageLocation` under the connection's URL, for `destination` (FR-4) and exports. |
| `read(path, *, input_format=None, ttl=None)` | The object's content: `bytes`, or with `input_format` (`"csv"`, `"parquet"`, `"json"`, `"jsonl"`, `"text"`) a DataFrame or a string, as `FilesConnection.read` gives. With `ttl`, the result is cached with `st.cache_data`, as Streamlit's connections cache their reads. |
| `open(path, mode="rb")` | A file object that reads by ranges (`"rb"`), or writes as it goes (`"wb"`), never holding the whole object. |
| `write(path, data)` | Writes `bytes`, `str`, a readable file object, a path, a `DiskUploadedFile` or a `StoredUploadedFile`, streaming. Returns a `StoredObject`. |
| `exists(path)`, `stat(path)`, `list(prefix="")`, `delete(path)` | As their names say. `stat` gives size, content type, last modified time and ETag; `list` yields `StoredObject`s. |
| `file(path)` | A `StoredObject` for the path, with no request made (FR-10). |
| `url(path, *, expires=3600)` | A presigned GET URL, for stores that can sign (FR-12). |
| `reset()` | As for every connection: forgets the client, which is made again on next use. |

- The module offers the same functions on URLs, with the credentials of
  FR-2: `bn.ext.storage.read("s3://...")`, `open`, `write`, `exists`,
  `stat`, `list`, `delete`, `file` and `url`.
- The names follow `FilesConnection` (`read`, `open`, `input_format`,
  `ttl`), so that apps written for it move with few changes (§9, Q7).
- `st.connection` gains no new type string: `StorageConnection` is passed
  as a class, which Streamlit already accepts (A-4).

### 4.2 Uploads to a destination

**FR-4. The parameter.** `st.file_uploader` accepts a new keyword-only
parameter, `destination`, after all of Streamlit's parameters and after
`on_disk` (A-1). Its values are those #10827 and #10828 propose, and
storage locations:

| Value | Meaning |
|---|---|
| `"memory"` (default) | Streamlit's behavior: `UploadedFile` objects in memory. |
| `"disk"` | 904's behavior, the same as `on_disk=True`: `DiskUploadedFile` objects. |
| A location URL (`"s3://bucket/prefix"`, …) | Uploads go to the store (FR-6). The widget returns `StoredUploadedFile` objects. |
| A `StorageLocation`, or a `StorageConnection` for its root | The same, with the connection's credentials. |

```python
scans = bn.file_uploader(
    "Scans",
    type=["dcm", "nii"],
    accept_multiple_files=True,
    destination=uploads.location("incoming"),
)
for scan in scans:
    bn.write(scan.name, scan.size, scan.url)  # s3://acme-uploads/scans/incoming/…
    header = scan.read(512)  # a range request, not the whole file
```

- `on_disk=True` together with a `destination` other than `"disk"` raises
  `storage-destination-conflict` (FR-17).
- The parameter works wherever `file_uploader` does: containers, forms,
  fragments, dialogs, the sidebar.

**FR-5. The returned type.** `bn.ext.typing.StoredUploadedFile`, a
read-only `io.BufferedIOBase`, as `DiskUploadedFile` is (904 FR-2, FR-3):

| Member | Meaning |
|---|---|
| `name`, `type`, `size`, `file_id` | As `UploadedFile`. |
| `url` | The object's location URL, without credentials. |
| `key` | The object's key in its bucket. |
| `read`, `seek`, `readline`, iteration, `close`, context manager | Read by ranges from the store, with a read-ahead buffer; the object is never loaded whole. |
| `open(mode="rb")` | A new, independent reader. |
| `getvalue()` | The whole content, as for `UploadedFile`; its docstring warns that it loads the object. |
| `presign(expires=3600)` | A presigned GET URL (FR-12). |

- It is neither an `UploadedFile` nor an `io.BytesIO`, for 904's reasons,
  and not `os.PathLike`: it has no local path. Libraries that need one
  take `destination="disk"`, or a copy the script makes with
  `bn.ext.storage`.
- The shapes of the widget's value are unchanged (904 FR-5).

**FR-6. Object names.**

- Each widget value gets a *value prefix* under the destination:
  `<destination>/<random id>/`, as 904 gives it a value root.
- Each file is stored at `<value prefix><name>`, with `name` sanitized as
  904 FR-11 sanitizes path components; a directory upload keeps its
  structure; two files of the same sanitized name become `data.csv` and
  `data (2).csv`.
- An object is never overwritten: it is written with "if not exists" where
  the store supports it, and the random id makes a clash unlikely where it
  does not.

**FR-7. Receiving the upload.**

- **Streaming to the store.** In a session whose runs have shown exactly
  one storage `destination` so far, the upload endpoint writes each file to
  that destination as it arrives, in parts of
  `blitnoi.storage.uploadChunkSize` megabytes, with at most
  `blitnoi.storage.uploadConcurrency` parts in flight. The memory an upload
  takes is bounded by their product, whatever its size.
- **Staging.** Otherwise the endpoint does not know which widget, and so
  which destination, a file is for (§2.4). The file is then spooled to the
  local disk as 904 FR-13 spools it, and copied to the destination the first
  time a widget with that destination returns it; the run waits for the
  copy, and the local file is deleted once it is done.
- The size limits (`server.maxUploadSize`) are enforced while streaming,
  and an upload over the limit stops at once.
- An upload is committed only once it is complete: an upload that is
  cancelled, cut off or refused leaves no object, and its multipart upload
  is aborted.
- A failure of the store answers the upload with HTTP 502, logs one warning
  naming the store without credentials, and leaves no object. The
  unchanged frontend shows its generic error on the file row.

**FR-8. Lifetime.** Stored files are the app's data, not the session's:

| Event | What happens |
|---|---|
| The user removes the file (×), or a new file replaces it in single-file mode | The object is deleted, when `blitnoi.storage.deleteOnRemove` is `true` (the default). |
| `clear_on_submit`, a widget that is no longer shown, the end of the session, a server restart | Nothing: the object stays. |

- A later run returns the same objects while they stay in the widget's
  value. Blitnoï never recreates an object the script deleted.
- Removing stale objects (abandoned forms, orphaned multipart uploads) is
  the store's lifecycle rules' job (D-4).

### 4.3 Serving stored objects

**FR-9. Accepted where files are.** `st.download_button(data=...)`,
`st.image`, `st.audio`, `st.video` and `st.pdf` accept a
`StoredUploadedFile` or a `StoredObject`, as they accept a
`DiskUploadedFile` (904 FR-4). A download's default file name is the
object's base name.

**FR-10. `StoredObject`.** `bn.ext.storage.file(url)` (or
`connection.file(path)`) is a reference to an object: `url`, `key`, and a
lazy `stat()`. Creating it makes no request; the object is read only when
it is served or read.

**FR-11. Served by ranges.** By default, Blitnoï serves a stored object at
its usual `/media` URL, reading it from the store by ranges as the browser
asks: range requests work (video seeking), and no object is held whole in
memory. The media entry keeps the object's reference, size and ETag, and
goes away when the page no longer shows it, as media files do.

**FR-12. Presigned downloads.** With `blitnoi.storage.presignDownloads =
true`, the download buttons and media elements of stored objects get a
presigned GET URL instead, valid `blitnoi.storage.presignExpiry` seconds,
signed again at each run. The browser then fetches the object from the
store, and the server carries none of it. The documentation states the
costs (D-3):

- the download button fetches its URL once when it renders
  (`checkSourceUrlResponse`, §2.4): the bucket needs a CORS rule that
  allows `GET` from the app's origin, or the browser logs an error (the
  download itself works), and the object is transferred once more per
  render;
- the URL is a bearer token until it expires: whoever has it can read the
  object;
- signing needs signing credentials: S3 keys or roles, a service account
  key for Google Cloud Storage, a SAS token for Azure. For a store that
  cannot sign (and for `file://` and `memory://`), Blitnoï serves the object
  itself (FR-11) and logs once at debug level.

### 4.4 Exports and outputs

**FR-13. Writing.** `bn.ext.storage.write(url, data)` and
`connection.write(path, data)` (FR-3) write any output the script makes,
streaming from files and file objects.

**FR-14. Exports.** `blitnoi export` and `AppTest.export()` (611) take a
location as their output:

```bash
blitnoi export kpi.py --query-string "week=2026-W37" -o s3://acme-reports/kpi/2026-W37.zip
blitnoi export kpi.py -o gs://acme-reports/kpi/latest/          # the site format, as objects
```

- `zip` and `html` write one object; `site` writes its files under the
  prefix.
- An existing object, or a non-empty prefix, is replaced only with
  `--force`, as an existing path is (611).
- Credentials come from the environment (FR-2). `AppTest.export()` also
  takes a `StorageLocation`.
- `bn.ext.export.snapshot()` is unchanged; its documentation shows how to
  write the snapshot with `bn.ext.storage.write`.

### 4.5 Configuration

**FR-15.** The new options are in a `[blitnoi.storage]` table (K-1), set
like Streamlit's options (K-3). None is sensitive, and none is scriptable:
`st.set_option` refuses them (K-4).

| Option | Environment variable | Type | Default | Meaning |
|---|---|---|---|---|
| `blitnoi.storage.uploadChunkSize` | `STREAMLIT_BLITNOI_STORAGE_UPLOAD_CHUNK_SIZE` | `int`, MB | `8` | Size of each part of a streamed upload (at least 5, S3's minimum). |
| `blitnoi.storage.uploadConcurrency` | `STREAMLIT_BLITNOI_STORAGE_UPLOAD_CONCURRENCY` | `int` | `2` | Parts of one upload in flight at once. |
| `blitnoi.storage.deleteOnRemove` | `STREAMLIT_BLITNOI_STORAGE_DELETE_ON_REMOVE` | `bool` | `true` | Whether removing a file from the widget deletes its object (FR-8). |
| `blitnoi.storage.presignDownloads` | `STREAMLIT_BLITNOI_STORAGE_PRESIGN_DOWNLOADS` | `bool` | `false` | Serve stored objects through presigned URLs (FR-12). |
| `blitnoi.storage.presignExpiry` | `STREAMLIT_BLITNOI_STORAGE_PRESIGN_EXPIRY` | `int`, seconds | `3600` | Validity of presigned URLs. |
| `blitnoi.storage.timeout` | `STREAMLIT_BLITNOI_STORAGE_TIMEOUT` | `float`, seconds | `30.0` | Time limit for each request to a store, not for a whole transfer. |

### 4.6 Security

**FR-16.**

- Blitnoï never makes an object public: it sets no ACL, and a presigned URL
  is the only way it gives a browser direct access (FR-12).
- Keys, bucket names and endpoints appear in protobufs only in presigned
  URLs, and only in the presigned mode. Otherwise the browser sees `/media`
  URLs, as today.
- Names from the client are sanitized before they become keys (FR-6), and
  a key always stays under its value prefix.
- A `file://` location is checked like 904's directory: the path must
  exist, objects are created with mode `0600` without following symbolic
  links, and keys cannot escape it.
- The least privilege a destination needs (write, read, delete and
  multipart on its prefix) is documented for each store (D-2).

### 4.7 Validation and errors

**FR-17.** Invalid use raises `StreamlitAPIException` with a stable
`error_id` (A-9); failures of the store in the script raise
`bn.ext.storage.StorageError`, a subclass of `OSError`, so that existing
handlers of I/O errors catch it.

| Condition | Message | `error_id` |
|---|---|---|
| Unknown scheme | ``Unsupported storage location "<url>": expected s3://, gs://, azblob://, file:// or memory://.`` | `storage-location-invalid` |
| Unknown query parameter | ``Unsupported parameter "<name>" in storage location "<url>".`` | `storage-location-invalid` |
| `file://` directory missing | ``The directory of storage location "<url>" does not exist.`` | `storage-location-invalid` |
| Invalid `destination` value | ``destination must be "memory", "disk", a storage location or a StorageConnection, not <value>.`` | `storage-destination-invalid` |
| `on_disk=True` with another destination | ``on_disk=True and destination=<value> cannot be used together: use destination="disk".`` | `storage-destination-conflict` |
| Export output exists | ``<url> already exists: pass --force to replace it.`` | (the command exits with status 2, as 611 says) |
| Store refuses or fails (in the script) | ``<operation> <url> failed: <reason>.`` | `StorageError` |
| Presign on a store that cannot sign (`url()`) | ``<url> cannot be presigned: <reason>.`` | `StorageError` |

### 4.8 Interaction with existing behavior

**FR-18.**

- **Forms and `clear_on_submit`**: unchanged, and objects stay (FR-8).
- **`st.cache_data`** hashes a `StoredUploadedFile` or a `StoredObject` by
  its URL and ETag, without reading it.
- **`AppTest`**: `at.file_uploader[0].upload(...)` on a widget with a
  destination writes to that store; test suites use `memory://`. Stored
  objects appear in the element tree with their `url`.
- **Pickling**: `StoredUploadedFile` and `StoredObject` pickle as their
  reference (URL, key, size, ETag), never with credentials; a connection's
  objects need the connection again when read in another process.
- **Metrics**: `/_stcore/metrics` counts the bytes of uploads in flight to
  stores apart from `UploadedFileManager`, and the requests to stores by
  result, as 5849 FR-25 does for the cache.

---

## 5. Compatibility requirements

- **C-1. Inert until used** (P-2). Without `destination`, `bn.ext.storage`
  and `blitnoi.storage.*` options, the protobufs, `index.html`, uploads,
  media and logs are those of today. OpenDAL is not even called.
- **C-2. `on_disk` and `destination="disk"`** are the same. `on_disk`
  stays, as 904 defined it; the documentation leads with `destination`,
  the maintainers' name (A-4).
- **C-3. Portability** (A-7). On Streamlit 1.63, `destination` raises
  `TypeError` and `bn.ext.storage` raises `AttributeError`. A script meant
  for both tests `hasattr(st, "ext")`.
- **C-4. Convergence** (A-5). If Streamlit ships `destination`, Blitnoï
  takes its values and meaning at the baseline upgrade, keeping storage
  locations as its own extension if Streamlit's values differ. If
  Streamlit ships PR #14902's `uploaded_file_manager` or
  `media_file_storage`, Blitnoï accepts them on `st.App` with Streamlit's
  meaning.
- **C-5. Frontend: Tier 0.** Upload URLs and download URLs are the
  server's to give (§2.4). Nothing is added to the page, no component is
  shipped, no chunk is patched.
- **C-6. Sticky sessions stay required** (§3): the upload request must
  reach the replica that holds the session. Stored files, once written,
  are readable from any replica.

---

## 6. Documentation requirements

- **D-1.** A "Files in object storage" section of `docs/extensions.md`:
  `destination`, `StorageConnection` and its secrets, stored objects in
  downloads and media, exports, the options of FR-15, and the portability
  pattern.
- **D-2.** For each store: the location forms, where credentials come from,
  a MinIO example, and the least-privilege policy of a destination prefix.
- **D-3.** Presigned downloads: the CORS rule, the extra transfer on
  render, the expiry, and what signing needs on each store (FR-12).
- **D-4.** Lifecycle rules: deleting objects under an upload prefix after
  a delay, and aborting incomplete multipart uploads.
- **D-5.** Large uploads behind proxies, from 904's guide, with the parts
  of FR-7 and the store's own limits (S3: 10,000 parts of at most 5 GB).
- **D-6.** Moving from `FilesConnection`: the matching methods (FR-3) and
  what differs.

---

## 7. Delivery (non-normative)

### 7.1 Constraints of the unchanged frontend

Verified in the pinned bundle (`frontend/build`, Streamlit 1.63.0):

- **One multipart `PUT` per file** (`uploadFileUploaderFile`), with no
  chunking, no resume and no checksum. A presigned `PUT` to a bucket would
  store the multipart envelope with the file (§3).
- **No widget in `FileURLsRequest`** (`request_id`, `file_names`,
  `session_id`). Hence FR-7's two paths: streaming when the session has
  one destination, staging otherwise.
- **Upload URLs and download URLs are used as given** when they are not the
  server's own prefixes (`buildFileUploadURL`, `buildDownloadUrl`). A
  presigned URL can go into a download button's `url` as it is.
- **The download button fetches its URL on render**
  (`checkSourceUrlResponse`): the reason for FR-12's CORS rule and its extra
  transfer.

### 7.2 Apache OpenDAL

From 5849's probe (H8, H9, Appendix A), with OpenDAL 0.59.1:

- The dependency, pinned exactly:
  `opendal = { version = "=0.59.1", default-features = false, features = ["executors-tokio", "http-transport-reqwest-rustls-no-provider", "layers-retry", "layers-timeout", "services-fs", "services-memory", "services-s3", "services-gcs", "services-azblob"] }`.
  Blitnoï installs `ring` as rustls's default provider at startup.
- Streaming writes: `writer_with(path).chunk(n).concurrent(k)`, then one
  `write` per piece received and `close()` (or `abort()`); S3 and Google
  Cloud Storage parts are at least 5 MiB.
- Ranged reads for FR-5 and FR-11; `write_with_if_not_exists` for FR-6 on
  S3, Google Cloud Storage, Azure and the local store.
- Presigning (FR-12): S3 (SigV4), Google Cloud Storage (a service account
  key), Azure (with a SAS token only).
- About 10 MB more in the extension, and the `rsa` advisory
  RUSTSEC-2023-0071 through the Google Cloud Storage and Azure signers
  (5849, Q14).

### 7.3 Server side

- A media entry that refers to an object (location, key, size, ETag),
  served by ranged reads (FR-11), next to today's in-memory `Bytes`.
- The upload endpoint's writer: 904's spooling writer, or an OpenDAL writer
  when the session has one destination (FR-7).
- The copy from staging to the store, off the interpreter lock, when a
  widget first returns a staged file.
- Python: `blitnoi.ext.storage` and `StoredUploadedFile` over native
  functions, waiting on the runtime from script threads (5849, H9).

### 7.4 Suggested delivery order

1. **Storage layer and `bn.ext.storage`** (FR-1 to FR-3, FR-13), with
   `memory://`, `file://` and `s3://`, tested against MinIO.
2. **Stored objects served by ranges** (FR-9 to FR-11), which also lets
   904's `DiskUploadedFile` be served from its file instead of from memory.
3. **`destination` on `st.file_uploader`** (FR-4 to FR-8), staging first,
   then streaming when the session has one destination.
4. **Exports to a store** (FR-14).
5. **Presigned downloads** (FR-12), Google Cloud Storage and Azure, and the
   documentation (§6).

---

## 8. Acceptance criteria

- **AC-1. Inert.** With none of the extension used, the parity tests and
  `compat/run_e2e.py` give the same results, and no request reaches a store.
- **AC-2. A large upload.** A 5 GB file uploaded to `destination="s3://…"`
  on MinIO arrives byte for byte, while the server's memory grows by less
  than 64 MB, in streaming mode and in staging mode.
- **AC-3. After a restart.** After the server restarts, the object is still
  in the bucket, and `bn.ext.storage.read` returns it.
- **AC-4. Removal.** × deletes the object with `deleteOnRemove = true`, and
  keeps it with `false`; `clear_on_submit` keeps it.
- **AC-5. Cancelled upload.** An upload cancelled at 50 % leaves no object
  and no incomplete multipart upload.
- **AC-6. Download by ranges.** A 2 GB object given to
  `st.download_button` downloads whole, and the server's memory grows by
  less than 64 MB.
- **AC-7. Video.** A stored MP4 in `st.video` plays, and seeking issues
  range requests that the store answers.
- **AC-8. Presigned mode.** With `presignDownloads = true`, the download
  button's URL is a signed URL of the store that expires after
  `presignExpiry`; with a CORS rule, the browser logs no error; for
  `memory://`, the object is served by Blitnoï.
- **AC-9. Exports.** `blitnoi export -o s3://…/r.zip` writes one object;
  a second run fails with status 2 without `--force`.
- **AC-10. Secrets.** No key, secret, token or signed URL appears in logs,
  errors, metrics or `repr`, in any criterion above (the signed URL of
  AC-8 only in the protobuf).
- **AC-11. Errors.** Each row of FR-17 gives its message and `error_id`.
- **AC-12. `AppTest`.** An upload to a `memory://` destination appears in
  the store, and the element tree shows its `url`.
- **AC-13. `on_disk`.** `on_disk=True` and `destination="disk"` give the
  same values and files.
- **AC-14. Replicas.** An object uploaded through replica A is read by a
  script on replica B.
- **AC-15. Build.** `cargo tree -i` finds neither `aws-lc-sys`,
  `openssl-sys` nor `native-tls`.

---

## 9. Open questions

- **Q1. `destination` and `on_disk`.** Keep both, as FR-4 and C-2 say, or
  deprecate `on_disk` now?
  - **Recommendation:** keep both until Streamlit decides; deprecate
    `on_disk` with a warning if Streamlit ships `destination`.
- **Q2. Removal deletes the object?** Removing a file is the user's intent,
  but an app may have used the object already (FR-8).
  - **Recommendation:** delete by default, with `deleteOnRemove` to keep.
- **Q3. Staging or refusing.** When a session shows several destinations,
  staging costs local disk space and a second transfer (FR-7).
  - **Recommendation:** stage, and document that one destination per
    session streams directly.
- **Q4. Uploads straight to the bucket.** A Tier 3 patch could send the file
  as a raw `PUT` to a presigned URL, and the server would learn of it from a
  notification: no server bandwidth at all.
  - **Recommendation:** later, if an operator's bandwidth demands it. It
    touches the upload path of the bundle, re-ported at every upgrade.
- **Q5. Presigned downloads by default?**
  - **Recommendation:** no (FR-12): they need a CORS rule and a signer, and
    they cost a transfer per render.
- **Q6. A local cache of stored objects**, to give `StoredUploadedFile` an
  `os.PathLike` path on demand?
  - **Recommendation:** not now; `destination="disk"` covers the need for a
    path.
- **Q7. How close to `FilesConnection`?** Its `read` returns DataFrames for
  several formats and exposes an fsspec filesystem (`conn.fs`).
  - **Recommendation:** the same `read`, `open` and `input_format` names
    (FR-3), no fsspec object.
- **Q8. The `rsa` advisory** through the Google Cloud Storage and Azure
  signers (§7.2).
  - **Recommendation:** ship S3 first; add Google Cloud Storage and Azure
    once `cargo audit` is clean or the advisory is judged not to apply to
    signing.

---

## Appendix A. Evidence

- streamlit/streamlit, counted on 2026-09-14:
  - #10827, jrieke, 2025-03-18, open, 21 👍, 2 comments: the body quoted in
    §2.1, with `destination="memory"|"disk"|"s3"` and `st.connection`;
  - #10828, jrieke, 2025-03-18, open, 10 👍, 5 comments;
  - #904, 2020-01-01, open, 189 👍, 89 comments; jrieke, 2023-03-04;
  - #9218, 2024-08-06, open, 24 👍, 16 comments; kajarenc's answer;
  - #8983, 2024-06-26, closed, 42 👍; #5938, 2023-01-11, closed, 17 👍;
    #6999, 2023-07-12, open, 11 👍; #12692 and #12607, closed;
  - #5053, 2022-07-28, closed, 171 👍, answered in 1.52; #13337, #10863,
    #16378, open;
  - PR #14902, 2026-04-23, open.
- discuss.streamlit.io: "Bypassing the 200MB size limit" (14,730 views),
  "Big datasets (tens of GB)" (2026, 271 views), "Download button without
  storing data in memory" (1,988 views), "Uploading images to GCS using
  FilesConnection" (2025), "Read png from s3" (1,342 views).
- streamlit/files-connection: 0.1.0 on PyPI (2023-09-26) only, last push
  2024-06-28; issues #6 and #12 open, PR #13 open since 2024-06-28.
- The pinned bundle, `frontend/build/static/js-*/index.*.js`:
  `uploadFileUploaderFile`, `buildFileUploadURL`, `buildDownloadUrl`,
  `checkSourceUrlResponse`; `DownloadButton.*.js`: `requestDeferredFile`
  and the `<a>` click.
- `crates/blitnoi-proto/proto/streamlit/proto/Common.proto`, lines 56-72:
  `FileURLsRequest`, `FileURLs`, `FileURLsResponse`.
- Blitnoï: `crates/blitnoi-server/src/media.rs` (`MediaFile.content: Bytes`),
  `crates/blitnoi-server/src/uploads.rs` (904's spooling),
  `python/blitnoi/_media.py` (a `DiskUploadedFile` becomes a path, read to
  be served), `python/blitnoi/connections/base_connection.py`,
  `python/blitnoi/_connection_factory.py` (first-party types `sql` and
  `snowflake`).
- Apache OpenDAL 0.59.1: 5849, Appendix A.

## Appendix B. Glossary

- **Location:** a URL naming a store, a bucket and a prefix (FR-1).
- **Destination:** where `st.file_uploader` puts the files it receives.
- **Value prefix:** the prefix under the destination that holds one
  widget value's files (FR-6).
- **Staging:** receiving a file on the local disk first, then copying it to
  its destination (FR-7).
- **Presigned URL:** a URL the store signed, which gives its bearer access
  to one object until it expires.
- **Multipart upload:** an upload in parts, which the store assembles once
  it is completed, or discards when it is aborted.
