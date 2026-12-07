# The app in the browser: a feasibility spike

| | |
|---|---|
| Scope | Whether a Blitnoï app can run with no server at all, in the browser, the Rust core compiled to WebAssembly and the script run by CPython compiled to WebAssembly (Pyodide) |
| Status | Spike, steps 1 and 2 done on 2026-09-26: the native module builds for Pyodide, and an app runs in the browser, widgets, session state, tables and charts included; so does a production app of 63,000 lines with custom components, sign-in and a Rust-backed database (3.3). Step 3 is a product decision. |
| Date | 2026-09-26 |
| Baseline | Streamlit 1.68.0, Pyodide 314.0.7 (Python 3.14.2, Emscripten 5.0.3), pyodide-build 0.39.1, Rust 1.98.1 |

---

## 1. The question

`blitnoi export` writes a page as a record: a static site, a PDF, an image or
a workbook, with the widgets frozen ([Static snapshots](speci_issue_611.md),
N3, which rejected a live app in the browser *for that feature*). The
question here is the other product: the app itself, live, with no Python
and no app server, as [stlite](https://github.com/whitphx/stlite) does for
Streamlit. Widgets work, the script reruns, in the viewer's browser.

What makes a page dynamic is the script, which runs in CPython. Compiling
the Rust core to WebAssembly does not run the script: the browser needs
CPython itself, which Pyodide provides, and the Rust core comes along as a
Python extension built for Pyodide's target, `wasm32-unknown-emscripten`.
So the spike asks three things, in order of cost:

1. Does the native module `blitnoi._blitnoi` build for Pyodide and run there?
2. Can a script run in the browser and its page show in the frontend?
3. Where does the app's data come from?

## 2. Step 1: the native module in Pyodide

### 2.1 The split

`blitnoi-py` linked the whole server: tokio with its network, axum, rustls,
OpenDAL, the LDAP client, Redis. None of that exists in a browser, and
`mio` refuses the target outright. The crate now has a Cargo feature,
`server`, on by default, which holds all of it: the modules `auth`,
`cache`, `client_storage`, `media`, `runner`, `server`, `storage` and
`testing`, and the dependencies they need. Without it the module holds
what builds a page: the element, widget, layout and data commands, the
CLDR formats, the icons, the dataset names. `Delta`, the element or block
a command returns, moved from `runner.rs` to `delta.rs`, which needs no
server; the element modules import it from there.

The default build is unchanged: `cargo check`, `cargo clippy` and `cargo
test -p blitnoi-py` pass as before.

### 2.2 The build

```bash
# The cross-build environment: Python 3.14 on the host, as in the target.
uv venv -p 3.14 pyo314 && uv pip install -p pyo314/bin/python pyodide-build
pyo314/bin/pyodide xbuildenv install 314.0.7      # pins Emscripten 5.0.3 and Rust 1.93.0
git clone --depth 1 https://github.com/emscripten-core/emsdk && (cd emsdk && ./emsdk install 5.0.3 && ./emsdk activate 5.0.3)
rustup target add wasm32-unknown-emscripten

# The wheel, without the server.
PATH=$PWD/emsdk/upstream/emscripten:$PATH pyo314/bin/pyodide build -o dist -C build-args=--no-default-features
```

Rust 1.98.1 stable built it; Pyodide's own pin, 1.93.0, was not needed.
The Pyodide releases for Python 3.13 (0.29.x) pin a Rust nightly of
2025-02-01 with a patched Emscripten sysroot instead: the 3.14 releases
are the ones to build against. `cargo check --no-default-features --target
wasm32-unknown-emscripten` compiles without a warning once `PYO3_CROSS_LIB_DIR`
points to the xbuildenv's `sysconfigdata` folder.

The `pyproject.toml` needs nothing for this: the wheel is
`blitnoi-0.9.0-cp314-cp314-pyemscripten_2026_0_wasm32.whl`.

### 2.3 What ran

Loaded in Pyodide under Node 24, with the `blitnoi` package replaced by a
stub (its `__init__` imports the whole runtime) and the native module
loaded by its path:

| | |
|---|---|
| Native module, uncompressed | 5.4 MB (`_blitnoi.cpython-314-wasm32-emscripten.so`) |
| Native module, gzip | 1.8 MB; the wheel is 2.8 MB |
| Names exposed | 85 (of 167 with the server) |
| `markdown_element("# Hello *wasm*", …)` | a 26-byte `Delta`, decoded by the generated `Delta_pb2` |
| `text(…)`, `heading(…)` | as on the server |
| `cldr_format_number("fr", "1234567.891", True)` | `1 234 567,891`; `de` gives `1.234.567,891` |
| `cldr_format_currency("fr", "1234.5", "EUR")` | `1 234,50 €` |
| `is_emoji`, `is_material_icon`, `dataset_name` | as on the server |
| Pyodide boot | 0.9 s |
| Wheel load and first calls | 0.4 s more |

ICU's compiled data, which the CLDR formats carry, is most of the module:
the rest of the commands are small.

### 2.4 The rest of the page's stack in Pyodide

Every dependency of the package ships with Pyodide 314.0.7: numpy 2.4.6,
pandas 3.0.2, pyarrow 22.0.0, pillow 12.2.0, altair 6.0.0, orjson 3.11.8,
packaging 26.1, protobuf 7.34.1. So do polars 1.33.1, matplotlib 3.10.8,
duckdb 1.5.1, SQLAlchemy 2.0.48 and httpx 0.28.1. Plotly and XlsxWriter are
pure Python, and micropip installs them from PyPI.

Measured under Node, from the CDN, cold:

| | |
|---|---|
| Pyodide runtime and standard library | 12.1 MB |
| numpy, pandas, pyarrow, pillow, altair, protobuf, orjson and their dependencies | 21.2 MB, pyarrow 10.0 MB of it |
| With the native module | about 36 MB before compression; the CDN serves the wheels compressed |
| Boot, packages, imports, one dataframe to Arrow | 5.4 s |

A page that shows no table can leave pyarrow and pandas out, and the
package imports them lazily in places already; a page that shows one
cannot.

## 3. Step 2: a script run in the browser

Done. `examples/hello.py`, with `import blitnoi as st`, runs in Chromium
from Pyodide, with no server: its widgets, callbacks and session state
work, and so do `st.dataframe` and the built-in charts, whose Arrow data
the Rust core builds in the browser.

| | |
|---|---|
| Pyodide booted | 1.0 s |
| Packages loaded (numpy, pandas, pyarrow, pillow, altair, protobuf, orjson) | 1.4 s more |
| Session ready, the first run sent | 0.6 s more |
| `hello.py` rendered, from the page's load | 3.4 s |
| A page with a 200-row dataframe, a line chart and a bar chart, rendered | 5.7 s |
| A click on `+10`, the metric updated | under a second |

Measured in headless Chromium on the development machine, the site served
by `python -m http.server`, Pyodide packed with it (no CDN).

### 3.1 What was built

Three pieces, in the same package, none of them touching the frontend
bundle:

- **`blitnoi._browser_native`**, the native names the browser build leaves
  out, in Python, written on `blitnoi._blitnoi` as the package is imported
  under Emscripten (`BLITNOI_BROWSER=1` does the same on the host, for
  tests). A run's `enqueue` builds the `ForwardMsg` the server would,
  with the delta's path and the active script hash, and hands its bytes to
  the session; `request_rerun`, `set_session_pages`, `navigation`,
  `page_config_changed`, `set_builtin_texts` and the others keep or send
  what the server's `ScriptRun` does. What needs a server (LDAP, the
  password hashes, the stores, the shared cache, `AppTest`) raises a
  `StreamlitAPIException` that says so; browser storage and uploads on
  disk are no-ops; media files and uploads stay in memory.
