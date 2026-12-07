# Uploads on disk

Many libraries and tools take a path, not bytes. With `on_disk=True`,
`st.file_uploader` returns `DiskUploadedFile` objects, whose `path` is the
uploaded file on the server's disk:

```python
mesh = st.file_uploader("Mesh", type=["vtk", "stl"], on_disk=True)
if mesh is not None:
    grid = pyvista.read(mesh.path)  # the name and extension the browser sent
```

- A `DiskUploadedFile` has the `name`, `type`, `size` and `file_id` of an
  `UploadedFile`. It is a read-only binary file, and works wherever a path
  does. It is not an `io.BytesIO`: it holds no content.
- The files of one uploader sit together: a directory upload keeps its
  structure, and two files of the same name become `data.csv` and
  `data (2).csv`. Names are made safe before they become paths.
- Each file is written once, the first time the uploader returns it, into
  a directory only the server's user can read, under
  `blitnoi.uploads.directory` or the system's temporary directory. It goes
  when the viewer removes it, when the session ends, and when the server
  stops: copy it to keep it.
- `st.cache_data` hashes such a file by a digest of its content, without
  reading it, and `st.image`, `st.audio`, `st.video`, `st.pdf` and
  `st.download_button` take it.
- Once a session's script has used `on_disk`, the server writes its
  uploads larger than `blitnoi.uploads.spoolThreshold` megabytes (1 by
  default; 0 for all, -1 for none) to disk as they arrive, so that its
  memory stays bounded whatever their size. A full disk refuses the upload
  with HTTP 507, and an upload that does not finish leaves no file.
- With `blitnoi.uploads.spoolAllSessions = true`, the uploads of every
  session do so, those of scripts that never use `on_disk` included; see
  [Things that differ](../compatibility.md#things-that-differ).
- `/_stcore/metrics` reports the files on disk as `UploadedFileManager
  (disk)`, apart from those in memory.

| Option | Environment variable | Default |
|---|---|---|
| `blitnoi.uploads.directory` | `STREAMLIT_BLITNOI_UPLOADS_DIRECTORY` | the system's temporary directory |
| `blitnoi.uploads.spoolThreshold` | `STREAMLIT_BLITNOI_UPLOADS_SPOOL_THRESHOLD` | `1` |
| `blitnoi.uploads.spoolAllSessions` | `STREAMLIT_BLITNOI_UPLOADS_SPOOL_ALL_SESSIONS` | `false` |

Every session's uploads have a quota, in memory and on disk alike: the
megabytes (`blitnoi.uploads.maxSessionSize`, ten of the largest uploads by
default) and the files (`blitnoi.uploads.maxSessionFiles`, as many as the
browser may upload at once) a session holds, and the megabytes of every
session's together (`blitnoi.uploads.maxTotalSize`, no limit by default);
0 is no limit. An upload reserves the length of its body before it is
received, so that uploads under way count too: one that would go over is
refused with HTTP 413. A session takes uploads only under the file IDs
its WebSocket gave the browser, which nobody else sees: any other is
refused with HTTP 403.

| Option | Environment variable | Default |
|---|---|---|
| `blitnoi.uploads.maxSessionSize` | `STREAMLIT_BLITNOI_UPLOADS_MAX_SESSION_SIZE` | `2000` |
| `blitnoi.uploads.maxSessionFiles` | `STREAMLIT_BLITNOI_UPLOADS_MAX_SESSION_FILES` | `10000` |
| `blitnoi.uploads.maxTotalSize` | `STREAMLIT_BLITNOI_UPLOADS_MAX_TOTAL_SIZE` | `0` |
