# Functional specification: uploaded files on disk, with a path

| | |
|---|---|
| Source request | [streamlit/streamlit#904](https://github.com/streamlit/streamlit/issues/904), "Let file_uploader return path, instead of reading the file in" |
| Related requests | [#1019](https://github.com/streamlit/streamlit/issues/1019) (directory chooser; closed when directory upload shipped in Streamlit 1.49) |
| Status | Delivered on 2026-09-14 ([Extensions](../extensions/uploads-on-disk.md)) |
| Date | 2026-09-12 |
| Baseline | Streamlit 1.68.0 (Python API, protobufs and frontend bundle as pinned in `frontend/SOURCE`) |
| Written against | Streamlit 1.63.0, where the behavior this document reports and the evidence in it were checked |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |

---

## 1. Summary

App developers need two things from `st.file_uploader` that Streamlit 1.63
does not give:

- **A real file path** to the uploaded content, because many libraries and
  tools accept only a path (document loaders, 3D and GIS readers, vision
  models, COM objects, command-line tools).
- **Large uploads without holding them in memory.** Today every uploaded
  file sits whole in server memory for the life of the session, and every
  script run gets it again as an in-memory `BytesIO`.

Today developers copy the bytes into a `tempfile` by hand. This makes a
second copy, is easy to get wrong (a missing `flush()`), and leaves cleanup
to them.

The literal ask ("return the path of the file on the user's computer") cannot
be met by any web app: browsers do not reveal local paths. The need behind it
can be met. Blitnoï adds one keyword-only parameter, `on_disk=True`:

- The server writes the upload to a private directory as it arrives, never
  holding it whole in memory.
- The widget returns a `DiskUploadedFile` instead of an in-memory
  `UploadedFile`. It reads from the file instead of holding the bytes, and
  is not an `io.BytesIO`. It keeps the same
  `name`, `type`, `size` and `file_id`, adds a `path`, and works as an
  `os.PathLike` and as a read-only binary file.
- Blitnoï deletes the file when the user removes it, when the session ends,
  and when the server stops.

A script that does not use the parameter behaves exactly as on Streamlit,
and Blitnoï writes nothing to disk for it. Spooling the uploads of such
scripts to disk is an ambient extension, off by default (C-3).

---

## 2. Understanding the need

### 2.1 Demand signals

- The request is one of the oldest open enhancements of Streamlit, opened
  on 2020-01-01. As of 2026-09-12 it has 201 reactions on the opening post
  (189 👍, 7 ❤️, 4 😄, 1 👎) and 89 comments. It carries the label
  `status:likely`.
- The author (eliska-chalupova) expects files "up to GBs", so "reading them
  directly into memory is not acceptable". She proposes a separate
  `file_picker` widget or an `upload=False` option returning an absolute
  path. She also wants the file's name and suffix, and, later, URLs.
- The most endorsed comment (31 👍, bvandijkman, 2020-01-23) wants to select
  a *folder* whose files are used together. That is the need of #1019, which
  had 191 reactions.
- **Libraries that only take paths** are the most common reason given:
  - haystack (jonas-nothnagel, 2022-07-15);
  - PyVista's `get_reader` (johannes-mueller, 2022-07-22);
  - an unnamed "third-party reader" (cuteufo, 2020-06-23);
  - a COM object (ingebert, 2020-10-10);
  - YOLOv8 (Livings5858, 2024-10-28);
  - a GCP upload client (Dataggredate, 2020-07-17);
  - "non file-like" readers used to build dataframes (HeWhoHeWho,
    2025-12-08, the latest comment).
- **Large files and memory:**
  - jhouma (2020-03-11) says files are "typically big and hence not
    reasonable to upload".
  - bhclowers (2020-10-12) wants to handle files larger than 200 MB without
    a full upload into memory.
- **The workaround and its costs:**
  - jonas-nothnagel published the `tempfile.NamedTemporaryFile` workaround.
    sfc-gh-kbregula (2022-08-08) corrected it: without `flush()`, another
    program reads an empty file.
  - chrisrodrigue (2024-10-28): the workaround "is pretty inefficient and
    makes an unnecessary copy of the data, just to get a filepath".
- **What maintainers said:**
  - A Streamlit PM (asaini, 2021-05-18, 15 reactions) said it was "on our
    roadmap".
  - jrieke (2023-03-04) split the thread into three use cases:
    1. Upload the file, save it to a temporary file on the server, and
       return its path: "something we can probably fix relatively easily".
    2. Pick a file on the client without uploading it: "quite hard to do
       due to security restrictions of the browser".
    3. Pick a file on the server: not wanted natively, "due to security
       concerns (such as stealing the content of the `secrets.toml`
       file)".
  - fredzannarbor answered "#1 is all I need" (5 👍).
  - jrieke (2025-05-08) pointed server-side pickers to custom components
    (`streamlit-file-browser`, `streamlit-tree-select`).
  - In #1019, jrieke (2025-08-06) confirmed that selecting paths on the
    server, or on the client without uploading, will not be built. Uploading
    whole directories shipped in 1.49 as
    `accept_multiple_files="directory"`.
  - As of 2026-09-12, use case 1 has not shipped.
- **Dissent and frustration:**
  - asehmi (2024-10-28; 3 👎, 1 👍) argues that a client path "will not make
    any sense on the server if it's running remotely".
  - chrisrodrigue replies that he uses Streamlit only locally, as a GUI.
  - A contributor who tried to implement it (tomertoor, 2022-10-29 to
    2023-02-07) concluded that browsers do not expose file paths.
  - SBS-EREHM (2024-06-16, 9 👍) says the delay "leaves a bad taste" about
    committing to Streamlit.
  - A maintainer deleted an abusive comment (2025-08-29).

### 2.2 Who needs it

| Persona | Need |
|---|---|
| **App developer integrating path-based tools** (RAG and document pipelines, GIS, 3D, computer vision, audio and video with ffmpeg, Office automation) | Hand an uploaded file to a function or a subprocess that takes a path, with the file's original name and extension, without copying it by hand. |
| **App developer handling large files** (video, microscopy, genomics, CAD, database dumps; hundreds of MB to several GB) | Accept the file without the server or the script holding it in memory, and read it in a streaming way. |
| **Developer using Streamlit as a local desktop GUI** | Work on a local file. Uploading gives a copy of it, not its original location; §2.3 R1 explains why the location itself cannot be had. |
| **Operator of a deployed app** | Bounded memory per session, predictable disk use and cleanup, and no new way for viewers to reach server files. |
| **End user** | The same uploader, drop zone and progress bar as today. |

### 2.3 Needs derived from the discussion

- **N1. A filesystem path to the uploaded content.**
  - Any library or subprocess can open it.
  - It exists for as long as the script can see the file.
  - Its base name and extension are those of the uploaded file, because
    many readers choose a format by extension (`.shp`, `.dcm`, `.docx`,
    `.mp4`).
- **N2. Bounded memory for large files.**
  - The server does not hold the upload whole in memory, while receiving it
    or afterwards.
  - The script does not get the content as bytes unless it reads them.
- **N3. The metadata is kept:** the original name (for directory uploads,
  the path inside the directory), the MIME type the browser reported, and
  the size. The opening post asks for "path, name, suffix etc.".
- **N4. Files that belong together sit together.**
  - Some formats span several sibling files, for example a shapefile's
    `.shp`, `.shx` and `.dbf`, a DICOM series, or a partitioned Parquet
    dataset.
  - When several files or a directory are uploaded together, their paths
    must share one directory, with the directory structure kept.
  - This is derived from the folder use case (bvandijkman, #1019).
- **N5. A predictable lifetime and automatic cleanup.**
  - Developers must know how long the path stays valid.
  - They must not have to delete files themselves.
  - They can copy a file to keep it.
- **N6. Safety.**
  - Names chosen by the client never escape the upload directory.
  - Files are private to the server's user.
  - Server paths are never shown to viewers.
  - Viewers get no new access to server files.
- **N7. It works in deployed apps, not only locally**, with the unchanged
  uploader UI.

Interpretations **rejected**, and why:

- **R1. Returning the user's local path without uploading** (use case 2;
  the author's `upload=False` and `file_picker`; `st.file_browser` from
  chrisrodrigue).
  - Browsers expose only a file's name, and `webkitRelativePath` inside a
    chosen directory. The File System Access API gives handles, not paths.
    Streamlit's dropzone runs with `useFsAccessApi: false`.
  - Even if a path were known, it would name a file on another machine
    whenever the server is remote (asehmi's objection).
  - For a local app, the upload is a local copy. It costs time and disk
    space, but it works.
- **R2. A picker for files on the server** (use case 3; shinyFiles for R,
  cited by vnijs).
  - It opens server files to viewers, which the maintainers refuse for good
    reason (`secrets.toml`).
  - Custom components already do it for those who accept the risk.
  - It is a different feature, and out of scope here (§9, Q8).
- **R3. Native OS dialogs with tkinter or wxPython** (the #1019 workarounds).
  They open on the server's display, and they fail on macOS outside the main
  thread.
- **R4. Returning a bare `str` or `pathlib.Path`.** It would lose `type`,
  `file_id` and the widget's value semantics. The returned object implements
  `os.PathLike` instead, and anything that takes a path takes it (FR-4).
- **R5. Switching every uploader to paths with a global option.** Scripts
  written for Streamlit call `BytesIO` methods (`getvalue()`, `getbuffer()`)
  and check `isinstance(f, io.BytesIO)`. A global switch would change what
  valid Streamlit scripts do. The behaviour must be opted into per call.
- **R6. Upload from a URL** (the author's "maybe in the future"). This is a
  separate request, and a non-goal.

### 2.4 What Streamlit 1.63 does today

Verified in the installed sources (`streamlit/elements/widgets/file_uploader.py`,
`runtime/uploaded_file_manager.py`, `runtime/memory_uploaded_file_manager.py`,
`web/server/starlette/starlette_routes.py`), the frontend bundle Blitnoï
serves, and the vendored protobufs:

| Step | Streamlit 1.63 | Blitnoï today |
|---|---|---|
| Size check in the browser | react-dropzone rejects files larger than `FileUploader.max_upload_size_mb` (an `int32`, in MB) with "File must be *N* MB or smaller." | Same bundle. |
| Upload URLs | The browser sends `BackMsg.file_urls_request` with `request_id`, `file_names` and `session_id`. The server answers `ForwardMsg.file_urls_response` with one `FileURLs` (`file_id`, `upload_url`, `delete_url`) per name. The `file_id` is a random UUID, and the request **does not say which widget** the files are for. | Same, in `session.rs`. |
| Transfer | One HTTP `PUT` per file to `/_stcore/upload_file/<session>/<file_id>`: a `multipart/form-data` body with one part, whose filename is `webkitRelativePath` or `name`. It is sent with axios, with a progress bar, can be cancelled, and carries the XSRF header. There is no chunking, no resume and no checksum. | Same endpoint, in `crates/blitnoi-server/src/uploads.rs`. |
| Server-side size limits | Rejected early from `Content-Length`, and capped while streaming at `server.maxUploadSize` + 1 MB. The exact size is checked after parsing. Only the **global** option is enforced: a widget's larger `max_upload_size` passes the browser check but gets HTTP 413 from the server. | Same limits (`DefaultBodyLimit`, `Content-Length` check, final check). |
| Buffering | Starlette's multipart parser spools each file part over 1 MB to a temporary file on disk while parsing. `upload.read()` then reads the whole file into memory. | `field.bytes()` buffers the whole file in memory. Nothing touches the disk. |
| Storage | `UploadedFileRec(file_id, name, type, data: bytes)`, in memory, per session. | `Bytes`, in memory, in a process-wide map keyed by session. |
| Value in the script | For each file ID in the widget state, an `UploadedFile(io.BytesIO)` over the stored bytes, rebuilt on every run, with `name`, `type`, `size`, `file_id`. For directory uploads, `name` holds the relative path, "not sanitized". | The same class. Each run **copies** the bytes into a Python `bytes` (`PyBytes::new` in `crates/blitnoi-py/src/media.rs`), so a 1 GB file takes about 2 GB while a script runs. |
| Lifetime | Removed when the browser deletes it (the user clicks ×, or a new file replaces it in single-file mode) or when the session ends. A widget that is no longer shown does not free its files. | Same (`remove_session_files` when the session's run loop ends). |
| Caching | `st.cache_data` hashes an `UploadedFile` by name, position and **whole content**. | Same hashing. |
| Paths | None. No uploaded file is ever on disk once the request ends. | None. |

---

## 3. Goals and non-goals

### Goals

- **G1.** Give scripts a filesystem path to each uploaded file, with the
  original base name and extension, by opting in on `st.file_uploader`.
- **G2.** Keep server memory bounded, whatever the size of an upload, for
  opted-in widgets. Let operators who accept the differences listed in C-3
  extend this to every widget by configuration.
- **G3.** Keep the files of one upload together, with the directory structure
  kept.
- **G4.** Define the lifetime of files and clean them up automatically.
- **G5.** Introduce no way for viewers to read or name server files.
- **G6.** Keep every valid Streamlit 1.63 script behaving and rendering exactly
  as on Streamlit.

### Non-goals

- Local paths on the viewer's computer, or selection without upload (R1).
- A file or directory picker for the server's filesystem (R2).
- Resumable, chunked or parallel uploads. They need a frontend change (§7).
- Upload from a URL (R6).
- Keeping files beyond the session. Developers copy what they need to keep.
- `st.chat_input`, `st.camera_input` and `st.audio_input`. See §9, Q3.
- Changing how other commands load a file they are given. For example,
  `st.video(f)` still loads the video into memory to serve it.

---

## 4. Functional requirements

### 4.1 API surface

**FR-1.** `st.file_uploader` accepts a new **keyword-only** parameter,
`on_disk: bool = False` (policy A-1). It comes after all existing
parameters, and its default reproduces Streamlit exactly. It is
available wherever `file_uploader` is: `st.*`, containers, forms,
fragments, dialogs and the sidebar.

```python
import blitnoi as bn
import pyvista as pv

mesh = bn.file_uploader("Mesh", type=["vtk", "stl", "ply"], on_disk=True)
if mesh is not None:
    bn.write(f"{mesh.name}: {mesh.size / 1e6:.1f} MB")
    grid = pv.read(mesh.path)  # a pathlib.Path, suffix kept

videos = bn.file_uploader(
    "Videos",
    type="mp4",
    accept_multiple_files=True,
    max_upload_size=4096,
    on_disk=True,
)
for video in videos:
    subprocess.run(["ffprobe", video], check=True)  # os.PathLike

shapefile = bn.file_uploader(
    "Shapefile folder",
    accept_multiple_files="directory",
    on_disk=True,
)
shp = next((f for f in shapefile if f.path.suffix == ".shp"), None)
if shp:
    gdf = geopandas.read_file(shp.path)  # .shx and .dbf sit next to it
```

**FR-2. The returned type.** With `on_disk=True`, the widget returns
`DiskUploadedFile` objects wherever it would return `UploadedFile` objects.
- `DiskUploadedFile` is its own class, a read-only `io.BufferedIOBase`. It
  subclasses neither `UploadedFile` nor `io.BytesIO`, so
  `isinstance(f, UploadedFile)` and `isinstance(f, io.BytesIO)` are false.
  The policy leaves this choice to the specification (A-3). It follows from
  N2:
  - An `io.BytesIO` holds its whole content in memory, and Streamlit's
    `UploadedFile` is one. Claiming to be one while holding nothing would
    send code that checks for `io.BytesIO` down paths (`getbuffer()`, direct
    buffer access) that must load the whole file to work.
  - A subclass with an empty buffer would also make every `io.BytesIO`
    method it failed to override act silently on no data.
  - Code that only reads keeps working through the stream interface (FR-3)
    and `os.PathLike` (FR-4). Code that needs an `UploadedFile` is the code
    that should not get a multi-gigabyte file, and it opts out by not
    passing `on_disk`.
- The class is importable from `blitnoi.ext.typing` (`bn.ext.typing` with
  `import blitnoi as bn`), because new modules and names live under
  `blitnoi.ext` (policy A-2).
- `blitnoi.typing`, the counterpart of `streamlit.typing`, mirrors
  Streamlit's module and never gains `DiskUploadedFile`. Blitnoï has no such
  module yet; this feature adds it with `UploadedFile`.

| Member | Type | Meaning |
|---|---|---|
| `name` | `str` | As `UploadedFile.name`: the name the browser sent. For directory uploads, the path inside the selected directory, including the directory name. It is not sanitized: display it, but do not build paths from it. |
| `type` | `str` | As `UploadedFile.type`. |
| `size` | `int` | The size in bytes. |
| `file_id` | `str` | As `UploadedFile.file_id`. |
| `path` | `pathlib.Path` | The absolute path of the stored file (FR-6). |
| `__fspath__()` | `str` | `str(path)`. With it, `open(f)`, `os.fspath(f)`, `Path(f)`, `subprocess.run([..., f])` and path-taking libraries (`pandas.read_csv(f)`) work. |
| `open(mode="rb", **kwargs)` | file object | `path.open(mode, **kwargs)`: a new, independent file object. |
| `__eq__`, `__hash__` | | By `file_id`, as `UploadedFile`. |
| `__repr__` | `str` | `DiskUploadedFile(file_id=..., name=..., type=..., size=..., path=...)`. |

**FR-3. File-like reading.**
- A `DiskUploadedFile` is also a read-only binary stream, so that code
  written for `UploadedFile` keeps working when it only reads. It supports
  `read`, `read1`, `readinto`, `readline`, `readlines`, iteration, `seek`,
  `tell`, `readable`, `seekable`, `close`, `closed` and use as a context
  manager.
- `writable()` is `False`. `write`, `writelines` and `truncate` raise
  `io.UnsupportedOperation`.
- `getvalue()` returns the whole content as `bytes`, for parity with
  `UploadedFile`. Its docstring warns that it loads the file into memory.
- The underlying OS file is opened on the first read. It is closed by
  `close()`, when the object is garbage-collected, or when the file is
  deleted (FR-9).
- Every run returns new objects positioned at 0, as `UploadedFile` does.
- `DiskUploadedFile` is **not** an `io.BytesIO` (FR-2). It has no
  `getbuffer()`, and `write()` and `truncate()` raise
  `io.UnsupportedOperation`. The docstring and D-1 say so.

**FR-4. Anything that takes a path takes the object.** Because of
`__fspath__`, a `DiskUploadedFile` can be passed wherever a path is accepted.
Blitnoï's own commands that accept an `UploadedFile` (`st.image`, `st.audio`,
`st.video`, `st.download_button`, `st.pdf`) accept a `DiskUploadedFile`, and
read its content from the file. They recognize the class explicitly, since
it is not an `UploadedFile` (FR-2).

### 4.2 Meaning of the values

**FR-5. The same shapes as today.** With `on_disk=True`, the return value
has the same shape as without it:
- `None` or one file when `accept_multiple_files` is `False`;
- a list, possibly empty, when it is `True` or `"directory"`.

The rules are otherwise unchanged: files the server no longer has are left
out, and `type` restrictions are enforced after upload with the same errors.

**FR-6. The path.** For each returned file:
- **Absolute, and present.** `path` is absolute and names a regular file
  when the widget returns it. Its content is byte-identical to what the
  browser sent.
- **Name kept.** `path.name` is the sanitized base name of `name` (FR-11),
  so the extension is kept. For example, `"Report 2025.PDF"` is stored as
  `…/Report 2025.PDF`.
- **Unique.** Each upload gets its own path. Uploading the same file twice
  gives two paths.
- **Stable.** The path does not change across reruns while the file stays
  in the widget's value.
- **Private.** `path` is inside the upload directory (FR-10).

**FR-7. Files uploaded together sit together** (N4). All the files in one
widget's value have their paths under a common directory, the *value root*.
The value root holds only those files.
- **Directory uploads:** the relative structure of `name` is reproduced
  under the value root, each component sanitized (FR-11). For example,
  `photos/2024/a.jpg` becomes `<root>/photos/2024/a.jpg`.
- **Several files** (`accept_multiple_files=True`): the files are siblings
  directly under the value root.
  - When two files have the same sanitized name, the later one in upload
    order gets a counter before its extension: `data.csv`, `data (2).csv`.
    A file keeps its path when others are added or removed.
- **One file:** the file is alone in its value root.
- **Copies:** Blitnoï places a file in its value root with a hard link when
  the filesystem allows it, and a copy otherwise. No file is written twice
  in the common case.

**FR-8. No reading into memory.**
- With `on_disk=True`, Blitnoï never loads a file's content into Python
  memory unless the script reads it (FR-3) or calls `getvalue()`.
- On the server, an upload is written to disk as it arrives. The memory it
  takes is bounded by a fixed buffer, whatever the file's size (FR-13).

### 4.3 Lifetime

**FR-9.** A file on disk exists from the time the widget first returns it
until the first of these events:

| Event | What happens |
|---|---|
| The browser deletes the file: the user clicks ×, or, in single-file mode, a new file replaces it | The file and its value-root entry are deleted when the delete request arrives. |
| The session ends: the tab is closed, or the disconnected session expires after its grace period, as for in-memory files | The session's files are deleted. |
| The server process stops cleanly | The whole upload directory is deleted. |

- A file that is open in the script when it is deleted:
  - POSIX: the delete succeeds, and open handles keep working until they
    are closed.
  - Windows: Blitnoï retries the deletion when the session ends and at
    shutdown.
- A widget that is no longer shown keeps its files until one of these
  events happens, as in-memory files are kept today.
- Blitnoï does not recreate a file that the script deleted, moved or
  modified. A later run returns the same `path`, and reading it fails as
  the operating system decides.
- To keep a file beyond these events, the script copies it, for example with
  `shutil.copy(f.path, dest)`.

### 4.4 Storage and security

**FR-10. The upload directory.**
- The server creates one **private** directory:
  - with mode `0700` on POSIX;
  - on Windows, under the user's temporary directory, which inherits a
    per-user ACL.
- **When it is created.** The server creates it the first time a file must
  go to disk (FR-13, FR-23). It creates it at start only when
  `blitnoi.uploads.directory` or `blitnoi.uploads.spoolAllSessions` is set, so
  that a misconfiguration is reported at once. A server whose scripts never
  pass `on_disk`, and whose configuration sets no `blitnoi.uploads.*` option,
  never creates it (policy P-2).
- Its name is unpredictable. It sits under the system temporary directory,
  or under `blitnoi.uploads.directory` when that option is set (FR-22).
- Files are created with mode `0600`, exclusively, without following
  symbolic links.
- If the directory cannot be created, the server logs one warning and keeps
  every upload in memory, as today. `on_disk=True` widgets then raise
  `file-uploader-disk-unavailable` (FR-14).

**FR-11. Names from the client are sanitized** before they become path
components. `name` itself is kept unchanged (FR-2).
- **Splitting:** the name is split on both `/` and `\`.
- **Dropped components:** empty ones, `.` and `..`.
- **Cleaned characters:** NUL and control characters are removed. So are
  the characters Windows forbids (`<>:"|?*`), and trailing dots and spaces.
- **Reserved names:** Windows device names (`CON`, `NUL`, `COM1`, and so
  on) get a `_` prefix.
- **Length:** each component is limited to 255 bytes in UTF-8. The
  extension is kept when a name is cut.
- **Empty names:** an empty result becomes `upload`.
- **Containment:** the final path, once resolved, must lie inside the value
  root. Otherwise the upload is refused.

**FR-12. Paths never reach viewers.**
- No upload path appears in a protobuf, a page or an error message shown
  in the app. This holds even with `client.showErrorDetails`, because paths
  are never put in exception messages.
- The upload directory is never served over HTTP.
- The server log may contain paths.

**FR-13. Receiving uploads.** The upload endpoint keeps Streamlit's
protocol, status codes and limits (§2.4). In addition:
- **Streaming to disk.** In a *spooling session* (FR-23), a file whose size
  exceeds `blitnoi.uploads.spoolThreshold` is streamed to disk while it is
  received. In any other session, every file is kept in memory, as today.
  - It is first written to a temporary name. The upload is committed to
    the session only once the whole body has arrived and passed the size
    checks.
  - The size limits are enforced while streaming, and an upload over the
    limit stops at once.
- **Unfinished uploads.** An upload that is cancelled (the user clicks ×
  during the upload), cut off or refused leaves no file behind.
- **Disk full.** When the disk fills or a write fails, the server answers
  HTTP 507 `Insufficient Storage`, removes the partial file and logs a
  warning. The unchanged frontend shows its generic error on the file row.
- **No widget known.** The endpoint does not know which widget a file is
  for (§2.4). Its decision to store the file on disk or in memory depends
  only on the session (whether it is a spooling session), the file's size
  and the configuration, never on the `on_disk` of the target widget.

### 4.5 Validation and errors

**FR-14.**

| Condition | Exception and message | `error_id` |
|---|---|---|
| `on_disk` is not a `bool` | `StreamlitValueError`, a subclass of `StreamlitAPIException`: ``Invalid `on_disk` value. Supported values: True, False.`` | `file-uploader-invalid-on-disk` |
| `on_disk=True` and the upload directory is unavailable (FR-10), or placing a file in its value root fails | `StreamlitAPIException`: ```Uploaded files cannot be stored on disk on this server. See the server log for details.``` The log names the directory and the OS error. | `file-uploader-disk-unavailable` |

With `on_disk=True`, every existing validation of `st.file_uploader`
(`max_upload_size`, `type`, keys, `st.session_state` writes, labels) is
unchanged.

Both errors follow policy A-9: they are `StreamlitAPIException`s with a
stable kebab-case `error_id`, and their messages never suggest that
`on_disk` exists on Streamlit.

### 4.6 Interaction with existing behavior

**FR-15. Widget identity and state.**
- `on_disk` does not take part in the widget ID. The same call with and
  without it has the same ID as on Streamlit.
- Switching `on_disk` between reruns keeps the uploaded files. Only the
  type of the Python objects changes.

**FR-16. Session state, callbacks, forms, fragments.**
- `st.session_state[key]` and `on_change` callbacks see the same
  `DiskUploadedFile` objects as the return value.
- Setting the value through `st.session_state` stays forbidden, with the
  same error.
- In forms, the files become the value on submit, as today.
- Fragments and dialogs behave as today.

**FR-17. Caching.**
- `st.cache_data` and `st.cache_resource` hash a `DiskUploadedFile` by
  `name`, its position, and a **digest of its content**. The server
  computes the digest once, while it receives or stores the file.
- Hashing therefore never reads the file. Two uploads of the same content
  and name hash equally, as `UploadedFile`s do.
- The hasher has its own branch for `DiskUploadedFile`, since it is not an
  `UploadedFile` (FR-2) and must not be hashed as a generic stream, which
  would read it.

**FR-18. Pickling.**
- A `DiskUploadedFile` can be pickled. The pickle holds its metadata and
  path, not its content, nor its open OS file.
- It therefore passes `runner.enforceSerializableSessionState`.
- An unpickled object refers to the same file and lifetime (FR-9).

**FR-19. Testing.**
- In `blitnoi.testing.v1.AppTest`, the files given to an uploader with
  `on_disk=True` are written to a temporary upload directory. That
  directory is deleted when the `AppTest` object is garbage-collected, or
  at interpreter exit.
- The script sees the same `DiskUploadedFile` values as in `blitnoi run`, so
  tests exercise the real paths.

**FR-20. Metrics.** In `/_stcore/metrics`, the `UploadedFileManager` entry
counts only the bytes held in memory. Files stored on disk are reported in
a separate entry, `UploadedFileManager (disk)`, of the same family.
- The disk entry appears only once a file has been stored on disk. For a
  server whose scripts do not use the extension, the metrics are therefore
  the same as today (policy P-2).

### 4.7 Configuration

**FR-21.** The new options are in the `blitnoi.uploads` section (policy
K-1), written in `config.toml` as an `[blitnoi.uploads]` table. No option is
added to Streamlit's `server` section (K-2).
- Like Streamlit's options, they are set in `.streamlit/config.toml`, in
  environment variables derived as Streamlit derives them, or with
  `blitnoi run` flags (K-3):

  | Option | Environment variable | Flag |
  |---|---|---|
  | `blitnoi.uploads.directory` | `STREAMLIT_BLITNOI_UPLOADS_DIRECTORY` | `--blitnoi.uploads.directory` |
  | `blitnoi.uploads.spoolThreshold` | `STREAMLIT_BLITNOI_UPLOADS_SPOOL_THRESHOLD` | `--blitnoi.uploads.spoolThreshold` |
  | `blitnoi.uploads.spoolAllSessions` | `STREAMLIT_BLITNOI_UPLOADS_SPOOL_ALL_SESSIONS` | `--blitnoi.uploads.spoolAllSessions` |

- None of them is sensitive, so all can be set by a flag.
- They are read with `st.get_option`. Like `server.*` options, they are not
  scriptable: `st.set_option` refuses them with Streamlit's
  `config-option-not-scriptable` error (K-4).
- Every default reproduces Streamlit's behavior for scripts that do not
  pass `on_disk` (K-4, P-2).

**FR-22. `blitnoi.uploads.directory`** (str, default `""`). This is the
directory in which the server creates its private upload directory (FR-10).
- An empty value means the system temporary directory.
- The directory must exist and be writable. It may be shared: Blitnoï only
  ever writes inside its own private subdirectory.

**FR-23. `blitnoi.uploads.spoolThreshold`** (int, in megabytes, default
`1`). In a spooling session, files larger than this are streamed to disk as
they are received. Smaller files stay in memory until an `on_disk=True`
widget needs them on disk, and are then written once.
- **Spooling sessions.** A session is a spooling session once one of its
  script runs has called `st.file_uploader` with `on_disk=True`, or when
  `blitnoi.uploads.spoolAllSessions` is `true` (FR-25).
  - The script asks for the extension in the first case (policy P-2), so
    spooling there is not ambient.
  - A widget can only receive files once a run has shown it, so an
    `on_disk=True` widget's uploads normally arrive in a spooling session.
    A file that arrived before (for example when `on_disk` is switched on
    between reruns, FR-15) is written out when the widget first needs it.
  - A session stays a spooling session until it ends.
- `0` puts every file of a spooling session on disk.
- `-1` keeps every file in memory, as before this feature. `on_disk=True`
  still works then, but the whole file is in memory while it is received.
- Other negative values are refused at startup with ``Invalid
  `blitnoi.uploads.spoolThreshold` value: expected -1, 0 or a positive number
  of megabytes.``
- The default of 1 MB matches the size above which Streamlit's own server
  spools a file part to disk while parsing it (§2.4).
- In a spooling session, widgets without `on_disk` read spooled files back
  into the same `UploadedFile` they get today.

**FR-24. Existing limits are unchanged.**
- `server.maxUploadSize` caps every upload on the server.
- A widget's `max_upload_size` only sets the check the browser makes.
- To accept large files on one widget, the developer raises
  `server.maxUploadSize` and gives the other widgets a smaller
  `max_upload_size` (D-3).

**FR-25. `blitnoi.uploads.spoolAllSessions`** (bool, default `false`).
- When `true`, every session is a spooling session (FR-23), including the
  sessions of scripts that never pass `on_disk`. Their uploads over the
  threshold are then kept on disk for their lifetime (FR-9) instead of in
  memory.
- This is the ambient extension of policy P-3. It is off by default because
  some of the differences it makes can change what a valid Streamlit script
  does (C-3). Setting the option is how an operator accepts them.
- `false` restores Streamlit's behavior for every script that does not pass
  `on_disk`.

---

## 5. Compatibility requirements

- **C-1. Streamlit scripts are unaffected** (policy P-1, P-2). A valid
  Streamlit 1.63 script cannot pass `on_disk`. With the default
  configuration, which sets no `blitnoi.uploads.*` option:
  - the browser gets the same protobufs;
  - the upload endpoint gives the same responses (the same status codes for
    the same requests), and keeps every file in memory, as today;
  - the script gets the same `UploadedFile` values, with the same content,
    and the same errors;
  - no upload directory is created, no file is written, no log line or
    warning is added, and the metrics are unchanged (FR-10, FR-20);
  - `tests/test_streamlit_parity.py` and `compat/run_e2e.py` give the same
    results as before.
- **C-2. Signatures.**
  - The only difference from Streamlit's `file_uploader` signature is the
    keyword-only `on_disk`, added last. Positional calls keep working.
  - `tests/test_api_signatures.py` lists `on_disk` as an allowed Blitnoï
    extension, on `file_uploader` only (policy A-6). Any other difference
    fails the check.
  - The docstring marks `on_disk` and `DiskUploadedFile` as "Blitnoï
    extension" (A-6).
- **C-3. Spooling for every session is ambient, and off by default**
  (policy P-3). With `blitnoi.uploads.spoolAllSessions = true` (FR-25), the
  uploads of scripts that never pass `on_disk` go to disk too. A widget
  without `on_disk` then differs from Streamlit 1.63 as follows. These were
  checked against Streamlit's `UploadedFile(io.BytesIO)`, Starlette's
  multipart parser and Blitnoï's `_files.py`:

  | What a script could observe | Streamlit 1.63 | Blitnoï, spooling every session | Can it change a valid script's outcome? |
  |---|---|---|---|
  | Type of the value | `UploadedFile`, an `io.BytesIO` over the bytes | The same class, built from bytes read back from the file on each run | No |
  | `getvalue()`, `getbuffer()`, `read()`, `seek()`, `tell()`, iteration | `io.BytesIO` over the content, at position 0 on each run | Identical: the same `io.BytesIO` over the same bytes | No |
  | `size`, `name`, `type`, `file_id`, `==`, `hash()`, `repr()` | From the stored record | Identical | No |
  | `sys.getsizeof(f)` | `io.BytesIO.__sizeof__` of the content | Identical: the same content in the same class | No |
  | Pickling, `runner.enforceSerializableSessionState` | Pickles the content | Identical | No |
  | `st.cache_data` hashing | Name, `tell()` and `getvalue()` | Identical | No |
  | Objects kept after the session ends (globals, `st.cache_resource`) | Hold their bytes | Hold their bytes: the file is deleted, but the object was built from a copy | No |
  | Memory of the script process | The bytes are copied into Python on each run | Same during a run. The server no longer holds the upload between runs | No, except through process-memory measurements, which already differ between Blitnoï and Streamlit |
  | Timing of a run | Memory copy | Disk read, mostly served by the page cache | No: nothing guarantees a run's timing |
  | Files in the temporary directory | Parts over 1 MB are spooled to an anonymous `SpooledTemporaryFile` (unlinked at once on POSIX), closed when the request ends | A `blitnoi-uploads-*` directory, with named files kept for the file's lifetime (FR-9) | **Yes.** A script that lists, globs or cleans the temporary directory sees entries, or deletes files that later runs read back |
  | Deletion by the OS or a cleaner (`systemd-tmpfiles`, macOS periodic cleaning of `$TMPDIR`, antivirus quarantine) | Nothing on disk to lose | A later run cannot read the file back, and raises where Streamlit returns it | **Yes** |
  | Disk space | Only the in-flight request's part, while it is parsed | Every upload over the threshold, across every session, for its lifetime | **Yes.** An upload Streamlit accepts can be refused with 507 (FR-13), and the script's own writes to the temporary directory can fail with `ENOSPC`. With a RAM-backed `/tmp` (tmpfs, the default on several Linux distributions), it can also fail sooner than the same data held in memory |
  | I/O errors on read-back | Impossible: the bytes are in memory | A read error raises in the script | **Yes** |
  | Upload responses | 204, or Starlette's error on a spooling failure | 204, or 507 on a full disk | Only the error text shown on the file row |

  Four of these can change the outcome of a valid Streamlit script. So
  spooling every session is off by default, and turned on only by
  `blitnoi.uploads.spoolAllSessions`. Parity scenarios cover the rows marked
  "No" with the option on (AC-1). The README's "Things that differ" lists
  the rows marked "Yes" as the cost of the option, together with the split
  of the metric (FR-20).
- **C-4. Portability back to Streamlit.**
  - On Streamlit, a script that passes `on_disk` raises `TypeError`, and one
    that uses `bn.ext.typing` raises `AttributeError` (policy A-7).
  - Streamlit reports a `[blitnoi.uploads]` table in `config.toml` as "not a
    valid config option", as a log warning, and ignores it (K-5).
  - D-2 shows the portable pattern of A-7: pass `on_disk` only when
    `hasattr(st, "ext")`, and fall back to a `tempfile` copy otherwise.
  - This is an accepted consequence of an opt-in extension.
- **C-5. Convergence with Streamlit** (policy A-5).
  - If Streamlit ships use case 1, Blitnoï adopts its parameter name and
    semantics.
  - `on_disk` stays as an alias for at least one minor release, with a
    deprecation warning, when the semantics are compatible.
  - If Streamlit ships a parameter named `on_disk` with other semantics,
    Streamlit's meaning wins at the upgrade, and the release notes describe
    the change.
- **C-6. The frontend is unchanged.** The feature uses Streamlit's uploader
  UI and upload protocol as they are. It is a Tier 0 extension (§7).

---

## 6. Documentation requirements

- **D-1.** The docstring of `st.file_uploader` documents `on_disk`, and
  `DiskUploadedFile` has its own docstring. Both mark them as "Blitnoï
  extension" (policy A-6). Together they cover:
  - what the path is, and that it is a path **on the server**, not on the
    user's computer;
  - FR-7's layout;
  - the lifetime (FR-9), with "copy it to keep it";
  - what differs from `UploadedFile`: not an `UploadedFile` nor a
    `BytesIO`, no `getbuffer()`, writing refused, and `getvalue()` loads the
    whole file;
  - that `name` must not be used to build paths.
- **D-2.** The README's "Extensions" section (policy D-1) lists `on_disk`,
  `DiskUploadedFile` and the `blitnoi.uploads.*` options, as a Tier 0
  extension, with its status. It explains C-3, C-4 and K-5, with the
  portable pattern of A-7:

  ```python
  import tempfile, pathlib
  import blitnoi as st  # or: import streamlit as st

  if hasattr(st, "ext"):
      f = st.file_uploader("Data", on_disk=True)
      path = f.path if f else None
  else:
      f = st.file_uploader("Data")
      path = None
      if f:
          tmp = tempfile.NamedTemporaryFile(
              delete=False, suffix=pathlib.Path(f.name).suffix
          )
          tmp.write(f.getbuffer())
          tmp.close()  # close() flushes
          path = pathlib.Path(tmp.name)  # the script must delete it
  ```
- **D-3.** A guide, "Handling large uploads", covers:
  - raising `server.maxUploadSize`, and using `max_upload_size` per widget;
  - what the server needs: disk space in the upload directory for the
    uploads of all concurrent sessions, a spool threshold that suits it,
    and when `blitnoi.uploads.spoolAllSessions` is worth its costs (C-3),
    including why a RAM-backed `/tmp` defeats it;
  - reverse proxies. For nginx: `client_max_body_size`,
    `proxy_request_buffering off` so that uploads stream, and a long
    enough `proxy_read_timeout`, because the frontend sends each file in
    one request;
  - that uploads cannot be resumed, so a dropped connection means
    uploading again;
  - reading large files in a streaming way (`with f.open() as fh`, and
    chunked readers).
- **D-4.** A short security note: the upload directory is private, names
  are sanitized, and paths are never shown to viewers. It also explains why
  Blitnoï offers no picker for server files or local paths, with links to
  the custom components Streamlit's maintainers point to.

---

## 7. How it can be delivered (non-normative)

This section records the constraints that shape implementation. It does not
prescribe a design, which belongs in a separate technical design document.

**Frontend tier (policy F-1): Tier 0.** Everything in §4 is behavior that
lives entirely on the server, reached through the upload protocol and proto
fields the stock frontend already uses. No Tier 1 addition to `index.html`,
no component (Tier 2) and no patch (Tier 3) is needed.
- Tier 3 was considered only for a custom message on a full disk (§7.1).
  The generic error is acceptable, so the higher tier is not worth its
  maintenance.
- Tier 3 would also be needed for chunked or resumable uploads, a non-goal
  (§3).

### 7.1 Constraints of the unchanged frontend

- **One request per file, whole.**
  - The frontend sends each file in a single multipart `PUT`, with no
    chunking, no resume and no checksum.
  - Very large uploads therefore depend on one long HTTP request surviving
    proxies and networks. Blitnoï cannot change that without patching the
    bundle. What it can do is receive the request as a stream.
  - The browser streams the `File` from the user's disk, so the browser
    does not hold it in memory.
- **The size limit is in whole megabytes, in an `int32`.** That is large
  enough: the browser check allows up to 2^31 MB.
  - The global server check (`server.maxUploadSize`) still applies.
  - Nothing on the Python side can raise one widget's limit above the
    global one. The server does not know the widget, so a server-side limit
    per widget is not possible.
- **The server does not know the widget when a file arrives.**
  - `FileURLsRequest` carries only the file names and the session.
  - The decision to store a file on disk must therefore not depend on the
    widget. That is why FR-13 and FR-23 make it a size policy per session,
    applied once the session's script has used `on_disk`, and why an
    `on_disk=True` widget may have to write a small file out when it first
    needs it.
- **Upload errors are generic.** The frontend shows the axios error text on
  the file row, for example "Request failed with status code 507". Blitnoï
  cannot show a custom message for a full disk.
- **Upload URLs are under the server's control.**
  - An `upload_url` that does not start with `/_stcore/upload_file` is used
    verbatim.
  - Blitnoï could therefore route uploads to another endpoint, or to object
    storage with presigned URLs, without touching the frontend. That would
    also need CORS and XSRF handling, and it is not needed for this
    feature.
  - A host can override the prefix and headers with the
    `SET_FILE_UPLOAD_CLIENT_CONFIG` message. That behaviour must stay
    intact.

### 7.2 What is purely server-side

Everything in §4 can be built in the Rust server and the Python layer:

- streaming multipart parsing to a file, with the size cap, a digest and a
  temporary name, followed by an atomic rename;
- the private directory, sanitization, hard links into value roots, and
  deletion on DELETE, at session end and at shutdown;
- a `DiskUploadedFile` built from `(file_id, name, type, size, path,
  digest)` instead of from `bytes`. This also removes today's per-run copy
  into Python for these widgets.

### 7.3 Options

- **A. Materialize on access, with no server change.**
  - Uploads stay in memory. The first time an `on_disk=True` widget returns
    a file, the file is written from Rust, off the GIL, into its value root.
  - This meets N1, N3, N4, N5 and N6 quickly, but not N2: the file is still
    whole in server memory while it is received and for the life of the
    session.
- **B. Spool by size in spooling sessions, which is what §4 specifies.**
  - In sessions whose script uses `on_disk`, files above the threshold go
    to disk as they arrive.
  - Default widgets in those sessions read them back into `UploadedFile`.
    `on_disk=True` widgets get the file itself.
  - This meets every need. Apps that do not use `on_disk` are untouched
    unless the operator sets `blitnoi.uploads.spoolAllSessions`, which lowers
    their memory at the costs listed in C-3.
  - It costs a disk read per run for default widgets with large files. The
    page cache keeps most of these reads in memory, and a read replaces
    today's memory copy.
- **C. Everything on disk.** B with a threshold of 0. It is the simplest
  model, but every small upload pays a file creation. It stays available
  through the option.

**Suggested delivery order:**

1. The API: `on_disk`, `DiskUploadedFile` with FR-2 to FR-7, validation,
   lifetime, sanitization, `AppTest` and pickling, on option A. This
   delivers the path, the most requested part, first.
2. Streaming to disk in the upload endpoint (option B), with spooling
   sessions, `blitnoi.uploads.spoolThreshold`, `blitnoi.uploads.directory` and
   `blitnoi.uploads.spoolAllSessions`, HTTP 507, and the cleanup of
   unfinished uploads. This delivers bounded memory.
3. Digest-based cache hashing (FR-17) and the metric split (FR-20).
4. The documentation (§6), including the proxy guide, measured with a
   multi-gigabyte upload behind nginx.

---

## 8. Acceptance criteria

- **AC-1. Parity** (policy P-2, P-3, D-3).
  - `tests/test_streamlit_parity.py` and `compat/run_e2e.py` give the same
    results as before, with the default configuration.
  - A new parity scenario uploads a 5 MB file to a widget without `on_disk`,
    with the default configuration. The script gets an `UploadedFile` with
    the same `name`, `type`, `size` and `getvalue()` as on Streamlit. No
    upload directory exists, no file is created in the temporary directory,
    nothing new is logged, and `/_stcore/metrics` has no disk entry.
  - With `blitnoi.uploads.spoolAllSessions = true`, the same upload is
    spooled. One parity scenario for each row of C-3 marked "No" shows the
    value unchanged: the type and `isinstance(f, io.BytesIO)`, `getvalue()`,
    `getbuffer()`, `read()`, `seek()` and `tell()` across reruns, the
    metadata, `==`, `hash()` and `repr()`, `sys.getsizeof`, `pickle`
    round-trip, the `st.cache_data` key, and an object kept in
    `st.cache_resource` after its session ends.
- **AC-2. Path.** A file named `Report 2025.PDF` uploaded with `on_disk=True`
  is returned as a `DiskUploadedFile`:
  - `path.is_absolute()`, `path.is_file()` and `path.name == "Report
    2025.PDF"` are true;
  - `path.read_bytes()` equals the uploaded bytes;
  - `os.fspath(f) == str(f.path)`;
  - `isinstance(f, io.BufferedIOBase)` is true, `isinstance(f,
    UploadedFile)` and `isinstance(f, io.BytesIO)` are false, and
    `DiskUploadedFile` is importable from `blitnoi.ext.typing` but not from
    `blitnoi.typing`;
  - `pandas.read_csv(f)` works for a CSV;
  - reading `f` in 1 MB chunks, and passing it to `st.download_button`,
    never loads the whole file into memory.
- **AC-3. Stability and lifetime.**
  - The path is the same across three reruns.
  - After the user clicks × in the browser, the file is gone within one
    second.
  - After the tab closes and the session expires, the session's files are
    gone.
  - After a clean shutdown, the upload directory is gone.
- **AC-4. Memory.**
  - With `server.maxUploadSize = 4096`, uploading a 3 GB file to an
    `on_disk=True` widget raises the server's resident memory by less than
    64 MB, during the upload and during a rerun that reads `f.size` and
    `f.path`.
- **AC-5. Size limits and unfinished uploads.**
  - A body over `server.maxUploadSize` is refused with 413 while
    streaming, and leaves no file in the upload directory.
  - Cancelling an upload at 50 % leaves no file either.
- **AC-6. Directory and siblings.**
  - Uploading a directory `shp/` holding `a.shp`, `a.shx` and `a.dbf`
    gives three paths with the same parent. `geopandas.read_file` on the
    `.shp` path works.
  - Uploading two files named `data.csv` with `accept_multiple_files=True`
    gives `data.csv` and `data (2).csv` in one directory.
- **AC-7. Sanitization.**
  - Directory uploads whose relative names are `../../etc/passwd`,
    `..\\..\\x`, `a\x00b.txt`, `CON.txt` or 300-byte names produce paths
    inside the value root, keeping their extensions.
  - `name` still holds the original strings.
- **AC-8. Privacy.**
  - On POSIX, the upload directory has mode `0700` and files `0600`.
  - No protobuf sent to the browser, and no exception shown in the app,
    contains the upload directory's path. This includes the
    `file-uploader-disk-unavailable` error with
    `client.showErrorDetails = "full"`.
- **AC-9. Validation.**
  - `on_disk="yes"` raises ``Invalid `on_disk` value. Supported values:
    True, False.``, with `error_id` `file-uploader-invalid-on-disk`.
  - With an unwritable `blitnoi.uploads.directory`, the server starts with
    one warning, default widgets work from memory, and an `on_disk=True`
    widget raises `file-uploader-disk-unavailable`.
  - `STREAMLIT_BLITNOI_UPLOADS_SPOOL_THRESHOLD=0` and
    `--blitnoi.uploads.spoolThreshold 0` both set the option, and
    `st.get_option("blitnoi.uploads.spoolThreshold")` returns `0`.
    `st.set_option` on any `blitnoi.uploads.*` option raises
    `config-option-not-scriptable`.
- **AC-10. Widget identity.** The same `file_uploader` call with and without
  `on_disk=True` has the same widget ID. Toggling it between reruns keeps the
  uploaded files.
- **AC-11. Caching.** A `st.cache_data` function taking a 1 GB
  `DiskUploadedFile` computes its key in less than 10 ms, without opening
  the file. The same content uploaded again, with the same name, hits the
  cache.
- **AC-12. Pickling and testing.**
  - With `runner.enforceSerializableSessionState = true`, storing a
    `DiskUploadedFile` in `st.session_state` raises no error.
  - An `AppTest` with an `on_disk=True` uploader gets a real path, which
    is gone after the test.
- **AC-13. Disk full.** When the upload directory is on a nearly full
  filesystem, an upload that does not fit is refused with 507. The partial
  file is removed, and the server logs a warning.
- **AC-14. Spooling sessions.**
  - In a session whose script has called `file_uploader(..., on_disk=True)`,
    a 5 MB upload to another widget of the same app, without `on_disk`, is
    spooled, and that widget still returns an identical `UploadedFile`.
  - In another session of a server running a different script, which never
    passes `on_disk`, the same upload stays in memory.

---

## 9. Open questions

- **Q1. Names.** The recommendation is `on_disk` and `DiskUploadedFile`.
  - Alternatives for the parameter:
    - `as_path=True` echoes the issue title, but the value is not a path.
    - `storage="disk"` could grow other values, but none is planned.
    - `return_path=True` has the same drawback as `as_path`.
  - `on_disk` states what the developer opts into, and it reads well next
    to `max_upload_size`.
  - If Streamlit names use case 1 first, C-5 applies.
  - The policy settles the placement (a keyword-only parameter, A-1, and
    `DiskUploadedFile` under `blitnoi.ext`, A-2), not the name. Before the
    name is final, A-4 requires checking Streamlit's main branch and its
    open specifications and pull requests for a name already proposed.
- **Q2. Spooling by default.** Should the uploads of every app be spooled
  by default, or only when configured?
  - Resolved by the extensions policy (§2, P-3): spooling the sessions of
    scripts that do not pass `on_disk` is ambient, and four of its
    differences can change a valid script's outcome (C-3). It is therefore
    off by default and turned on by `blitnoi.uploads.spoolAllSessions`
    (FR-25). Sessions whose script uses `on_disk` spool by default, with
    the 1 MB threshold (FR-23).
- **Q3. Other upload widgets.** Should `st.chat_input(accept_file=...)`,
  `st.camera_input` and `st.audio_input` get `on_disk` too?
  - The recommendation is `st.chat_input` in a follow-up. Its attached files
    can be large, and they use the same store.
  - It is not needed for camera and audio input, whose files are small.
  - A lazy `path` on the in-memory `UploadedFile` was considered and left
    out, to keep one way of getting a path.
- **Q4. Disk quota.** Should there be a limit on total or per-session disk
  use, for example `blitnoi.uploads.maxDiskUsage` (named under policy K-1),
  beyond the free space of
  the filesystem?
  - The recommendation is a per-process total, refused with 507. It is not
    needed for the first delivery.
- **Q5. Leftovers after a crash.** A killed server leaves its private
  directory behind. Should Blitnoï remove, at start, the upload directories
  of processes that are no longer running?
  - The recommendation is yes, but only for directories with Blitnoï's name
    pattern, owned by the same user, whose recorded PID is dead.
  - Otherwise, leave them to the operating system's cleaning of temporary
    files.
- **Q6. The value-root layout.** FR-7 handles formats that span several
  files, at the cost of hard links and the naming of duplicates.
  - Should it be deferred, so that step 1 gives each file its own directory?
  - The recommendation is to keep it in step 1: changing the layout later
    would change paths that apps may rely on.
- **Q7. Keeping files.** Should there be a `keep(dest)` helper, or an option
  to keep files beyond the session?
  - The recommendation is no. `shutil.copy` is enough, and a server-managed
    permanent store brings quotas and access control into scope.
- **Q8. A server-side picker.** Use case 3 and shinyFiles-style browsing
  with roots set by the developer come up repeatedly (#904, #1019).
  - The recommendation is a separate specification, if ever. The picker
    would need a new widget, and therefore frontend work (a custom
    component). It would also need explicit, developer-declared roots,
    never the whole filesystem.
- **Q9. Namespacing of config options.** This is the first `blitnoi.*`
  configuration section.
  - Resolved by the extensions policy (§4, K-1 to K-3): every Blitnoï-only
    option is named `blitnoi.<section>.<option>`. This feature's options are
    `blitnoi.uploads.directory`, `blitnoi.uploads.spoolThreshold` and
    `blitnoi.uploads.spoolAllSessions`, with environment variables and flags
    derived as for Streamlit's options (FR-21).
- **Q10. Relation to `UploadedFile`.** Should `DiskUploadedFile` subclass
  `UploadedFile`, so that `isinstance` checks written for Streamlit pass?
  - Resolved by the extensions policy (§3, A-3): the policy leaves this to
    the specification. Decision: no. It is a read-only stream that is not an
    `io.BytesIO`, because a `BytesIO` holds the whole file in memory, which
    defeats N2 (FR-2).

---

## Appendix A. Evidence

- **Issue #904** (opened 2020-01-01 by eliska-chalupova; 201 reactions;
  89 comments). The comments cited:
  - treuille, 2020-01-01 and 2021-01-20: a server-side selector snippet;
  - bvandijkman, 2020-01-23, 31 👍;
  - jhouma, 2020-03-11;
  - cuteufo, 2020-06-23;
  - Dataggredate, 2020-07-17;
  - ingebert, 2020-10-10;
  - bhclowers, 2020-10-12;
  - asaini, 2021-05-18;
  - jonas-nothnagel, 2022-07-15 and 2022-07-22;
  - johannes-mueller, 2022-07-22;
  - sfc-gh-kbregula, 2022-08-08;
  - tomertoor, 2022-10-29 to 2023-02-07;
  - jrieke, 2023-03-04: the three use cases;
  - fredzannarbor, 2023-03-04;
  - vnijs, 2023-05-01: shinyFiles;
  - SBS-EREHM, 2024-06-16;
  - Livings5858, 2024-10-28;
  - chrisrodrigue, 2024-10-28 and 2024-11-11;
  - asehmi, 2024-10-28 and 2024-11-11;
  - jrieke, 2025-05-08 and 2025-08-29;
  - HeWhoHeWho, 2025-12-08.
- **Issue #1019** (191 reactions, closed). The comments cited:
  - karriebear, 2021-01-26: multiple files instead of folders;
  - koh-joshua, 2021-03-21: a tkinter workaround, with its failures on
    remote access and on macOS;
  - jrieke, 2023-03-04 and 2025-03-07: the three directory use cases;
  - jrieke, 2025-07-10 and 2025-08-06: `accept_multiple_files="directory"`
    in 1.49, and no plan for server or client path selection.
- **Streamlit 1.63.0 sources** (`.venv/lib/python3.13/site-packages/streamlit`):
  - `elements/widgets/file_uploader.py`: the signature, the
    `max_upload_size` check, the identity of `type`,
    `accept_multiple_files` and `max_upload_size`, and the serde;
  - `runtime/uploaded_file_manager.py`: `UploadedFile(io.BytesIO)`, with
    `name` for directory uploads "not sanitized";
  - `runtime/memory_uploaded_file_manager.py`: in-memory storage per
    session, and UUID file IDs;
  - `web/server/starlette/starlette_routes.py`: `_upload_put`, with the
    `Content-Length` check, the streaming cap at max + 1 MB,
    `request.form()` and `upload.read()`;
  - `config.py`: `server.maxUploadSize` (default 200), the "not a valid
    config option" warning, and `set_option` refusing options that are not
    scriptable (`config-option-not-scriptable`);
  - `config_option.py`: the environment variable of an option is
    `STREAMLIT_` followed by the snake case of its key, dots replaced by
    underscores;
  - `errors.py`: the kebab-case `error_id` of `StreamlitAPIException`;
  - `typing.py`: `streamlit.typing`, which exports `UploadedFile`;
  - `runtime/caching/hashing.py`: `UploadedFile` hashed by name, `tell()`
    and `getvalue()`;
  - Starlette 1.6.0 `formparsers.py`: `spool_max_size = 1024 * 1024`, in a
    `tempfile.SpooledTemporaryFile`, which rolls over to an anonymous
    `TemporaryFile`. Streamlit closes it as soon as `upload.read()`
    returns.
- **Frontend bundle** (`frontend/build/static/js/`):
  - `FileUploader.*.js`: react-dropzone with `maxSize` from
    `maxUploadSizeMb` and `useFsAccessApi: false`, `webkitdirectory` for
    directories, `deleteFile` on ×, and removal of the previous file in
    single-file mode;
  - `index.*.js`:
    - `uploadFileUploaderFile`: a single `PUT` of a `FormData` whose
      filename is `webkitRelativePath || name`, with `onUploadProgress`
      and an abort signal;
    - `buildFileUploadURL`: `/_stcore/upload_file` URLs are resolved
      against the server, and others are used verbatim;
    - `requestFileURLs`: the request carries only file names and the
      session ID;
    - `SET_FILE_UPLOAD_CLIENT_CONFIG`;
  - `utils.*.js`: "File must be *N* or smaller."
- **Vendored protobufs** (`crates/blitnoi-proto/proto/streamlit/proto/`):
  - `FileUploader.proto`: `max_upload_size_mb` is an `int32`, and there is
    `accept_directory`;
  - `Common.proto`: `FileURLsRequest`, `FileURLs`, `FileURLsResponse`,
    `UploadedFileInfo` and `FileUploaderState`;
  - `BackMsg.proto` field 16 and `ForwardMsg.proto` field 19.
- **Blitnoï**:
  - `crates/blitnoi-server/src/uploads.rs`: the in-memory store,
    `field.bytes()`, and the limits;
  - `crates/blitnoi-server/src/lib.rs`: `DefaultBodyLimit`;
  - `crates/blitnoi-server/src/session.rs`: `file_urls`, and
    `remove_session_files` at the end of the session;
  - `crates/blitnoi-py/src/media.rs`: `uploaded_files_of_session` copies the
    data into `PyBytes`;
  - `python/blitnoi/_files.py`: `file_uploader` and `UploadedFile`;
  - `python/blitnoi/testing/v1/app_test.py`: `_register_uploaded_files`.

## Appendix B. Glossary

- **Spooling:** writing a file to disk as its bytes arrive, instead of
  gathering them in memory first.
- **Spooling session:** a session whose uploads over the threshold are
  spooled: one whose script has used `on_disk=True`, or any session when
  `blitnoi.uploads.spoolAllSessions` is set (FR-23, FR-25).
- **Value root:** the directory that holds the files of one uploader's
  current value (FR-7).
- **Upload directory:** the private directory, one per server process, that
  holds every value root (FR-10).
- **Materialize:** writing to disk a file the server so far held in memory,
  the first time an `on_disk=True` widget needs its path.