- **`blitnoi._browser`**, the session: one, on the one thread. It parses
  the page's `BackMsg`, converts the widget states to the tuples
  `run_script` takes, sends `NewSession` and the status, calls the
  unchanged `blitnoi._runner.run_script`, sends `ScriptFinished`, and runs
  again while `st.rerun()` asks for it, as the server's session loop does.
  `start(script, send)` prepares the runtime as `blitnoi run` does (config,
  client settings, `runtime.exists()`).
- **`blitnoi/_browser_assets/`**: `shim.js`, a classic script the page runs
  before the frontend, which gives the frontend a `WebSocket` to
  `/_stcore/stream` that talks to a module worker, and answers its fetches
  of `/_stcore/health` and `/_stcore/host-config`; and `worker.js`, the
  worker that loads Pyodide and the wheels, writes the app's files, starts
  the session and relays the messages both ways. The socket opens at once
  and the worker keeps what the page sends until the session is ready, so
  the page shows its frame while Pyodide loads.

*2026-11-24:* since 0.25.0, `blitnoi pack` always uses the local session
protocol ([session protocol](session_protocol.md), C-5, S-35): the folder
holds the session frontend, built from Streamlit's sources, which speaks
the session protocol to the worker; `_browser` takes its `Hello` and command
frames instead of `BackMsg`, and the shim no longer gives the frontend a
`WebSocket` to `/_stcore/stream`. Its tag is the only change to
`index.html`: the manifest's `session_protocol` key and the
`blitnoi-local-protocol` meta are gone. Packing needs the source-built
frontend (`BUILD.json` with `local_protocol` 1). A pack built before keeps
working as it was built.

