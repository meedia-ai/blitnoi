# The app in the browser

A spike ([docs/specs/wasm_spike.md](../specs/wasm_spike.md)): the app itself,
live, with no Python and no app server, in the viewer's browser. The
script runs in Pyodide, CPython compiled to WebAssembly, and Blitnoï's
native module, built without its server, builds the page's elements there
as it does on the server. Widgets, callbacks, session state, tables and
charts work; so do custom components, `st.image`, download buttons and
`st.file_uploader`.

```bash
blitnoi pack app.py -o site/                     # Pyodide from its CDN as the page loads
blitnoi pack app.py -o site/ --vendor-pyodide    # packed with the page, for offline use
blitnoi pack src/app.py -o site/ --app-dir . --discover \
    --micropip plotly --wheel dist/mylib-*-wasm32.whl
python -m http.server 8000 --directory site/    # any static server; a file opened from disk cannot start a worker
```

- **What the folder holds.** The frontend `blitnoi run` serves, which
  speaks the session protocol to the worker over a local transport (in a
  checkout, `scripts/build-session-frontend.py` builds it first);
  `index.html` with the page shim's tag; the shim, the worker and the
  Service Worker;
  the browser wheel of blitnoi, which comes with the package
  (`scripts/build-wasm-wheel.sh` builds it); the script, or the app's
  folder as a zip (`--app-dir`), unpacked at `/app` in the browser, the
  working directory; and Pyodide, with `--vendor-pyodide` (its runtime and
  the packages the page needs, fetched from its CDN once into
  `~/.cache/blitnoi/pyodide/`) or `--pyodide DIR` (a distribution on disk).
  Without either, the page loads Pyodide from its CDN.
- **Packages.** numpy, pandas, pyarrow, pillow, altair, orjson and protobuf
  come from Pyodide's distribution. `--package` adds one of its others
  (polars, matplotlib, networkx, bcrypt, lxml, httpx, pydantic…);
  `--micropip` a pure package from PyPI, installed as the page loads, and
  `--micropip-no-deps` one whose dependencies are met otherwise, as
  Streamlit components that declare `streamlit`; `--wheel` the app's own
  native packages, built for Pyodide.
- **Custom components.** Their frontend folders go where the frontend
  fetches them, `component/<name>/` and `_stcore/bidi-components/<name>/`,
  served as any file. `--discover` runs the script once on the host, with
  the browser's names, to find the components it declares;
  `--component NAME=DIR` and `--bidi-component NAME=DIR` name the others.
- **What runs before the app.** `--sys-path DIR` adds a folder of the
  app's to `sys.path`; `--prelude FILE` runs a Python file first, where a
  package with no Pyodide build gets a stand-in.
- **Config and secrets.** The app's `.streamlit/config.toml` goes with it,
  the script's own with a script alone, and its theme and client options
  apply as under `blitnoi run`; the server options do not. A
  `secrets.toml` under the app's folder stops the pack: everything in the
  folder is readable by whoever opens the page, and `st.secrets` has
  nothing in the browser.
- **Multipage apps** work as on the server, `st.navigation` with function
  and file pages, `st.switch_page` and the sidebar's navigation; a page's
  URL loaded on its own gets the app from the Service Worker, since the
  static server has no file for it.
- **Threads.** The browser has none: what the server does on a thread
  runs in the script's turn. A parallel fragment runs where it is called;
  `bn.ext.background_task` runs its function at once and returns done,
  without a timeout; `st.spinner` and `st.skeleton` show at once instead
  of after a delay; a stale `st.cache_data` entry is computed again in the
  run that reads it rather than refreshed in the background; a key of
  `bn.ext.server_state` with a TTL stays until the page closes.
- **Data kept between visits.** `--persist DIR` names a folder under the
  app's that the browser keeps in its IndexedDB: the packed files are its
  first state, what the script writes there stays, across reloads and
  tabs of the same browser, and goes to IndexedDB after each run. A badge
  on the page says so, with a reset that puts the packed files back, in
  two clicks. Nothing leaves the browser: two browsers are two copies, and
  a browser may drop its storage, in private windows or under pressure of
  quota, so the app's own exports remain the way to keep the work.
- **Not in the browser**: `blitnoi run`, `st.App`, `st.login`, the sign-in
  providers, the stores and the shared cache, and PDF exports. What needs a server
  raises a `StreamlitAPIException` that says so. Outside the persisted
  folders, the page's writes stay in memory, gone when the tab closes.
- **Public.** The folder holds the app's source and data: nothing in it is
  secret from the viewer.
