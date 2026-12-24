<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/meedia-ai/blitnoi/main/docs/assets/blitnoi-anim-dark.svg">
  <img src="https://raw.githubusercontent.com/meedia-ai/blitnoi/main/docs/assets/blitnoi-anim.svg" alt="Blitnoï's logo" width="360">
</picture>

# Blitnoï

[![CI](https://github.com/meedia-ai/blitnoi/actions/workflows/ci.yml/badge.svg)](https://github.com/meedia-ai/blitnoi/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/blitnoi)](https://pypi.org/project/blitnoi/)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue)](https://github.com/meedia-ai/blitnoi/blob/main/LICENSE)
[![Docs](https://img.shields.io/badge/docs-blitnoi.dev-blue)](https://blitnoi.dev/docs/)

**More than Streamlit, on a Rust engine built for scale.**

Blitnoï runs Streamlit apps as they are written: the same Python API, the same
widgets, the same pages. Underneath, the server, the sessions and the
protocol are rebuilt in Rust, so that the app that served a team can serve a
crowd. On top, it adds what Streamlit's users have long asked for:
translations, static snapshots, accessibility, parallel runs.

```diff
- import streamlit as st
+ import blitnoi as st
```

```bash
pip install blitnoi
```

> Blitnoï covers nearly all of Streamlit 1.69's API. It is in beta: until
> 1.0, a minor version may change an extension's names or options
> ([Getting started](https://github.com/meedia-ai/blitnoi/blob/main/docs/getting-started.md)).

## A tribute to Streamlit

Streamlit made a data app as simple as a script: one Python file, run from
top to bottom, and a web page appears. Its API, its frontend and its
community set the standard. Blitnoï is built on that work, not against it:

- It serves **Streamlit's own frontend**, built from the sources of each
  release, with patches for its extensions and its name, over a
  [session protocol](https://github.com/meedia-ai/blitnoi/blob/main/docs/session-protocol.md) of its own.
- Its **specification is Streamlit's API**: the signatures, widget IDs,
  error messages and behavior, checked protobuf by protobuf against
  Streamlit itself.
- It shares Streamlit's **license**, Apache 2.0, and keeps Streamlit's
  copyright wherever it reuses its code or data ([NOTICE](https://github.com/meedia-ai/blitnoi/blob/main/NOTICE)).

Blitnoï changes what users never see, the runtime, and the name it shows:
where Streamlit names itself, the page names Blitnoï, with its own favicon,
and the framework's messages tell to run `blitnoi`; `blitnoi version` prints
Blitnoï's version, with the Streamlit API it has
([Compatibility](https://github.com/meedia-ai/blitnoi/blob/main/docs/compatibility.md)).

## Performance

On eight apps the Streamlit team wrote, served from the same files by
Streamlit and by Blitnoï, each server on two cores at 2 GHz, measured on
2026-12-23, Blitnoï 0.30.0 against Streamlit 1.69.0
([the method, and the details](https://github.com/meedia-ai/blitnoi/blob/main/bench/README.md#the-two-benchmarks-in-some-70-minutes)):

| | Blitnoï, compared with Streamlit |
|---|---|
| **A click**, near the server | Answered **3.7× sooner**, 1.1× to 14× by app |
| **A click through a network** of 50 ms, 20/5 Mbit/s | **2.2× sooner**, 1.2× to 4.1× by app |
| **The first page** | Ready **1.6× sooner**; 1.2× to 1.3× when the servers have four or eight cores |
| **A table of 100,000 rows**, through that network | **1.3 s**, against 14.6 s |
| **Users one server holds** on `gdp-dashboard-template` | **314**, against 17 |
| **300 users arriving**, ten a second, then leaving | **224** served before the p95 passes 1 s, 259 on free-threaded Python 3.15t, and no failure; Streamlit serves 17 (18 on 3.15t) and fails some 350 to 380 times ([over time](https://github.com/meedia-ai/blitnoi/blob/main/bench/README.md#the-two-benchmarks-in-some-70-minutes)) |
| **Server CPU** per interaction | **3.9× less** |
| **Bytes sent** per interaction, through that network | **8.4× fewer** |
| **Memory** per open session | No difference the measure can tell: 70 KiB against 110 on `gdp-dashboard-template`, 162 against 129 on `support-tickets-template` |

Under stress, on synthetic apps, measured on 2026-12-23 with the same versions
([all the results](https://github.com/meedia-ai/blitnoi/blob/main/docs/performance.md)):

| | Blitnoï, compared with Streamlit |
|---|---|
| **1,000 users**, 10 more each second, on a page with a widget of every kind | Keeps all 1,000 sessions, and serves 300 before the p95 passes 1 s, where Streamlit serves 25. On free-threaded Python 3.15t, serves all 1,000 with a p95 of 157 ms |
| **Widget interactions**, in an app of 17 widgets | **23× to 65× faster** at p95, from 1 to 100 users |
| **Reruns under load**, in a minimal app with 50 to 250 users | **8,700 to 11,600** per second, where Streamlit does 42 to 56 |
| **A crowded server**: one more interaction with 5,000 sessions open | **0.4 ms**, against 338 ms |
| **Cold page load** | App displayed up to **1.7× sooner** in nine apps of ten, 1.1× later in the tenth; first paint from 1.1× sooner to 1.5× later |
| **Static assets** | **7.2× to 109×** more requests per second, with 12× to 551× less CPU |
| **Startup** | Imports **2.4× faster**, ready 1.5× sooner |

The Rust server takes the HTTP, WebSocket, sessions and protobuf encoding
off the interpreter, which runs your script and nothing else. On
free-threaded Python, the scripts of several users run at once, on every
core. Your own code runs as fast as before: Blitnoï removes the overhead
around it.

## More than Streamlit

Blitnoï adds features that Streamlit's users have asked for, as
[extensions](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/README.md). They wait until a script or the
deployment asks for them: a Streamlit script behaves exactly as it does on
Streamlit.

| Extension | What it gives your app |
|---|---|
| [**Internationalization**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/i18n.md) | gettext catalogs, a language per viewer, numbers and dates in each viewer's format (CLDR), Streamlit's own texts translated, and right-to-left pages for the viewers who read that way |
| [**Static snapshots**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/static-snapshots.md) | `blitnoi export app.py -o report.html`: the page as a single file that opens from disk, with its charts still interactive; or `-o report.pdf` and `-o report.png`, every tab, expander and table row printed; or `-o report.xlsx`, one typed sheet per table |
| [**The app in the browser**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/app-in-the-browser.md) | `blitnoi pack app.py -o site/`: the app itself, live in the viewer's browser on Pyodide, served as static files with no Python and no app server |
| [**The app as an executable**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/app-as-executable.md) | `blitnoi bundle app.py -o dist/sales`: a folder, or one file, that runs the app on Linux or Windows with nothing installed, opened in the browser or in a window |
| [**Uploads on disk**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/uploads-on-disk.md) | `st.file_uploader(..., on_disk=True)` gives a path, for the libraries that need one, and large uploads stream to disk |
| [**Sparsified tables**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/sparsified-tables.md) | Multi-level labels shown once, as pandas prints them, in `st.table` and `st.dataframe` |
| [**Page margins and density**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/margins-and-density.md) | `st.set_page_config(margin_left=16, ...)`, and `blitnoi.layout.density = "compact"`, which halves the spacing inside the page, for dense dashboards |
| [**A run under way**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/run-under-way.md) | `bn.ext.end()`: a shorter step or answer clears the longer one's extra elements at once, instead of leaving them greyed out until the run ends; and the fading and the running man as options |
| [**The page's metadata**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/page-metadata.md) | `blitnoi.meta.title`, `description`, `image`...: a shared link previews with the app's title, description and image, and search engines index it, or not, as the deployment says |
| [**Cell tooltips**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/cell-tooltips.md) | `st.column_config.TextColumn(tooltip_field="Description")`: the pointer on a cell shows another column's value in its row, as Markdown |
| [**The installed app**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/installed-app.md) | `blitnoi.manifest.name`, `icon` and colors: the app installs on a phone's home screen, or from the desktop browser, under its own name and icon, and opens without the browser's bars |
| [**Form validation**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/form-validation.md) | `required` and `validator` on the widgets and on `st.form`: a submission is refused on the server, with an error after each field, and the page keeps what was typed |
| [**Focus**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/focus.md) | `st.text_input("Search", focus=True)`: the cursor is in the widget when the page, the dialog or the form appears |
| [**Image annotation**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/image-annotation.md) | `bn.ext.image_annotator` draws, moves and corrects boxes, polygons and points over an image, in the image's own pixels |
| [**3D viewer of pythonocc shapes**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/occ-viewer.md) | `bn.ext.occ_viewer`: CAD shapes in 3D, and the faces, edges and vertices the viewer clicks, given back as the sub-shapes themselves |
| [**Native asyncio**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/native-asyncio.md) | Delivered, Tier 0: top-level await, concurrent async fragments, async callbacks and streams, with prompt cancellation; [guide](https://github.com/meedia-ai/blitnoi/blob/main/docs/async-apps.md) |
| [**Background tasks**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/background-tasks.md) | `bn.ext.background_task`: a slow query or a model runs beside the app, and the session reruns by itself when it lands; [specification](https://github.com/meedia-ai/blitnoi/blob/main/docs/specs/speci_issue_6687.md) |
| **Parallel runs** | On free-threaded Python, as many scripts at once as there are cores |
| [**Shared cache**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/shared-cache.md) | `st.cache_data` shared by every replica, through Redis, a bucket or your own store, with signed entries: computed once, it survives restarts; and `blitnoi.cache.persistDir`, the folder of `persist="disk"` |
| [**Shared state**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/shared-state.md) | `bn.ext.server_state`: values every session shares, which rerun the sessions that show them when they change, across replicas with Redis |
| [**Object storage**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/object-storage.md) | Uploads straight to a bucket, stored files served by ranges or presigned URLs, and `blitnoi export -o s3://…` |
| [**Session protocol**](https://github.com/meedia-ai/blitnoi/blob/main/docs/session-protocol.md) | Blitnoï's own wire protocol and a frontend built from Streamlit's sources, the only ones it serves to browsers; reruns send what changed, reconnections and reloads resume without rerunning, payloads and media are fetched by content with an explicit cache policy |
| [**Cross-filtering**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/cross-filtering.md) | `bn.ext.cross_filter`: a click in any chart or table filters every other view of a dashboard, the ones drawn above it included |
| [**Browser storage**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/browser-storage.md) | `bn.ext.local_storage` and `bn.ext.cookies`: settings and drafts that survive a reload, read in the session's first run, and tokens in `HttpOnly` cookies the server sets |
| [**Grid layout**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/grid-layout.md) | `bn.ext.grid`: tiles placed by column and row, spanning several of each, which the viewer can drag and resize, with the layout as a value to store and give back |
| [**Session hooks**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/session-hooks.md) | `bn.ext.sessions.on_start` and `on_end`: what a viewer's arrival opens, their departure closes, with `st.session_state` still readable; `guard`, a check that runs before the callbacks of every interaction; and a server that stops once nobody is left |
| [**Durable sessions**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/durable-sessions.md) | A session outlives a lost connection, a reload of the page and a restart of the server: parked for as long as you choose, written to Redis or a bucket, and resumed with its widgets and `st.session_state`; and when a session did expire, the app knows it and can tell the viewer; [guide](https://github.com/meedia-ai/blitnoi/blob/main/docs/sessions.md) |
| [**Observability**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/observability.md) | `blitnoi.observability.metrics`: the runs by page and cause, their wait for a turn, the caches' hits and misses, the process, on `/_stcore/metrics`; the app's own Prometheus metrics beside them; a trace per run through OpenTelemetry; a JSON log; [guide](https://github.com/meedia-ai/blitnoi/blob/main/docs/observability.md) |
| [**Overload**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/overload.md) | `blitnoi.overload.maxWait` and `maxSessions`: a server that cannot keep up turns new browsers away, and the sessions under way keep answering |
| [**Behind a gateway**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/gateway.md) | `blitnoi.gateway.*`: the viewer a gateway signs becomes `st.user`, a supervisor starts, drains and replaces the processes, and an audit log records sessions, pages and identities |
| [**Accounts and sign-in**](https://github.com/meedia-ai/blitnoi/blob/main/docs/extensions/accounts-and-sign-in.md) | Viewers sign in with passwords the app manages, or with the company's LDAP directory or Active Directory, on a page the server serves: `st.user` and `st.logout()` as after `st.login`, roles, an admin panel, sign-ins the server can end, and a gate that serves nothing before signing in; [guide](https://github.com/meedia-ai/blitnoi/blob/main/docs/authentication.md) |

Always on, with nothing to ask for: a first visit whose script chunks a
proxy refuses in part, as a router with a short request queue does to the
ninety a page loads at once, reloads itself instead of staying blank, where
Streamlit's page stays blank until the viewer reloads it
([what differs](https://github.com/meedia-ai/blitnoi/blob/main/docs/compatibility.md#things-that-differ)).

```python
import blitnoi as bn

_ = bn.ext.i18n.gettext

bn.set_page_config(layout="wide", margin_left=16, margin_right=16)
bn.ext.i18n.locale_selector(_("Language"))
bn.title(_("Sales dashboard"))
bn.bar_chart(sales, alt=_("Monthly sales in 2025, peaking in December"))
```

Async extensions are controlled by `blitnoi.runner.nativeAsyncio` (default
`true`); `blitnoi.runner.currentEventLoop` (default `false`) opts plain async
streams into the session loop. Streamlit ignores the `[blitnoi.runner]` config
table and reports its options as invalid. For portable scripts, use
`async def main()` and `asyncio.run(main())`; top-level await needs Blitnoï.

New code writes `import blitnoi as bn`, and reaches the extensions under
`bn.ext`. A script meant for Streamlit too tests `hasattr(st, "ext")` first.

## Migrate in one line

1. Install Blitnoï: `pip install blitnoi`, with the extras the app takes from
   Streamlit, such as `blitnoi[auth]` ([Getting started](https://github.com/meedia-ai/blitnoi/blob/main/docs/getting-started.md)).
2. Change the imports:

   ```bash
   grep -rl "import streamlit as st" . | xargs sed -i 's/import streamlit as st/import blitnoi as st/'
   grep -rl "streamlit.testing" . | xargs sed -i 's/streamlit\.testing/blitnoi.testing/'
   ```

3. Run it as before: `blitnoi run streamlit_app.py` reads the same
   `.streamlit/config.toml`, secrets, `STREAMLIT_*` variables and flags as
   `streamlit run`.

What makes it safe:

- **The whole of Streamlit's stable API**: widgets, charts,
  dataframes and data editors, caching, fragments, dialogs, forms, multipage
  apps, custom components, `st.connection`, `st.login`, `st.App`, the
  agent API and its MCP endpoint, and `AppTest`
  ([Compatibility](https://github.com/meedia-ai/blitnoi/blob/main/docs/compatibility.md)).
- **Parity tests** run each script on Streamlit and on Blitnoï, through a
  series of widget interactions, and compare what the browser receives,
  message by message.
- **Streamlit's own end-to-end apps**, those of 1.69.0: of the 227 both
  run, 221 give the same pages. Four differ in the docstrings `st.help`
  shows, one in the texts and code of `blitnoi hello`, and one in the test
  harness alone, not in a browser ([Parity testing](https://github.com/meedia-ai/blitnoi/blob/main/docs/parity.md)).

## How it works

```
Browser     Streamlit's frontend, built from its sources with Blitnoï's patches
   │        HTTP and WebSocket, Blitnoï's session protocol
   ▼
Rust        tokio and axum: assets from memory, sessions, reruns,
   │        protobuf encoding, a scheduler for the scripts
   ▼
Python      runs your script, and nothing else
```

[Architecture](https://github.com/meedia-ai/blitnoi/blob/main/docs/architecture.md) tells why and how.

## License

Blitnoï is Copyright (c) 2026 meeDIA, released under the
[Apache License 2.0](https://github.com/meedia-ai/blitnoi/blob/main/LICENSE). [NOTICE](https://github.com/meedia-ai/blitnoi/blob/main/NOTICE) lists what comes from
Streamlit, and [THIRD-PARTY-LICENSES](https://github.com/meedia-ai/blitnoi/blob/main/THIRD-PARTY-LICENSES) the licenses of
the Rust crates compiled into Blitnoï. The frontend comes from the Streamlit
project and keeps its copyright and license notices.

Blitnoï is an independent project. It is not affiliated with, endorsed by, or
sponsored by Streamlit or Snowflake Inc. "Streamlit" is a trademark of its
respective owner.