`blitnoi pack app.py -o site/ --wheel … [--pyodide DIR]` writes the folder:
the frontend, `index.html` with the shim's tag, the two scripts, the
wheel, the app and, given a distribution (npm's `pyodide/`), Pyodide
itself; else the page loads Pyodide from its CDN. `media.rs` was split so
that `st.image`, `st.audio` and `st.video` build their elements in the
browser build too (`media_elements.rs`).

### 3.2 What is not done

- **Media and uploads: done** (3.4).
- **Threads: done.** Each place the runtime starts a thread has a path
  for the browser, in the script's turn: parallel fragments run where
  they are called, with the script's context restored after; background
  tasks run at once, without a timeout; spinners and skeletons show at
  once; cache refreshes in the background are not scheduled; shared
  state's TTL timers are not started. Checked in Chromium on a page that
  uses all of them.
- **Multipage apps: done.** The session hands `run_script` the page hash
  the browser asked for, or none with the page's name, as the server
  does; the Service Worker answers a page's URL loaded on its own with the
  app's page. Checked in Chromium: the sidebar's navigation,
  `st.switch_page` to a function page and to a file page, and a direct
  load of `/second`.
- **Custom components**: packed and served (3.3). **`st.login`,
  `st.connection`** need a server, and the page must say so instead of
  waiting.
- **Packaging: done.** The browser wheel comes with the package
  (`_browser_assets/wheels/`, `scripts/build-wasm-wheel.sh`); Pyodide is
  packed from its pinned CDN release (`--vendor-pyodide`, cached under
  `~/.cache/blitnoi/pyodide/`); `--discover` runs the script once on the
  host to find its custom components. The app's `.streamlit/config.toml`
  goes with it, and a `secrets.toml` under the app's folder stops the
  pack.
- **Tests: done.** `tests/test_browser_session.py` drives the session on
  the host without Pyodide; `tests/test_pack.py` the folder and the
  discovery; `tests/test_browser_wasm_browser.py` the packed app in
  Chromium, skipped without the browser wheel.
- **Documentation**: [Extensions](../extensions/app-in-the-browser.md).

### 3.3 A real app

A production app (63,000 lines of Python, 75 modules) runs in
the browser from the same folder mechanism: sign-in with its bcrypt
hashes, its organization's study cases from its Rust-backed database, the
navigation menu
(`streamlit-option-menu`, a components.v1 component), tabs, dataframes
and the pages of its model (labels, skills, resources, steps, patient
paths, synthesis), walked in headless Chromium without an exception.

| | |
|---|---|
| Sign-in page, from the page's load | 11 s |
| Main page after sign-in | 0.5 s more |
| A study case selected, its data loaded | 5 s |
| Each page of the menu | under 7 s (the tour waited 7 s per page) |
| The folder | 183 MB, 83 MB of it the app's data as a zip |

What it took, all in `blitnoi pack` options and a prelude, none in the app:

- **The app's folder as a zip** (`--app-dir`), unpacked in the browser at
  `/app`, which becomes the working directory: the app opens
  `data/config.json` and its study cases by relative path, as it does on
  the server. `--sys-path` adds a package the app installs from a folder.
- **The database's Rust extension built for Pyodide** with the same
  commands as blitnoi, one change in its file locking: where the platform
  has no file locks (`ErrorKind::Unsupported`), the lock is the process's
  own.
- **Pure packages from PyPI** through micropip as the page loads
  (`--micropip`: plotly, openpyxl, python-docx, python-pptx,
  markdown-it-py, anthropic; `--micropip-no-deps` for the two Streamlit
  components, which declare `streamlit`, and tinydb-serialization, which
  declares `tinydb`), and Pyodide's own builds of polars, rich, bcrypt,
  cryptography, networkx, matplotlib, lxml, httpx and pydantic
  (`--package`).
- **A prelude** (`--prelude`): a stub `psutil`, which has no Pyodide
  build and which the admin panel reads; and a `to_pandas()` on polars
  frames that falls back to `to_dict()` when Pyodide's polars panics
  (`capacity overflow`, on the labels' frame: a 32-bit build's bug, not
  reduced yet).
- **Custom components' files at the paths the frontend fetches**
  (`--component NAME=DIR`, `--bidi-component NAME=DIR`): `component/<name>/`
  for v1, `_stcore/bidi-components/<name>/` for v2. Served by the static
  server, as any file of the folder: no shim.
- **In Blitnoï**: the component manifests are scanned without a thread
  pool under Emscripten; the cache spinner shows at once instead of from a
  timer thread; a session keeps Pyodide's event loop, whose tasks bridge
  JavaScript, instead of one of its own; the driver catches a native
  package's panic, which is no `Exception`, and shows it as the server's
  dialog.

Not exercised: the AI pages (a network call to Anthropic's API, which the
browser can make with CORS, or not), the PDF export (WeasyPrint needs
Cairo: no Pyodide build), the Gantt (`streamlit-echarts`, packed, not
opened), images (`st.image` needs the Service Worker of 3.2), and writes:
the app writes its database in the browser's memory, which the page
forgets when it closes; IndexedDB persistence is Pyodide's `IDBFS`.

### 3.4 Media files, downloads and uploads

Done, with a Service Worker (`_browser_assets/sw.js`), which `blitnoi pack`
writes as `blitnoi-sw.js` and the shim registers at the site's root:

- **Media files.** As the script registers a file (`st.image`, `st.audio`,
  `st.video`, a download button's bytes), the session hands it to the
  worker. With the legacy transport it puts it in Cache Storage "blitnoi-media" at its URL,
  `/media/<id>.<ext>`, with its type and, for a download, the server's
  `Content-Disposition`. The Service Worker answers the page's requests of
  `/media/*` from that cache, waiting up to two seconds for a write that
  lands after the element does. The frontend's own `static/media/` assets
  are left alone. With the session protocol, URLs include the local session
  scope and bodies stay in the page's runtime instead of CacheStorage. The
  Service Worker asks the requesting client's runtime for the full reference;
  another tab or a reloaded session cannot use a private URL. Private responses
  revalidate through that channel before ETag/HEAD/range handling. Old cache
  entries cannot bypass it. `blitnoi.protocol.cachePolicy` and `cacheMaxAge` are
  included in the pack, with CLI overrides taking precedence. Sensitive media
  use `no-store`; private-fresh and public responses advertise the configured
  freshness window. Explicit public media can be read by another tab under
  the same Service Worker while the producing runtime remains open; the static
  host does not publish runtime-generated bytes to other browsers. Protocol
  media never use the legacy persistent media cache. The
  `blitnoi.protocol.localMediaMaxBytes` setting limits each automatic media store
  (Python and JavaScript), defaulting to 64 MiB each. Registrations have a
  minimum 4 KiB charge; new bodies exceeding capacity fail explicitly while
  existing files remain readable. Media stay retained until the local session
  ends; reclamation after the last page/history reference and transfer-memory
  accounting remain pending. See the S-31 increments in the
  [implementation checklist](session_protocol_implementation.md) for limits
  and remaining cache-policy/lifetime work.
  *2026-11-24:* with the legacy transport gone, the "blitnoi-media" Cache
  Storage and the unscoped `/media/<id>.<ext>` route are removed: media
  URLs are always session-scoped. A new pack deployed at the URL of a
  legacy one leaves that pack's open tabs without their media until they
  reload.
- **Downloads.** A download button is a link with a `download` attribute
  that the frontend clicks from code, and Chromium fetches such a link
  outside the Service Worker, from the download manager: the file never
  came, or came without its name. The shim replaces
  `HTMLAnchorElement.prototype.click` for such links to a media URL: it
  fetches the file through the Service Worker and saves it from a blob,
  under the name of the header. A deferred download (`data=callable`)
  comes as the server's `BackendOperationRequest`: the session runs the
  callable, registers the file and answers with its URL.
- **Uploads.** The frontend PUTs each file of `st.file_uploader` as a
  multipart form at `/_stcore/upload_file/<session>/<file>`, the URL the
  session gave it. The Service Worker takes the file and posts it to the
  page, which posts it to the worker, which gives it to the session
  before the rerun that names it; DELETE removes it. The file stays in
  memory, and `on_disk` uploaders get their path on Pyodide's file system.

Checked in headless Chromium: an image drawn from its bytes, a download
saved as `red.png`, a deferred download with its content, an upload
read back by the script. The dataframe toolbar's "Download as CSV" does
not download in headless Chromium against the server either (the
frontend saves through the File System Access API there): not a
difference of the browser build. That toolbar's streamed downloads go
through a Service Worker protocol of the frontend's own
(`native-file-system-adapter`), which the Blitnoï Service Worker does not
speak yet; in a headed browser, the picker path is taken first.

### 3.5 Data kept between visits

Done: `--persist DIR` mounts the folder on Emscripten's IDBFS, the
browser's IndexedDB. The archive's copy of the folder is moved aside as
its first state, the mount is populated from IndexedDB, and copied from
the first state when empty; after each run and each upload, the worker
syncs the mount, which writes what changed. A badge on the page names
the folders and offers a reset in two clicks, which empties them, copies
the first state back, syncs and reloads. Checked in Chromium: a counter
written to `data/count.txt` survives a reload and shows in another tab,
and the reset puts 0 back. Persisted folders are the product's answer to
step 3 for the viewer's own work; the shared data of a server stays the
server's.

## 4. Step 3: the data

Nothing here is technical. In the browser there is no file system but the
one packed with the page, no database, no `secrets.toml` that stays
secret, and HTTP only where CORS allows it. A page's data comes from one
of:

- **Packed at build time.** The export runs the data loading once, on the
  server, and packs the results (Parquet, Arrow) with the page: a live app
  over a frozen dataset. This is the case of most reports.
- **An API the browser may call.** The app fetches from a service with
  CORS open to the page's origin, with the viewer's credentials.
- **The viewer's own files**, with `st.file_uploader`, which needs no
  server at all.

Whatever the page carries is public: its source, its data and any key in
it. The snapshot's guarantee, no code and no secrets in the file, does not
hold here, and the product must say so.

## 5. What this says

- **Feasible.** The Rust core builds for Pyodide with the stable toolchain,
  a Cargo feature and one moved type, and it runs. Nothing in the elements,
  widgets, data or CLDR code needed a change.
- **Not an export format.** `blitnoi export` promises a record, durable and
  without code. A live app in the browser is another runtime, with the
  opposite guarantees and 36 MB to download before the first render. It is
  its own product (`blitnoi pack`, or a `[browser]` extra and a `blitnoi.browser`
  entry point), with its own documentation of what works there.
- **Step 2 cost a day**, not weeks: the Python runtime needed four
  guarded changes, the session driver is 300 lines of Python and the
  frontend connection 150 lines of JavaScript, with no patch of the
  bundle. A 63,000-line app followed the same day, from `pack` options
  alone. What is left is listed in 3.2; step 3 is a product decision, not
  a spike.

## 6. Reproducing

The commands of section 2.2 build the wheel. The app in the browser:

```bash
npm install pyodide@314.0.7                 # a distribution to pack, or leave --pyodide out
sed 's/^import streamlit as st$/import blitnoi as st/' examples/hello.py > /tmp/hello.py
blitnoi pack /tmp/hello.py -o site/ --wheel dist/blitnoi-*-wasm32.whl --pyodide node_modules/pyodide
python -m http.server 8765 --directory site   # then open http://127.0.0.1:8765/
```

The session driver on the host, without Pyodide:

```python
import os

os.environ["BLITNOI_BROWSER"] = "1"
from blitnoi import _browser

out = []
session = _browser.start("/tmp/hello.py", out.append)  # session frames
```

*2026-11-24:* the driver speaks the session protocol: a host test sends it
`Hello` and command frames and reads the frames it gets back
(`tests/test_browser_session.py`); before 0.25.0, it took `BackMsg` and
gave `ForwardMsg` bytes.

Loading the wheel under Node:

```js
import { loadPyodide } from "pyodide";          // npm install pyodide@314.0.7
const py = await loadPyodide();
await py.loadPackage(["protobuf", "file:///…/blitnoi-0.9.0-cp314-cp314-pyemscripten_2026_0_wasm32.whl"]);
py.runPython(`
import sys, types, glob, importlib.util
sp = next(p for p in sys.path if p.endswith("site-packages"))
pkg = types.ModuleType("blitnoi"); pkg.__path__ = [sp + "/blitnoi"]; sys.modules["blitnoi"] = pkg
spec = importlib.util.spec_from_file_location("blitnoi._blitnoi", glob.glob(sp + "/blitnoi/_blitnoi*.so")[0])
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); sys.modules["blitnoi._blitnoi"] = m
print(m.cldr_format_number("fr", "1234567.891", True))
`);
```
