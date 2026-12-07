# Changelog

Each section is a tagged version, newest first; the versions numbered
between two tags without a tag of their own are folded into the next one.
A first section named Unreleased holds what the next version brings.
Until 1.0, a minor version may change an extension's names or options. The
tags `V100`, `V150` and `V200`, from before the versions were tagged, mark
the 100th, 150th and 200th commits.

## 0.29.1 — 2026-12-10

Fixed:

- Clicks that come fast each get their event, as S-19 of the session
  protocol requires. A click could be lost three ways: a rerun that
  replaced one still waiting for its turn dropped that one's events; the
  server handed the session a rerun before a script took the one before,
  and the session merged the two; and a run that a newer one replaced
  stopped before the callbacks of the events it brought. The browser's Stop
  and its departure still stop a run at once.
- Attempts sent at once at a local account no longer get one more of them
  checked than `blitnoi.auth.maxAttempts` allows before the lock: the
  account's failures are read under the lock that counts the attempts being
  checked.
- `POST /_blitnoi/control/sessions/end` writes its audit line before those
  of the sessions it ends.

On Windows, where the CI now runs the whole test suite:

- At its default address, the IPv6 wildcard, the server answers on IPv4
  too, `127.0.0.1` included, as Streamlit's does.
- A second server started on the port of a running one fails, as
  elsewhere: `SO_REUSEADDR` let it share the port without a word.
- A `file://` location with a drive letter, such as `file:///C:/data`,
  works for `blitnoi.ext.storage` and the session store.
- Text files are read and written in UTF-8 whatever the system's code page,
  and text written to a store keeps the app's ends of line.
- A script's last line ending with a semicolon is not displayed with CRLF
  ends of line either.
- `blitnoi init` writes its messages on a redirected output or a console
  without emoji, where it stopped at the first emoji.
- The media folders of servers that ended are deleted.

Also: wheels for Linux aarch64; serde_json 1.0.157, for RUSTSEC-2026-0649
and RUSTSEC-2026-0650; rustls 0.23.48; serde 1.0.230, as 1.0.229 was
yanked. The package is described as the website does, is marked
production/stable rather than pre-alpha, and takes Streamlit's
classifiers.

## 0.29.0 — 2026-12-03

The baseline moves from Streamlit 1.67.0 to 1.68.0.

Changes that may break an app or its tests:

- In AppTest, a change inside a fragment or a dialog reruns only that
  fragment or dialog, as in Streamlit 1.68, and elements are listed in page
  order.
- An invalid `server.xsrfCookieSameSite` stops the server, with
  Streamlit's message, where it fell back to Lax.
- Waiters count as cache hits in `cache_lookups`, and PIL images get new
  cache keys.

From Streamlit 1.68, ported: `with st.skeleton()` filling its slot, with
the previous run's content kept under the skeleton (session patch 0046),
`st.logo`'s pixel sizes and `icon_size`, `st.divider(gap=)`,
`st.columns(divider=)`, one-second steps on `st.datetime_input`, mixed int
and float sliders, `server.xsrfCookiePartitioned`, rotating directory
secrets, Snowpark Container Services connections, the global meta-skill
kept up to date, `at.bottom` and `at.echarts_chart`, and the smaller fixes.
Streamlit's new telemetry is not.

Fixed:

- A widget's callback is forgotten only after two complete runs of its own
  page without it. Runs of other pages counted, as did the change of page
  itself: in a multipage app, a callback of the main page that a value the
  browser still sent from it named, such as one calling `st.switch_page`,
  was no longer called after a visit to two other pages, and the main page
  ran instead. Streamlit keeps every callback for the whole session.

## 0.28.1 — 2026-12-03

Session protocol:

- A widget value larger than a frame (64 KiB) goes apart from its command,
  as a large element does the other way: the page stores it with
  `PUT /_blitnoi/blob/<scope>/<hash>`, under the session's credentials,
  then sends the command with a reference to it, and the script receives
  the value whole. A value is bounded by Streamlit's own limit,
  `server.maxMessageSize` (200 MB), and no longer by the 2 MiB of
  `pendingCommandBytes`. A custom component that returns a large value,
  such as the image of a diagram exported in base64, ended the session
  with "Connection error — Session protocol: resource_exhausted" from
  about 1 MiB, and could not be sent at all above 2 MiB (found in a
  production app). Negotiated through the
  `value_references` capability; the browser build (`blitnoi pack`) sends
  its values inline, as before.
- The pending limits (`pendingCommands`, `pendingCommandBytes`) count what
  the browser counts: the commands awaiting their outcome, by encoded
  length. The server also counted their decoded copy, about twice the
  bytes, and refused commands the page had let go of.
- A command the server cannot hold, beyond those limits or the process's
  memory budget, fails alone: its outcome is `rejected` with
  `resource_exhausted`, and the page says so ("Action rejected"). It ended
  the session. A value larger than the server takes at all is refused by
  the page before anything goes ("Action not sent").
- `blitnoi_protocol_values{outcome}` counts the values sent apart, and
  `blitnoi_protocol_commands` gains `refused` and `with_values`.

## 0.28.0 — 2026-11-27

Changes that may break an app or its tests:

- Only the app's own origin may show it in a frame: every response carries
  `Content-Security-Policy: frame-ancestors 'self'` and `X-Frame-Options:
  SAMEORIGIN`, where Streamlit, and Blitnoï up to 0.27.0, let any site
  frame the app and lay its page over it (clickjacking). A site that embeds
  the app, with `?embed=true` or not, needs its origin in the new option
  `blitnoi.security.frameAncestors`, or in `client.allowedOrigins`, which
  are added; `"*"` lets any page, as before
  ([Security](docs/security.md#response-headers)).

Security:

- Every response carries `X-Content-Type-Options: nosniff`, the page and
  the frontend's files included, which had it only for the files of
  `server.enableStaticServing` and the session's data.
- HSTS, for an app served over HTTPS without a proxy that sets it:
  `blitnoi.security.hstsMaxAge` (0, none, by default) and
  `blitnoi.security.hstsIncludeSubDomains`. It is sent only in answer to a
  request over HTTPS, TLS on the server or `X-Forwarded-Proto: https`.
- The guide says what the page reveals, licence notices, the digest of the
  frontend's build and the agent API's description, which a pentest reads
  as fingerprinting ([Security](docs/security.md#what-the-page-tells)).

Dependencies:

- `Cargo.lock` takes `wry` 0.58.2 for the Windows launcher's window:
  0.58.1 was yanked, which `cargo audit` refuses.

## 0.27.0 — 2026-11-26

Fixes:

- In the browser (`blitnoi pack`), an uploaded file no longer goes missing
  from the run that should see it. The Service Worker answered the upload
  before the page had passed the file on to Pyodide's worker, so the
  frontend's rerun could get there first and the script saw no file (in
  about a third of the browser test's runs). It now answers once the page has handed
  the file over, and fails the upload with a 503 if the page does not do
  so within 10 s.

Dependencies:

- `Cargo.lock` takes `zerocopy` 0.8.66. `uv.lock` takes the latest
  versions: patch and minor releases of the package's extras (`authlib`
  1.9.10, `sqlalchemy` 2.1.9, `plotly` 7.2.0, `python-multipart` 0.0.34),
  ruff 0.17.6, pylint 4.1.4, Playwright 1.65.2; `watchdog` 7, `av` 18 and 19 and
  `folium` 1.0 in the test and docs groups only.
- The Windows launcher's window (`--window`) takes `wry` 0.58 and `tao`
  0.38, whose breaking changes are in their Linux API only; tried on
  Windows. Their move to GTK 0.19 drops older duplicates from
  `Cargo.lock`.

## 0.26.0 — 2026-11-25

Memory and speed:

- Charts: Altair's schema converters, registries and compiled validators
  are cached per thread, and the built-in charts start from prepared
  templates, without changing pandas's global options.
- Dataframes: a run converts the same DataFrame to Arrow once, a data
  editor skips the copies that change nothing, and tables of 4,000 rows
  or more are written to Arrow directly.
- Sessions allocate less in Python (`__slots__`, lighter option closures,
  shallow cursor copies).
- The content store is sharded 16 ways and the session registries take
  read-write locks; anonymous requests and WebSockets are checked in Rust
  without the GIL. The content caches key on a 256-bit digest rather than
  the payload.
- Network: external payloads are Brotli-compressed ahead of an update,
  the WebSocket burst grows to 256 KiB, and the first page's JavaScript
  modules are compressed first, on two worker threads.

Code quality:

- ruff, pylint and mypy pass again over the package, the tests, the
  benchmarks and the examples; `logging.getLevelName(str)`, deprecated, is
  replaced by `getLevelNamesMapping()`.
- A browser test of sparsified tables waits for the tables themselves: it
  failed about one time in three.

Dependencies:

- `Cargo.lock` takes the latest versions compatible with Rust 1.95, patch
  releases for the most part; `wry` brings `dom_query` 0.30, reqsign
  `jiff` 1.0. `THIRD-PARTY-LICENSES` follows.

## 0.25.0 — 2026-11-24

Changes that may break a deployment:

- Streamlit's protocol and bundle are removed from what browsers get, as
  0.24.0 announced: Blitnoï serves the frontend built from Streamlit's
  sources and speaks its session protocol only
  ([The session protocol](docs/session-protocol.md)).
  `blitnoi.protocol.enabled` is removed: setting it, by flag, environment
  variable (`STREAMLIT_BLITNOI_PROTOCOL_ENABLED`) or config file, stops the
  server with an error naming the replacement. Rolling back means
  installing 0.24.0. Sessions 0.24.0 saved under Streamlit's protocol do
  not resume.
- `blitnoi.sessions.resumeOnReload` and its `blitnoi_session` cookie are
  removed, with the same error when the option is set: a reloaded page
  resumes its session by itself, through the identity the frontend keeps
  in the tab ([Durable sessions](docs/sessions.md#reloads-and-tabs)). The
  store (`backend = "store"`, `evictAfter`, `storeUrl`…) is unchanged.
  `blitnoi_session` stays a reserved name for `bn.ext.cookies`.
- The durable sessions' metrics appear with `backend = "store"` only, where
  `resumeOnReload` alone turned them on, and
  `blitnoi_session_resumes{source="memory"}`, which only the cookie fed, is
  no longer emitted. No metric is renamed.
- Exports always carry the frontend and the session `Snapshot` format;
  `blitnoi bundle` takes Streamlit's `LICENSE` and `NOTICES` from that
  frontend.
- `blitnoi pack` always packs the local session protocol: the shim no
  longer gives the frontend a WebSocket to `/_stcore/stream`, media URLs
  are always scoped to the session, and the Service Worker's
  `blitnoi-media` cache is gone. Packing needs the source-built frontend.
  A pack built before keeps working as it was built; a new pack deployed
  at the URL of an old one leaves the old one's open tabs without their
  media until they reload.
- Streamlit's WebSocket protocol is removed from the server too:
  `/_stcore/stream` answers 404, and `/_blitnoi/session` refuses with 400
  a handshake that does not offer `blitnoi.session.v1`. Removed with it:
  the socket loop of that protocol, its session store (pickled
  `session:<id>` entries, resumed by the session ID alone) and
  Streamlit's browser message cache. `global.minCachedMessageSize` and
  `global.maxCachedMessageAge` are accepted and have no effect
  ([Compatibility](docs/compatibility.md#things-that-differ)).
- Durable sessions go to the store as the session protocol's checkpoints
  only: a head at `session-v1-head:<id>` and data at
  `session-v1-data:<uuid>` ([Durable sessions](docs/sessions.md#deploying)).
  A resume the server refuses is answered 401, and the page starts a new
  session. `blitnoi.sessions.resumeAcrossVersions` is removed, with the
  same error when the option is set: a checkpoint resumes only in the
  version of the app and the build of the frontend that saved it.
- The durable sessions' metrics count checkpoints:
  `blitnoi_session_resumes{source="store"}` and the bytes `read` count
  restores, `blitnoi_sessions_too_large` counts the sessions ended for a
  checkpoint larger than `maxStateBytes`, and
  `blitnoi_session_resumes_refused` gains the checkpoint's reasons
  (`possession_required`, `incompatible_checkpoint`, `ownership_busy`,
  `checkpoint_unavailable`…; [the list](docs/sessions.md#metrics)).
  Evictions and resumes are no longer logged one by one.
  `blitnoi_websocket_messages_total` and `blitnoi_websocket_bytes_total`
  count the session protocol's frames.

Session protocol:

- One script reloads the page when a chunk fails to load, at any time,
  since a reload resumes the session: `RELOAD_ON_CHUNK_ERROR`, which was
  `RELOAD_ON_CHUNK_ERROR_RESUMABLE`. The start-only one of Streamlit's
  bundle is gone.
- Presigned object downloads are issued only with the `private-fresh` or
  `public` cache policy, now without a condition on the protocol.
- The frontend no longer falls back to Streamlit's protocol on
  `?blitnoi_protocol=legacy` (patch 0043).
- A rerun of the whole app stops the run in progress, which ends at its
  next command or pending await, as in Streamlit. Since 0.24.0, the
  session protocol made such a rerun wait for the run in progress to end.
  A fragment's rerun still waits for its turn, and commands keep their
  order.
- A page whose session expired tells its app again: the page that cannot
  resume its session starts a new one whose `Hello` names the session it
  gave up (`expired_session_id`), and that session's first run has
  `bn.ext.sessions.expired` and shows `blitnoi.sessions.expiredNotice`.
  Since 0.24.0, the new session could not be told from a first visit
  ([Expired sessions](docs/extensions/expired-sessions.md)).

Build:

- Streamlit's prebuilt bundle is gone, with its 62 patches on the minified
  chunks (`frontend/patches/*.toml`), `frontend/PATCHED` and
  `scripts/fetch-streamlit-frontend.py`. In a checkout,
  `scripts/build-session-frontend.py` builds the frontend, from Streamlit's
  pinned sources and the patches of `frontend/patches/series`, with Node
  24.21.0 and yarn through corepack; `blitnoi run` stops with a message
  naming that script until it has ([Building](docs/building.md)).
- `scripts/pin-streamlit.py <version>` pins a Streamlit release in
  `frontend/SOURCE`, its source archive and its wheel with their digests,
  where `fetch-streamlit-frontend.py <version>` did;
  `NOTICES_SHA256` and `LICENSE_SHA256` are dropped.
- Wheels carry one frontend, `blitnoi/_frontend_session`;
  `scripts/build-wheel.py` builds it when `frontend/build-session` is
  missing or stale. `scripts/docker/Dockerfile` builds it in a
  `node:24.21.0` stage ([Deploying](docs/deploy.md#a-container-image)).
- CI builds the frontend once, cached, and hands it to the test jobs; the
  release packages only it.

Benchmarks and compatibility:

- The benchmarks and `compat/` compare two frameworks, Streamlit and
  Blitnoï. `compat/run_playwright.py` has no `--frontend` and one list of
  expected failures; `bench/ui_latency.py` has no `--protocol`, and
  `--frontend DIR` serves another build of the frontend.
- The browser tests compare the frontend with Streamlit and with a
  reference recorded from the patched bundle before its removal.
- The parity tests, the Python server tests and `compat/run_e2e.py` speak
  the session protocol through a test adapter, `tests/session_socket.py`,
  which gives them Streamlit's `ForwardMsg`; media URLs, scoped to the
  session on Blitnoï, are compared by their order
  ([Parity testing](docs/parity.md)).
- The crate bench `websocket_output` and the ignored tests
  `benchmark_message_encoding`, `benchmark_cold_arrow_encoding` and
  `benchmark_arrow_reference_encoding`, which measured Streamlit's
  protocol, are removed.

## 0.24.0 — 2026-11-23

Session protocol:

- The session protocol is the default: `blitnoi run` serves the frontend
  built from Streamlit's sources and speaks Blitnoï's protocol, as
  `blitnoi pack` packs it. `blitnoi.protocol.enabled = false` serves
  Streamlit's bundle and protocol, until a later release removes them,
  before 1.0. A session saved under one protocol does not resume under
  the other: after the upgrade, a reload starts a new session. A checkout
  where the session frontend is not built serves Streamlit's, and says so.
- Under the session protocol, object storage issues presigned download
  URLs only with the `private-fresh` or `public` cache policy
  (`blitnoi.protocol.cachePolicy`); otherwise the server serves the
  object itself.
- A slider of a form with rules is marked in error on its thumb, which
  screen readers announce, rather than on its container.
- A run's frames that are ready together go in one write. Sent one by
  one, a run of more than ten frames waited for the network's
  acknowledgement after a pause of the user: through a network of 50 ms,
  a click on Streamlit's BI dashboard demo is answered in 76 ms instead
  of 105, as with the inherited protocol (75 ms).
- A payload above the inline limit and within a frame comes on the
  socket ahead of the update that references it, once per connection,
  to a browser that offers it (`pushed_content`), instead of a request a
  round trip later; the server still keeps one copy for every session.
  On `support-tickets-template`, through that network, a click is
  answered in 93 ms instead of 125, as with the inherited protocol, with
  5 KiB received where the inherited protocol receives 12.
- The replay journal drops what the browser has acknowledged, rather
  than keeping 30 seconds of the page's earlier versions: a session that
  was just used takes 132 KiB instead of 160 on `gdp-dashboard-template`
  and 236 KiB instead of 367 on `support-tickets-template`.
- A session keeps a block's kind rather than the whole decoded block,
  and a finished command's record no longer reserves the room of a
  decoded command: `demo-seattle-weather` takes 108 KiB per session
  instead of 137.
- The script's thread hands its elements to the session rather than
  ingesting them with the interpreter attached, which held up every other
  session's script; the connection ingests them. On two cores, a server
  of `gdp-dashboard-template` opens 124 sessions a second instead of 119
  (the inherited protocol, 128).

Compatibility:

- A row added in `st.data_editor` with a value its column's dtype cannot
  hold, such as a missing value in a boolean column, widens the column as
  in Streamlit, without pandas 3's `Pandas4Warning`.

Dependencies:

- `url` 2.5.9, for RUSTSEC-2026-0592.

## 0.23.0 — 2026-11-19

Compatibility:

- `streamlit.dataframe_util.convert_anything_to_pandas_df`, which
  `streamlit-pivot` imports: two of the three pages of Streamlit's BI
  dashboard demo failed without it.

Memory and speed:

- A rerun does less work and selection widgets allocate less; large
  Arrow tables are copied less often.
- Tables: a table's input is materialized once, styled tables allocate
  less, and absent display values go as Arrow nulls.
- Lazy dataframes project a page's columns before gathering its rows;
  maps serialize their points in bounded memory.
- The data editor labels numeric rows in one batch, and hashing a keyed
  index takes bounded memory.
- Cache keys hash scalars and NumPy arrays as a stream, and a large
  image's identity takes bounded memory.
- NumPy audio is converted as a stream; a plain PNG image is resized
  before it is encoded.
- Exports: an XLSX workbook writes its worksheet values as a stream and
  leaves out the snapshot assets it does not use; reports and workbooks
  convert only the visible Arrow columns.

Benchmarks:

- `bench/bench_apps.py` compares the frameworks on apps that the Streamlit
  team wrote (`bench/corpus.toml`: the four apps of `streamlit/demos` and
  four templates), run unchanged, with one user at a person's pace; each
  step checks that the frameworks showed the same page. Blitnoï takes
  part on both of its protocols, compared with each other app by app; a
  step counts its bytes as a browser with its cache receives them, and a
  crowd of sessions gives what an open session costs in memory.
  `bench/brief.py` makes one page of its results.
- `bench/bench_capacity.py` gives the users a server holds on those apps:
  a crowd of the same users grows by levels until the median interaction
  takes a second more than at rest.
- `bench_apps.py --network 50:20:5` runs the same comparison through a
  shaped network, each framework compressing as it does for a browser on
  another machine; `--rows` grows the dataset of an app that makes its
  own.
- A control, `streamlit-nodelay` (`--control`): Streamlit 1.67 with
  `TCP_NODELAY` on, which it leaves off. That one option explained most of
  what the benchmarks measured over HTTP: Streamlit's `index.html` goes
  from 24 to 1,429 requests per second with it, and its first page display
  from 531 to 130 ms.

Build and CI:

- `rust-toolchain.toml` pins Rust 1.100.0, whose clippy the code is held
  to; the extension built without its server no longer depends on
  `serde_json`.
- `scripts/check.sh` lints the launcher's Windows code, with its window,
  for `x86_64-pc-windows-gnu`.

## 0.22.0 — 2026-11-17

Changes that may break an app or its tests:

- Two defaults are Blitnoï's own, where they were Streamlit's. They change what
  goes on the wire, and nothing an app or its browser sees:
  `server.enableWebsocketCompression` is on, and
  `global.minCachedMessageSize` is 1,000 bytes instead of 10,000. A rerun
  of a dashboard that changes nothing takes 678 bytes both ways instead of
  17,455. By the default, a browser on the server's own machine, reached
  without a proxy, is not compressed for; the option set to `true`
  compresses for it too. A test that reads `metadata.cacheable` or
  `config show` sees the new values.
- `runner.postScriptGC`, which nothing read, is honored: what a run leaves
  is collected after it, and the heap of the loaded libraries is frozen
  (`gc.freeze()`), so `gc.get_objects()` no longer lists them. Set the
  option to `false` for the interpreter's own collections alone.
- A widget without a key that two complete runs in a row did not show is
  forgotten with its callback and `format_func`, where Streamlit keeps
  them for the session; keyed widgets, those of fragments, bound or
  persisted stay.
- `blitnoi run` raises the soft limit of open files towards the hard one,
  to 65,536 at most; programs the app starts inherit it.

Memory:

- A finished run's module is collected off its thread, in tens of
  microseconds instead of the 17 to 30 ms a collection of the loaded
  libraries takes: 60 sessions of an app showing 200,000 rows hold 211 MB
  instead of 812, and the stalls of the interpreter's own collections go.
- A connection no longer keeps the size of the largest message it sent:
  Blitnoï frames every WebSocket over HTTP/1.1 itself, writes a large
  message from the bytes the session holds, and an idle connection lets go
  of its buffers and its compressor. 300 sessions of an app showing a
  10,000-row table hold 112 MB instead of 269.
- A file of the bundle named after its content is kept compressed only: a
  server with one session open holds 67 MB instead of 96.
- A session no longer grows by a run's data each time a keyless widget's
  label or options change.

Network:

- Payloads of the session protocol, Arrow tables and chart specifications
  fetched over HTTP, go in Brotli or gzip, made once per content: a first
  load of a 10,000-row table takes 96 KB instead of 403 KB.

Speed:

- The writer of a connection is woken for what cannot wait, the end of a
  run first, not for each element: a rerun of a page of 5,000 texts costs
  the server 11.8 ms of processor instead of 25.8.
- A lazy dataframe registered again unchanged is hashed once per rerun,
  not twice.

In the browser (`blitnoi pack`):

- A multipage app starts again: since 0.20.0 the browser build's
  navigation did not take the tooltip of `st.Page(help=...)`, and showed an
  exception instead of the app. The stand-ins of the browser build are now
  compared with the server's functions, parameter by parameter, and a
  checkout's tests refuse a browser wheel of another version.

`bench/bench_wire.py` and `bench/bench_app_memory.py` measure the bytes on
the wire per phase and the memory per session, on both transports.

## 0.21.0 — 2026-11-17

Changes that may break an app or its tests:

- The favicon, `blitnoi version`, `blitnoi hello`, the messages shown on the
  page, the agent API and the MCP server name Blitnoï; a screencast is saved
  as `blitnoi-*.webm`, and a bundle without `--icon` takes Blitnoï's icon.
- The prefixes of `blitnoi.auth.publicPaths` open whole path segments, and
  the gate decides on the path as the router matches it, not decoded.
- An upload's path component must be a single name, and a storage key with
  a `.` or `..` segment is refused.
- `_blitnoi.run` takes the listening socket itself rather than its number.
- `blitnoi-delta` splits `checkpoint` into `capture_checkpoint` and
  `encode_checkpoint`.

Security:

- A download name with a control character, a quote or a backslash is
  percent-encoded, Content-Disposition always says `attachment`, and media
  responses carry `X-Content-Type-Options: nosniff`.
- On Unix the media spool is per user (`<temp>/blitnoi-media-<uid>`, 0700),
  and its lock file is opened without following a link.
- The proxy of `st.App` proves itself to its server with a secret before its
  forwarded address and Host are believed.
- The XSRF cookie is Secure behind an HTTPS proxy; tokens under 16 bytes
  are refused. The server warns when `/_stcore/metrics` is open with signing
  in required.
- An unknown LDAP username is answered as late as a wrong password.

Sessions and the process:

- A session ends whatever happens to its runs, a panicked run included, and
  a run stops when its session is dropped; a run's status message gives way
  to the shutdown.
- Checkpoints are encoded and restored in the blocking pool, off the runtime.
- A panicked store write, an expired session's resume token, a checkpoint
  restored for a connection gone and a batch cut short no longer leave
  state behind or lose messages; idle time uses the monotonic clock.
- `blitnoi run` waits two seconds for script threads that ignore the stop,
  then ends without finalizing Python.
- TLS handshakes run 512 at once at most; the launcher blocks signals while
  it starts the server and ends with a launcher that died early.

Build and CI:

- `rust-toolchain.toml` pins Rust 1.99.1; the workspace claims rust-version
  1.95, checked by `scripts/check.sh --msrv`.
- `cargo deny` holds the dependencies to `deny.toml`; the crates are
  `publish = false`.
- The wheels' extension is stripped: 24.5 MB instead of 28.9.
- CI runs on this repository and on GitHub (Linux, macOS, Windows), and
  GitHub's release workflow builds, smoke-tests and publishes the wheels.

## 0.20.0 — 2026-11-09

The baseline moves from Streamlit 1.66.1 to 1.67.0.

Changes that may break an app or its tests:

- `st.grid` is Streamlit's; Blitnoï's grid stays `bn.ext.grid`, and its
  AppTest accessor becomes `at.ext_grid`.
- `required` on `st.text_area`, `st.selectbox` and the date and time inputs
  is Streamlit's own; Blitnoï's form rules keep only the error state of a
  `validator` on them.
- Streamlit's cache metrics replace Blitnoï's overlapping ones.
- `AppTest.user` and `AppTest.context` replace `at.login()`, `at.logout()`
  and `at.locale`, removed with no alias.

From Streamlit 1.67, ported: the agent API over HTTP and its MCP endpoint,
`max_size` and `server.maxCacheDataSize` for `st.cache_data`,
`st.connection`'s default TTL, `st.echarts_chart` selections and Arrow
datasets, pixel-wide dialogs, `st.Page(help=)`, the selectbox icon,
feedback `bind`, and the smaller fixes.

Session protocol:

- A fragment rerun that carries a storage report asking a rerun runs the
  whole app again, keeping the browser's widget values; code outside the
  fragment sees the storage change.
- Reruns coalesced in the background keep a pending page navigation and the
  browser's cached message hashes.
- The browser evicts the oldest effect epoch past 1024 instead of failing
  with `effect_history_full`.
- A connection reserves 4 frames and 64 KiB of the global memory budget,
  where it reserved several times its journal, effects and commands.
- Deltas are encoded in one pass, run ends are found from the wire tags,
  session blobs and lazy sources are indexed: less work per rerun on large
  pages.

The documentation is published as a MkDocs Material site, with one page
per extension under `docs/extensions/`.

## 0.19.4 — 2026-10-29

Session protocol:

- A submission whose widget patch the server found stale no longer goes
  again with the values of a later interaction, nor after it: submitting
  Alice then Bob runs Alice, then Bob, each with its own values.
- Commands queued when a session's outcomes expired are recovered after a
  reconnection without a gap in their sequence; an accepted command whose
  result expired is reported as unknown instead of waiting forever.
- A browser that answers is no longer disconnected for want of
  acknowledgement while its commands wait on the rate limit, nor when an
  acknowledgement crosses a resynchronization.
- A large element sent apart (a 20 MiB Markdown) no longer faults the
  session after it was admitted, and a page with a large table can still be
  shown or resumed: its body is reserved once, not as part of every copy.
- The browser takes the node count and depth the server announces
  (`maxNodes`, `maxPathDepth`); pages with thousands of elements fetched
  apart, or of widgets, update without the quadratic work they cost on
  either side.

## 0.19.3 — 2026-10-28

- `bn.ext.server_state` with Redis: under `lock()`, reads come from Redis,
  so that an increment no longer overwrites another replica's when its
  message arrives late; an assignment compares with the value in Redis, and
  assigning the same value drops the key's expiry, as in the process; a
  change heard while a read waits for Redis is no longer undone by it.
- In-app snapshots: the fragments that follow a page's run are held to
  64 MiB in total, so that a fragment rerunning every few seconds no longer
  grows the page without end; past it, there is no page until the next full
  run.
- Built-in authentication: a password change, a reset and a sign-in made at
  once no longer write over one another; a reset or invitation link is no
  longer used up when the password could not be hashed; a file just under
  `server.maxUploadSize` uploads.
- Storage: a `with storage.open(url, "w")` block that raises discards what
  it wrote; an aborted `file://` write keeps the object it would have
  replaced; two `bn.connection` calls of one name with different URLs no
  longer share their cached reads.
- Session resumption: the expiry sweep no longer deletes a resume token
  renewed meanwhile; file and S3 checkpoint stores are swept every ten
  minutes or so, not only at start.
- `f.clear(args)` on a function that reads the locale clears the call in
  every locale; files written in place in `server.folderWatchList` folders
  are seen.

## 0.19.2 — 2026-10-23

- Under the session protocol, a widget value assigned through
  `st.session_state` larger than a frame (64 KiB by default), such as a
  long transcript put in a keyed `st.text_area`, no longer ends the session
  with `resource_exhausted` on every reload: the assignment's content
  travels by reference, as large elements do. An effect that cannot fit a
  frame even so fails its run, not the session.

## 0.19.1 — 2026-10-23

- The session protocol starts on pages that are not a secure context
  (plain HTTP from another host): the tab identity no longer needs
  `crypto.randomUUID()`, which such a page lacks and which left it blank.

## 0.19.0 — 2026-10-22

- **Baseline moved to Streamlit 1.66.1**, a patch release: Pillow 13
  allowed.
- `bn.ext.sessions.guard` runs a function before the form rules and the
  callbacks of every run that brings widget values: `end()` there ends the
  session before any callback, `st.stop()` skips them, and an exception
  fails closed.
- The 3D viewer (`bn.ext.occ_viewer`) shows a trihedron, a grid and shadows
  on request (`show_trihedron`, `show_grid`, `show_shadows`), and turns
  quickly to the toolbar's views instead of jumping to them.
- Three of Streamlit's end-to-end tests found flaky, under Streamlit as
  under Blitnoï.

## 0.18.11 — 2026-10-17

- **Baseline moved to Streamlit 1.66.**
- **Streamlit's own Playwright end-to-end tests run against Blitnoï**
  (`compat/run_playwright.py`), with the fixes they found in the server:
  - a new session for another address, after a sign-in or sign-out, and in
    bypass mode;
  - a submit button's click and its form's submit in one rerun;
  - the page's query string sent again when it repeats the last one sent;
  - only the last of the value-only reruns queued behind a run is run, and
    the debug disconnect is honored under the session protocol;
  - the skills for AI agents offered on the page, as Streamlit does.
- A sign-in keeps the TLS configuration another one cached meanwhile.
- Rust dependencies updated: pyo3 0.30, protox 0.10, opendal 0.59.4.
- Lint with ruff's preview rules, and fix what ty and mypy found.
- The benchmark campaign measured again against Streamlit 1.66, surviving
  Scalingo's refusals in the deployed runs.

## 0.18.10 — 2026-10-14

- A sign-out that clears `st.session_state` no longer brings back, after a
  reload, the widget values of the previous page, nor runs their callbacks
  in the emptied state; `bn.ext.sessions.end()` ends a session for good.
- The session frontend translates its remaining built-in texts.
- A dataframe takes the click that unchecks its last row.
- End-to-end tests can wait for the contents fetched apart, and texts
  computed once follow a change of language.

## 0.18.9 — 2026-10-13

- **Python 3.11 to 3.15**, free-threaded 3.15t included; orjson becomes the
  optional `fast` extra, so that Blitnoï installs on free-threaded Python.
- A tab clicked in a set that reruns no longer keeps a focus ring, and the
  arrow keys move between tabs again, in both frontends.
- Blitnoï's text alternatives removed, now that Streamlit 1.65's `alt`
  covers them; page margins and grids prepared for Streamlit 1.66.
- Background task timeouts and timer cleanup hardened; a session's entry
  kept when the server stops during its eviction; a shortened object read
  for what it holds; a shared value's followers told when it expires.
- A run's later output grouped into fewer flushes.
- Benchmarks beyond loopback (Scalingo, a slower network, a small server),
  and a technical report for users coming from Streamlit.

## 0.18.8 — 2026-10-09

- Under the session protocol the selectbox and multiselect open again: the
  session frontend's chunks no longer import each other in a cycle, and the
  build refuses a bundle with one.

## 0.18.7 — 2026-10-09

- **`bn.ext.occ_viewer`** shows pythonocc shapes in a three.js viewer and
  returns what is picked, meshing with pythonocc-core's
  `TopologyTesselator` when it has one ([3D viewer](docs/occ-viewer.md)).
- A session slot keeps its React key for its node's life; an annotated box
  whose bbox misses its corners by a rounding is kept.
- Stricter linters: every ruff rule, strict mypy and pylint's extensions;
  clippy's arithmetic lints; ESLint, oxlint and strict TypeScript for the
  frontend patches.
- An endurance test that keeps a crowd on Blitnoï for hours.

## 0.18.6 — 2026-10-08

With 0.18.0 to 0.18.5, numbered without a tag.

- **Running behind a gateway**: a signed identity, a control endpoint, an
  audit log, and a supervisor that has the script run once as a viewer it
  signs ([Gateway](docs/gateway.md)).
- **Frame-early delivery**: the reply painted in the frame after the click,
  and half the memory a session retains.
- The session protocol measured under packet loss on a deployed app; its
  handshake, acknowledgements and command throttling hardened; idle pages
  kept connected and failed content retried; a new session started when
  the stored one cannot be resumed, and the old page dropped; a proxy that
  refuses part of a burst of chunks survived.
- The resume cookie kept to the app's base path; a Styler's display values
  built at once.
- Cache invalidation and upload replacement made robust, and the paths an
  audit found fragile hardened.
- A Miri pass over the Rust code found no undefined behavior; two tests no
  longer leak.

## 0.17.0 — 2026-10-06

- The workspace held to clippy's restriction lints.
- The closer awaited at exit, so that no teardown outlives Python.

## 0.16.0 — 2026-10-06

- **Bitnoï renamed Blitnoï.**
- **Baseline moved to Streamlit 1.65.**
- **The session protocol**, an opt-in transport of Blitnoï's own built on
  state replication: snapshots, keeps, checkpoints, revision-bound chunks
  for lazy dataframes, complete media identities, Pyodide sessions, bounded
  update batches, its limits, metrics and benchmarks
  ([Session protocol](docs/session-protocol.md)).
- A `skip_validation` button submits past the browser's checks.

## 0.15.0 — 2026-10-03

- **New CLI commands**: `bitnoi hello`, `init`, `help`, `skills`, `docs` and
  `config show`, `run` without a script, and `llms.txt`.
- Streamlit imported as Blitnoï under `bitnoi run`, so that packages of
  components work.
- Page metadata for crawlers and link previews, cell tooltips in
  dataframes, an installable app manifest.
- Expired sessions and `bn.ext.end()`; the running functions counted in the
  metrics.
- Security: gaps of the gate, media, uploads, the ASGI proxy and the
  WebSocket closed; Secure cookies over HTTPS; `server.allowedHosts` held
  for every request; upload quotas; a security page
  ([Security](docs/security.md)).
- `maxSessions` held in bursts, resume tokens used once, shared cache and
  state fixed across replicas and short outages.
- Deploying an app, with a container image and reverse proxies
  ([Deploy](docs/deploy.md)).
- Lower memory and copies in compression, WebSocket frames, Arrow caches
  and object listings.

## 0.14.0 — 2026-10-01

- A compressed WebSocket message that fills the first buffer goes whole.
- The guides of the shared cache and of the shared state point to durable
  sessions for the state of several replicas.

## 0.13.0 — 2026-09-30

- `st.pdf` shows Streamlit's streamlit-pdf component.
- Examples of the shared cache and of the sessions connected, and a test
  of what every example of the extensions gives the page.

## 0.12.0 — 2026-09-30

With 0.11.1, numbered without a tag.

- The frontend bundle compressed as the server starts, so that the very
  first visitor gets the scripts in Brotli.
- The form rules' texts translated, and their summary spans the form.

## 0.11.0 — 2026-09-29

- **`bitnoi bundle`**: the app as an executable for Linux and Windows
  ([Bundle](docs/bundle.md)).
- **Observability**: run metrics, app metrics, traces and a JSON log
  ([Observability](docs/observability.md)).
- WebSocket compression with `server.enableWebsocketCompression`.
- The page reloads when a script chunk fails to load while it starts.
- Twelve frontend and server latency fixes: dataframe pages, interactions
  and revisions, slider geometry, delta bursts, Arrow references, focus.
- Faster data editor updates, chart columns and sparsified tables.
- The repository linted with ruff, pylint, mypy and bandit; an aggressive
  clippy pass; the Rust dependencies audited.

## 0.10.0 — 2026-09-26

- **The app in the browser** (spike): the native module built without the
  server, the app run from Pyodide, `bitnoi pack` for a whole app, media,
  downloads, uploads, data kept between visits, config, secrets, threads
  and multipage.
- **Export** of app pages as PDF and PNG, several pages in one PDF, and the
  tables of a page as an Excel workbook.
- A round of small gains: focus, compact density, session hooks, RTL
  pages, cache folder, each with two examples.
- `required="message"` dropped where Streamlit's `required` lands.

## 0.9.0 — 2026-09-23

- A dialog a callback opened in a fragment run is kept.
- Fewer copies everywhere: dataframe pagination, Arrow columns, Styler,
  component and binary buffers, hashing of bytes, images, files and arrays,
  snapshot export, storage writes and the object cache; downloads streamed
  from a single read.
- Sorted lazy pages served as slices of the sorted table again.
- Rust dependencies updated.

## 0.8.0 — 2026-09-23

With 0.6.0, 0.7.0 and 0.7.1, numbered without a tag.

- **Sign-in with managed passwords and an LDAP directory**, on pages that
  look like a form of the app ([Authentication](docs/authentication.md)).
- Blitnoï's commands carry Streamlit's docstrings, and containers and the
  session state show as Streamlit's repr does.
- A keyed widget reads one key of the session state, not all of them.
- Uploads, runs, the gate and connections bounded and hardened: upload URL
  requests, sessions that end with their connection, interrupted runs,
  account lockout, overload limit, pings of a tab taken over.
- Faster multiselect options, cached function parameters and cross-filters;
  the Arrow data Python made kept in the element.
- The LDAP client's TLS configuration kept for a minute, its CA file read
  again when rewritten.
- Thin LTO kept over fat, and benchmarks served with another interpreter's
  JIT.

## 0.5.0 — 2026-09-19

With 0.3.0 and 0.4.0, numbered without a tag.

- **Durable sessions**, which outlive a disconnection, a reload and a
  restart ([Sessions](docs/sessions.md)).
- **Image annotation**: a viewer draws, corrects and labels shapes on an
  image ([Image annotation](docs/image-annotation.md)).
- Forms with rules cleared on success, required fields marked, errors
  accessible.
- `/healthz`, and the reachable URLs named at startup.
- Apps run without protobuf, which only snapshots need.
- Uploads written without the lock every session shares, and stale
  placements kept from overwriting replacement files.
- The tests run under Miri; every element benchmarked.

## V200 — 2026-09-18 (0.2.0)

- **Baseline moved to Streamlit 1.64.**
- **Native asyncio**: a script awaits at top level, async callbacks,
  fragments, dialogs and pages, and cached `async def` functions
  ([Async apps](docs/async-apps.md)).
- **Background tasks**: a function run beside the app that reruns the
  session when it lands, can be stopped, restarted and bounded
  ([Background tasks](docs/background-tasks.md)).
- **Browser storage**: local storage and cookies.
- **A grid the viewer can rearrange**, and dashboards cross-filtered from a
  click in any view.
- `bitnoi --version` and `bitnoi version`; a script that imports Streamlit
  refused rather than served as an empty page.
- The sub-interpreter backend dropped.
- Faster streaming, reruns, charts from pandas columns and hashing of large
  bodies; orjson for Blitnoï's own JSON; pickle protocol 5.

## V150 — 2026-09-16 (0.1.0)

- **bitnae renamed Bitnoï**, with the notices of the Apache License 2.0 and
  a wheel that installs without a checkout.
- **Object storage** with `bn.ext.storage`: uploads, exports and stored
  objects served by ranges or presigned URLs
  ([Object storage](docs/object-storage.md)).
- **Shared cache**: `st.cache_data` through custom backends, Redis or a
  bucket ([Shared cache](docs/shared-cache.md)).
- **Shared state** between sessions with `bn.ext.server_state`, across
  replicas through Redis ([Shared state](docs/shared-state.md)).
- The frontend's built-in texts translated in the session's language.
- Config files read the first time an option is used, as Streamlit does.
- Parity checked on a corpus of popular open-source apps.
- New sessions turned away when the server cannot keep up; cancelled runs
  removed from the queue at once.
- A form refuses a submission its rules turn down; an image shown with its
  annotations.

## V100 — 2026-09-14 (0.1.0)

The first 100 commits, as bitnae.

- **A Rust server** for Streamlit's frontend: HTTP, the WebSocket and app
  sessions, on Streamlit 1.63's protobuf definitions.
- **Streamlit's API**: elements, widgets and session state, layouts, forms,
  dataframes and data editor, charts, media, uploads and downloads, caches,
  fragments and dialogs, chat, multipage apps, configuration, secrets,
  authentication, components v1 and v2, `st.App` and `AppTest`.
- **Free-threaded Python**, running as many scripts at once as there are
  cores.
- **The first extensions**: page margins, text alternatives, files on disk
  from `st.file_uploader`, static snapshots and HTML export, translation
  and locale formatting ([Extensions](docs/extensions/README.md)).
- Streamlit's end-to-end apps compared on Streamlit and bitnae.
- Benchmarks against Streamlit, with a ramp-up up to 10,000 users, and a
  backlog of 2,048 for bursts of browsers.
