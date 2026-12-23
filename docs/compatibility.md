# Compatibility with Streamlit

Blitnoï's specification is Streamlit 1.69's public API: a script that runs
on Streamlit runs on Blitnoï, and shows the same page. Streamlit's
[documentation](https://docs.streamlit.io) is therefore Blitnoï's for every
command, widget and option it has; this site documents only what Blitnoï
adds, and this page what it changes.

## What stays Streamlit's

- **The API.** Every public command of Streamlit 1.69, with its
  signatures, argument checks, error messages, widget IDs and wire formats.
  A command's docstring is Streamlit's, followed by a "Blitnoï extensions"
  section for what Blitnoï adds to it.
- **The frontend.** The page is Streamlit's own bundle, at the same
  version, with the same HTTP endpoints, WebSocket messages and message
  order. Blitnoï's [extensions](extensions/README.md) patch it only where
  they must, and render exactly as Streamlit without them.
- **The configuration.** `.streamlit/config.toml`, `STREAMLIT_*`
  environment variables, flags, `secrets.toml` and themes, read in
  Streamlit's order; Blitnoï's own options live under `blitnoi.*`.
- **Imports.** Under `blitnoi run`, `import streamlit` gives Blitnoï, so
  that an app and the packages of components it imports run unchanged
  ([specification](specs/streamlit_imports.md)). Of 19 popular component
  packages, 18 render and answer as on Streamlit: streamlit-aggrid,
  -antd-components, -authenticator, -autorefresh, -calendar,
  -cookies-controller, -drawable-canvas, -echarts, -elements, -extras,
  -folium, -image-select, -lottie, -mic-recorder, -navigation-bar,
  -option-menu, -shadcn-ui and -tags. streamlit-webrtc needs Streamlit's
  sessions, which Blitnoï does not mirror.
- **Testing.** `blitnoi.testing.v1.AppTest` is Streamlit's `AppTest`, run
  in a session of Blitnoï's runtime (`pip install blitnoi[testing]`).
- **`st.App`.** An app without routes or middleware runs on Blitnoï's
  server alone; one with them needs Starlette, uvicorn, httpx and
  websockets, as on Streamlit.

What changes underneath: the server, sessions, reruns and protobuf encoding
run in Rust, and Python only executes the script. Of Streamlit's own
end-to-end apps that both can run, 221 of 227 give the same pages, and 272
of 274 popular open-source apps; nearly all the others differ only in the
docstrings `st.help` shows. How this is measured, and what the others are,
is in the developer guide: [Parity testing](parity.md).

## Things that differ

Today:

- **One default**, which changes what goes on the wire and nothing an app
  or its browser sees:
  `server.enableWebsocketCompression` is on, though by this default not for
  a browser on the server's own machine. It can be set to Streamlit's
  value.
- **Two options without effect.** `global.minCachedMessageSize` and
  `global.maxCachedMessageAge` tune the browser's message cache of
  Streamlit's protocol, which Blitnoï no longer speaks: they are accepted,
  and change nothing. The session protocol sends the elements a rerun kept
  unchanged as references by itself
  ([The session protocol](session-protocol.md)).
- **Session caches.** Streamlit accepts disk persistence with
  `scope="session"`. Blitnoï rejects this combination because files are
  shared across sessions. See [Shared cache](extensions/shared-cache.md#session-scope-and-persistence).
- **Metrics.** The sizes `/_stcore/metrics` gives for the entries of
  `st.cache_data` are those of Blitnoï's pickles, which differ from
  Streamlit's. With `server.enableExpensiveMemoryStats`, sizes are measured
  with pympler when it is installed, which Streamlit vendors; without it,
  Blitnoï adds up `sys.getsizeof` over the objects.
- **Media files.** A file's URL belongs to the session that showed it: it
  stops working when the session ends, and a request of another viewer gets
  404, where Streamlit serves anyone who has the URL
  ([Security](security.md#the-http-surface)).
- **Upload quotas.** A session takes uploads only under the file IDs the
  server gave it, where Streamlit takes any ID, and, when its viewer
  signed in, from that viewer alone (HTTP 403); and at most
  2000 MB and 10,000 files at a time, where Streamlit has no limit
  (HTTP 413): `blitnoi.uploads.maxSessionSize` and `maxSessionFiles`
  change them, and 0 lifts them.
- **Uploads on disk for every session.** With
  `blitnoi.uploads.spoolAllSessions = true`, an upload larger than the
  threshold stays on disk for its lifetime: a script that lists or cleans
  the temporary directory sees its files; a cleaner that deletes them makes
  later runs fail to read them back; the disk must hold every upload, and a
  full one refuses an upload with HTTP 507; and a read error on the file
  raises in the script. The option is off by default.
- **Traceback frames.** A trace keeps every frame outside the framework's
  own package. Streamlit's script thread is a Python thread, so its traces
  end with the frames of `threading`; Blitnoï's script threads come from
  Rust, so the script's own frames are the first.
- **`st.pdf` without `streamlit_pdf`.** Streamlit's `st.pdf` calls the
  `streamlit_pdf` package, whose Python code imports `streamlit`; Blitnoï
  does what that code does, and mounts the package's component, with its
  assets, itself. The page is the same, but an error raised as the viewer
  mounts, such as a duplicate element ID, has no frame of `streamlit_pdf`
  in its trace. A script that calls `streamlit_pdf.pdf_viewer` itself
  gets it on Blitnoï under `blitnoi run`, where `import streamlit` gives
  Blitnoï; `st.pdf` takes the same arguments.
- **Login state.** The session cookie that holds a login in progress is
  written by the endpoints of `st.login` only, where Streamlit's session
  middleware writes it back on every response once the browser has one.

By design:

- **The name.** The page names Blitnoï where Streamlit names itself
  ([policy, P-4](specs/extensions_policy.md)): its title and favicon, the
  main menu's version line, with Blitnoï's version, the connection state
  and dialogs, the file of a screencast, and the messages of the
  framework's errors and the docstrings `st.help` shows, as the page shows
  them, with `blitnoi run` and `pip install blitnoi[...]` where they tell
  to run or install Streamlit. What names Streamlit's services keeps its
  name, and a script still reads Streamlit's messages with `str()`, and its
  docstrings with `help()`. There is no Deploy button, which
  offers Streamlit Community Cloud. `blitnoi version` prints Blitnoï's
  version, then that of the Streamlit API (`st.__version__`); the demo of
  `blitnoi hello`, the agent API's document and its MCP server name
  Blitnoï.
- **No usage statistics** are sent, whatever `browser.gatherUsageStats`
  says.
- **A page left blank by a refused chunk reloads itself.** A first visit
  loads about ninety script chunks at once; a proxy answers part of them
  with 503 when its request queue is short (the Scalingo router keeps 50
  requests per web container) or a rate limit is low, and a single missing
  chunk leaves the page blank. Blitnoï's server adds a script at the start
  of the page's head that reloads it when the entry module, one of its
  imports, a stylesheet or a chunk loaded later (Vite's `vite:preloadError`)
  fails, after a random delay, at most three times a minute; on reload the
  chunks already received come from the cache. Since a reload resumes the
  session, the page reloads at any time, after a click too: a module that
  failed cannot be imported again in the page, as the browser keeps the
  failure, so an element whose chunk was refused after the start would stay
  broken. Streamlit's page stays
  blank: its bundle does not listen to `vite:preloadError`, and its error
  boundary's "Network issue" alert, which asks the viewer to reload, tests
  for webpack's `ChunkLoadError`. The page Blitnoï serves is the frontend's
  plus this script (`RELOAD_ON_CHUNK_ERROR` in
  `crates/blitnoi-server/src/assets.rs`), an exception the
  [extensions policy](specs/extensions_policy.md) records in its Tier 1.
  The frontend also keeps all that its entry
  imports statically in one chunk (patch 0021), so a page loads fewer
  files at once, a burst the router refuses less often: 5 JavaScript files
  instead of 79 for a page with a selectbox and a multiselect, 49 instead
  of 142 for a page of twenty kinds of elements.
- **The selected tab stays enabled during a rerun.** Streamlit disables
  every tab of a set that reruns until the run sends it again, the selected
  one included, which holds the focus: React Aria then moves the focus to
  the tab list without clearing the tab's focus state, and every tab
  clicked so far shows a focus ring at the next key press, while the arrow
  keys no longer move between tabs. Blitnoï keeps the selected tab enabled,
  and the others disabled as in Streamlit
  ([the defect](specs/tabs_stale_focus.md)).
- **A click back on a dataframe unchecks its last selected row.** Streamlit
  drops a selection change that leaves no row and no column checked while
  its `isFocused` state, which follows the pointer a render late, is false:
  after the pointer left the grid, a click that comes right as it is back
  on the checkbox of the only checked row does nothing, and the second
  click unchecks it. Blitnoï also reads where the pointer was at its last
  move, and keeps Streamlit's guard against stray cell selections
  ([the defect](specs/dataframe_stale_focus.md)).
- **Error types.** An uncaught exception shows its type qualified by its
  module, as in Streamlit, so Blitnoï's own errors show as
  `blitnoi.errors.StreamlitAPIException` where Streamlit shows
  `streamlit.errors.StreamlitAPIException`.
- **Allowed origins.** `/_stcore/host-config` allows no cross-origin parent by
  default, where Streamlit allows its Community Cloud domains. The WebSocket
  accepts the same origins as Streamlit, except the machine's public address,
  and an origin listed with its scheme allows that scheme, host and port
  alone.
- **Frames.** Every response carries `Content-Security-Policy:
  frame-ancestors 'self'` and `X-Frame-Options: SAMEORIGIN`, where
  Streamlit lets any page show the app in a frame: a page of another
  origin that embeds the app, with `?embed=true` or not, needs its origin in
  `blitnoi.security.frameAncestors` or in `client.allowedOrigins`, or `"*"`
  for any ([Security](security.md#response-headers)).
- **Internal modules.** Code that imports private modules such as
  `streamlit.runtime.*` or `streamlit.web.server.*`, or that extends
  Streamlit's web server, is not expected to work. `runtime.exists()` and
  the functions of `streamlit.config` that read and set options are there,
  as apps use them. So the Prometheus extra of streamlit-extras, which
  registers with `runtime.get_instance().stats_mgr`, does not work:
  `bn.ext.metrics.registry()` takes the place of its `streamlit_registry()`
  ([Observability](observability.md#the-apps-own-metrics)).
- **Help.** The objects of Streamlit's API have Streamlit's docstrings, which
  `help()`, the editors and `st.help` show, followed by a "Blitnoï
  extensions" section for the parameters and behaviors Blitnoï adds, such as
  `required` and `validator`, or async callbacks. `st.help` and
  `st.write` show Blitnoï's module names and signatures for Blitnoï's objects,
  extension parameters included.
- **The command line.** `blitnoi` has `run` (with `streamlit_app.py` by
  default), `hello`, `init`, `help`, `cache clear`, `docs`, `config show`,
  `skills`, `--version` and `version`, which answer as `streamlit`'s do, and
  `export`, `pack`, `bundle` and `auth`, which are its own. `docs` also
  documents `bn.ext.*`, and a command's docstring ends with what Blitnoï adds
  to it; `config show` lists the `blitnoi.*` options after Streamlit's;
  `skills` installs `developing-with-blitnoi`, Streamlit's skill adapted to
  Blitnoï, which the page offers to install as Streamlit's offers its own, with
  the same conditions (a local, non-headless server, a browser on its machine,
  an AI agent, no skill yet) and the same "Don't show again" marker; `hello`
  runs Streamlit's demo, which Blitnoï carries
  (`scripts/sync-streamlit-hello.py`), and `init` writes an app that imports
  Blitnoï, in a folder without one: it never replaces a `streamlit_app.py` or
  `requirements.txt` already there. Streamlit's `activate` and `test` are not
  there.
- **A config file that cannot be parsed** stops the command, with the
  file and the error named. Streamlit logs the error and goes on with the
  defaults, which, for a file that set `blitnoi.auth.required`, would serve
  the app without its gate.
- **The agent API** answers as Streamlit's does, with these differences:
  behind a gateway that asserts identities
  ([gateway](gateway.md)), an API session acts as the viewer the gateway
  signed, as a browser's session does; with `blitnoi.auth.required`, a
  request that names nobody, through the trusted headers or the gateway, is
  refused with `not_available` (403), since the API takes no sign-in
  cookie, and the gate turns away a request without a sign-in first. The
  usage counts Streamlit adds to the page profile of its telemetry are not
  sent, as Blitnoï sends no telemetry. A cached function's elements
  replayed in an API session register their tables' data again at the
  place they are shown, where Streamlit follows a fragment's write into a
  container made outside it to the fragment's wrapper.
- **`/healthz`** answers `ok`, as `/_stcore/health` does, for the health
  probes written for the Streamlit versions that had it there; Streamlit
  now answers it with the app's page.
- **A wildcard `browser.serverAddress`.** When `browser.serverAddress` is
  `0.0.0.0` or `::`, where no browser can go, the startup message names the
  addresses the server listens on, and a browser opens `localhost`;
  Streamlit prints `URL: http://0.0.0.0:8501`.
