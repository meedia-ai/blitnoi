# Functional specification: static snapshots of an app page

| | |
|---|---|
| Source request | [streamlit/streamlit#611](https://github.com/streamlit/streamlit/issues/611), "Export to standalone HTML file" |
| Related requests | [#11832](https://github.com/streamlit/streamlit/issues/11832) (Export to PDF), [#7722](https://github.com/streamlit/streamlit/issues/7722) (blank pages when printing), [#1157](https://github.com/streamlit/streamlit/issues/1157) (export a widget as embeddable HTML, closed) |
| Status | Delivered on 2026-09-14 ([Extensions](../extensions/static-snapshots.md)) |
| Date | 2026-09-12 |
| Baseline | Streamlit 1.68.0 (Python API, protobufs and frontend bundle as pinned in `frontend/SOURCE`) |
| Written against | Streamlit 1.63.0, where the behavior this document reports and the evidence in it were checked |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |

---

## 1. Summary

People build reports with Streamlit and then cannot hand them over.
Everyone who wants to see the result needs a running server, and a year
later neither the server nor the data it read may exist. What they ask for
is a **snapshot**: the page as the app showed it, in a form that anyone can
open in a browser, with no Python and no app server. Charts keep their zoom
and hover, tables keep their scrolling and sorting, and tabs and expanders
still open. Input widgets are frozen at the values the page had.

Streamlit's maintainers label the request "unlikely". The frontend that
Blitnoï serves, however, already contains an undocumented **static-app mode**.
That mode replays a recorded list of protobuf messages without a server and
disables every widget while it does so. Blitnoï already produces those
messages. Blitnoï adds:

- a `blitnoi export` command, which runs a script headlessly and writes a
  snapshot of one page;
- `AppTest.export()`, which writes a snapshot after a scripted scenario;
- `bn.ext.export.snapshot()`, which lets a viewer download the page they
  are looking at, through `st.download_button`.

A snapshot is written as a static site (a folder or a zip), which any static
web server can serve and which uses Streamlit's frontend byte for byte. It
can also be written as a single HTML file that opens from disk or from an
email attachment; that format needs a transformation of how the bundle's
modules are loaded (§7). Nothing changes for a Streamlit script, and the app
that `blitnoi run` serves stays byte-identical to Streamlit's (policy P-1 and
P-2).

---

## 2. Understanding the need

### 2.1 Demand signals

- The issue is one of Streamlit's oldest open requests. It was opened on
  2019-11-03 by djouallah and has 285 reactions (220 👍, 27 ❤️, 20 🚀, 18 👀)
  and 65 comments as of 2026-09-12. It is labeled `status:unlikely`.
- The opening post asks for a standalone HTML file that "any one can
  consume, you can even send it by email", as Kepler.gl and SandDance
  produce, instead of the PDF or Excel exports of BI tools. When the
  author was pointed to hosting on Heroku, he answered (36 reactions): "just
  standalone html that i sent by email, I find I get more success with this
  approach".
- Streamlit's product manager (asaini, 2021-02-24) asked why people prefer a
  file to a hosted app. The two answers are the core of the need:
  - claesenm (27 reactions) cites long-term availability and scale. A
    hosted app has to be maintained "over potentially prolonged periods of
    time", and hosting "does not scale well in terms of number of reports".
    He adds: "we do not necessarily seek a single all-encompassing file, the
    key benefit for us would come from not requiring a server component",
    and "even a restricted set of streamlit's features would go a very long
    way".
  - menewol (7 reactions) collects KPI data daily, weekly or monthly. It is
    reviewed on the same cycle, so there is no need for a server that is
    always up, only for generation on a schedule.
- Archiving: hayk-skydio (9 reactions) wants to "reference [plot results]
  years in the future, when the code for the app and interactive data may
  have changed dramatically", with "interactive plotly plots with the data
  baked in". Samreay wants "snapshots of specific days and inputs into a
  report archive".
- Interactivity matters more than the file format. ZGainsforth notes that
  in HTML "a plotly or altair plot … could remain dynamic". Samreay (5
  reactions) says that PDF "loses the functionality and interactivity that
  doesn't rely on server calls", such as zoom or hover, and so is no
  replacement. rlaugier says the same.
- Other contexts: isolated environments without Internet access
  (Danielsesva); engineering, which "_runs_ on exported reports"
  (connorferster); R Markdown users who push compiled HTML reports to an
  internal server (S-UP); the observation that Jupyter and Panel can do it
  (waterchinap, MarcSkovMadsen); and a viewer sending the developer a copy of
  the page when an error occurs (vroomzel).
- The maintainers' position (jrieke, 2023-02-10, 20 reactions) separates
  three asks:
  1. PDF: delivered as the "Print" item of the app menu, and improved in
     1.34 (sfc-gh-jcarroll, 2024-05-09).
  2. A standalone HTML file: "not planning to work on this since it's pretty
     much impossible engineering-wise to include all of a Streamlit app into
     a single HTML file".
  3. A "static" version of the app: "we might potentially work on this…
     We used to have that feature in an old version of Streamlit". The
     update of 2023-11-14 adds that it is not on the roadmap and that there
     is no plan for programmatic PDF export.
- Workarounds people use:
  - Samreay (2022-12-21) writes every element twice, to Streamlit and to
    datapane, and offers the datapane HTML through `st.download_button`.
    "The layouts don't necessarily match", some elements are missing, and
    sherry0429 reports that Plotly charts did not show.
  - Others use the SingleFile browser extension (Samreay), screenshots
    (gmatas-edison), a separate static report library with Streamlit-like
    calls (nsxydis), or another tool (Chartifact, danmarshall).
- #11832 (jrieke, 2025-07-01, 12 reactions) asks for an "Export PDF" menu
  item. It notes that the print dialog cannot be made to choose a PDF
  printer by default. That request is related but separate.

### 2.2 Who needs it

| Persona | Need |
|---|---|
| **Report author** (data scientist, analyst, engineer) | Share the result of an analysis with people who will not run code or log in to an app, in a form that looks like the app. |
| **Report recipient** (stakeholder, manager, reviewer, customer) | Open a link or a file with a browser only. Zoom into a chart, read a hover value, scroll and sort a table. |
| **Automation owner** (scheduled KPI reports) | Generate the report from a job, on a schedule, with no server running between reports, and know when generation failed. |
| **Record keeper** (regulated work, engineering records, publications) | Keep an immutable record that stays viewable for years, whatever happens to the app's code, data sources or Blitnoï version. |
| **App viewer** (user of a running app) | Download the page as they see it now, with the inputs they chose, to send it on or keep it. |
| **User in an isolated network** | View the report with no Internet access. |

### 2.3 Needs derived from the discussion

- **N1. Viewing without a server.** Viewing needs no Blitnoï, no Python and no
  app server. A static web server (intranet, object storage, a folder
  share with a web front) is acceptable to most people (claesenm, S-UP). A
  plain file is needed to send it by email (djouallah).
- **N2. The same rendering.** The snapshot looks like the app. This is what
  the datapane workaround fails at.
- **N3. Client-side interactivity kept, server interactivity frozen.**
  - Everything the browser does alone keeps working: chart zoom, pan, hover
    and legends; table scrolling, sorting and search; tabs, expanders,
    popovers; the sidebar.
  - Anything that needs a script run cannot work. Input widgets show their
    value and are visibly inactive.
  - Two interpretations are **rejected**:
    - *Running the app in the browser* (Python compiled to WebAssembly, as
      stlite does). That is a different runtime, with different package
      support and data access. It is a live app, not a record.
    - *Precomputing every combination of widget values.* The number of
      combinations explodes, and the scripts' side effects make it
      unsound.
- **N4. Self-contained and durable.**
  - The snapshot carries its data, its media and the frontend code it
    needs.
  - It does not depend on the app, its data sources, Blitnoï or Streamlit's
    servers to be viewed, now or in ten years.
- **N5. Headless, scriptable generation.**
  - A command or a function produces the snapshot with given inputs, on a
    schedule or in a pipeline.
  - It reports failure through its exit status.
- **N6. "Download this page" from a running app.** The snapshot reflects
  the viewer's session: the values they chose and the results they see.
- **N7. Report content apart from controls.** Many apps put their inputs in
  the sidebar, and a report often does not need them. This is the point of
  the datapane pattern. The minimum is to leave the sidebar out.
- **N8. Awareness of what the file contains.**
  - A snapshot holds everything the page received. That includes inactive
    tabs, collapsed expanders, every row of every table and the full data
    of every chart, not only what was visible.
  - Authors must know this before they send a snapshot outside their
    organization.
- **PDF is not this need.** Printing to PDF exists (§2.4) and loses the
  interactivity that the thread asks for (Samreay). A native PDF export is
  #11832 and is out of scope (§9, Q7).
- **Serializing the rendered DOM** (the SingleFile approach) is
  **rejected** as the main mechanism:
  - Streamlit's dataframes are drawn on a canvas, so their content would be
    lost.
  - Charts would lose their behavior.
  - Producing the file would need a headless browser.

### 2.4 What Streamlit 1.63 does today

Verified in the frontend bundle Blitnoï serves (`frontend/build`, Streamlit
1.63.0), in the vendored protobufs and in the installed Streamlit package.

**User-facing features:**

| Feature | What it does | Limits for this need |
|---|---|---|
| App menu, "Print" | Calls `window.print()` on the app's window, or on the embedding window when the app is in an iframe. The browser can print to PDF. | No interactivity. Only the active tab is printed. No programmatic use. |
| App menu, "Record screencast" | Records a video of the tab. | A video, not a document. |
| Dataframe toolbar | Downloads one table as CSV, unless `client.disableDataExport`. | One table at a time. |
| Python API and `streamlit` CLI | Nothing produces a static page. The Python package has no code that refers to `staticAppId`, `protos.pb` or `ForwardMsgList`. | — |

**The frontend's static-app mode** (in `static/js/index.*.js`). The mode is
not documented anywhere, and the program that produces its input is not
part of the open-source package:

- **Trigger.** When the page URL has a `staticAppId` query parameter, the
  frontend opens no WebSocket. It sends no `/_stcore/health` or
  `/_stcore/host-config` request. Its connection state goes to
  `STATIC_CONNECTING`, then `STATIC_CONNECTED`.
- **Asset base URL.** The frontend reads `localStorage["stStaticAssetUrl"]`.
  When storage is unavailable or the key is not set, it fetches
  `https://data.streamlit.io/static.json`, with a 5-second timeout, and uses
  its `static_url`, which it then stores under that key.
- **Messages.** It fetches `<static_url>/<staticAppId>/protos.pb`, decodes
  it as a `ForwardMsgList`, and hands each `ForwardMsg` in order to the
  normal message handler.
  - The `ForwardMsgList` message is in the vendored `ForwardMsg.proto`. Its
    comment reads: "used in static streamlit app generation in replaying
    all of the protobuf messages of a streamlit app".
  - On failure, it shows "Failed to retrieve static app protos. Please
    confirm the id is correct and try again. Given static app id: …".
- **Media.** `buildMediaURL` turns URLs that start with `/media` or
  `/app/static/` into `<static_url>/<staticAppId><url>`. Other URLs are used
  as they are.
- **Widgets.** The app passes `widgetsDisabled: … || connectionState !==
  CONNECTED` to the element tree, so every widget and every navigation link
  is disabled in static mode. The connection status indicator shows nothing
  in `STATIC_CONNECTED`.
- **Server actions.**
  - "Rerun" logs "Cannot rerun script when disconnected from server." and
    does nothing.
  - Back messages are dropped with "Cannot send message when server is
    disconnected".
  - `buildDownloadUrl` for `/media` URLs and the URLs of custom components
    (`/component`, `/_stcore/bidi-components`) call `requireServerUri()`,
    which throws "not connected to a server" when the page never connected.
  - Lazy dataframes (`Dataframe.lazy_data`) fetch their rows through a
    `backend_operation_request` back message, so they get no rows.

**The bundle itself:**

- It is made of ES modules. `index.html` loads `index.*.js` with
  `type="module"`, preloads 69 chunks (2.1 MB), and loads the others on
  demand with relative `import()` calls.
- It has 305 JavaScript files, and weighs 23.7 MB in total (8.9 MB with
  gzip). The largest chunks are Plotly (4.7 MB), deck.gl (2.7 MB) and the
  syntax highlighter (1.6 MB).
- Fonts, images and the worker are referenced relative to `import.meta.url`
  or from CSS.

**What Blitnoï has today:**

- `blitnoi run` serves the bundle, `index.html` included, unchanged from
  memory (`crates/blitnoi-server/src/assets.rs`).
- A `Session` sends its encoded messages to the connection and keeps no
  copy of the page (`session.rs`). Large elements that the browser has
  cached are sent as `ref_hash` references.
- `LocalSession`, which drives `AppTest`, collects the encoded
  `ForwardMsg`s of each run.
- Media files are kept in memory and served at `/media`. Callables given to
  `st.download_button` are run when the browser asks for the file.
- The `blitnoi` command has one subcommand, `run` (`python/blitnoi/cli.py`).

---

## 3. Goals and non-goals

### Goals

- **G1.** Produce a snapshot of one page of a Blitnoï app that anyone can view
  in a browser, with no Blitnoï, no Python and no app server.
- **G2.** Render it as the live page rendered. Keep what the browser does
  alone, and freeze what needs a script run.
- **G3.** Let snapshots be produced headlessly (command line and Python, for
  scheduled and scripted reports) and from a running app (the viewer's own
  page).
- **G4.** Make snapshots self-contained, durable and private. Viewing one
  calls no third-party service and no Blitnoï server.
- **G5.** Keep every valid Streamlit 1.63 script behaving and rendering exactly
  as on Streamlit.

### Non-goals

- Running the script in the browser, or widgets that change results in a
  snapshot.
- PDF or image export (#11832). Printing from the snapshot works as it does
  in the app.
- Navigating between the pages of a multipage app inside one snapshot. See
  §9, Q5.
- Rendering custom components (`components.v1`, `components.v2`, and
  `st.pdf`, which uses one) in a snapshot.
- A hosting service for snapshots.
- Importing a snapshot back into a running app.

---

## 4. Functional requirements

### 4.1 What a snapshot is

**FR-1. Content.** A snapshot of a page is:

- the messages that the page's browser applied, in order: those of the
  page's last complete run of the script, followed by those of the fragment
  runs completed since;
- with every element in full, never as a cache reference;
- with the media files that these messages refer to.

Viewing the snapshot therefore shows the page as its browser showed it at
the end of those runs: the same elements, layout, page title, icon, theme
and sidebar state.

The session keeps at most 64 MiB of these messages. A run that sends more
is not kept, and the page stays the previous one. Fragment runs that take
the page past that size, such as a fragment that reruns every few seconds,
drop it: until the next complete run of the whole page, there is none to
export (`export-no-page`).

**FR-2. Formats.**

| Format | What is written | How it is viewed |
|---|---|---|
| `site` | A folder: `index.html`, the frontend bundle byte for byte (`static/`, `favicon.png`, `manifest.json`, `NOTICES`), and the snapshot's data (`protos.pb`, media files, and the files of `/app/static/` that the page uses). | Served over HTTP or HTTPS by any static web server (nginx, `python -m http.server`, object storage, GitHub Pages). It cannot be opened from disk (`file://`). |
| `zip` | The `site` folder in one zip archive. | Unzipped, then as `site`. |
| `html` | One HTML file that contains everything. | Opened from disk, from an email attachment, or from any web server. |

In every format, the snapshot needs the network only for content that is
remote by nature (FR-12).

### 4.2 Command line

**FR-3.** A new subcommand runs a script once, headlessly, and writes a
snapshot of the page. `export` is not one of the Streamlit 1.63 CLI
commands, so the subcommand is allowed under policy A-8:

```
blitnoi export SCRIPT [-o OUTPUT] [--format {site,zip,html}] [--page PAGE]
                     [--query-string QS] [--no-sidebar] [--timeout SECONDS]
                     [--allow-errors] [--force] [CONFIG FLAGS] [-- SCRIPT ARGS]
```

| Option | Meaning | Default |
|---|---|---|
| `-o`, `--output` | Where to write. | `<script stem>-snapshot/` for `site`, `<script stem>.zip`, `<script stem>.html` |
| `--format` | The format of FR-2. Without it, the format follows `--output`: a name ending in `.zip` gives `zip`, `.html` or `.htm` gives `html`, and anything else gives `site`. | `site` |
| `--page` | The page to export, by its URL path name, as the browser asks for it (`--page sales`). | The main page |
| `--query-string` | The page's query string (`"region=EU&year=2025"`). The script sees it in `st.query_params`, and widgets with `bind="query-params"` take their values from it. | Empty |
| `--no-sidebar` | Leave the sidebar out (FR-11). | Sidebar included |
| `--timeout` | Seconds the run may take. | 300 |
| `--allow-errors` | Write the snapshot even when the script raised an uncaught exception. | Off |
| `--force` | Replace an existing output. | Off |

- Config flags, `.streamlit/config.toml`, environment variables and secrets
  are read as `blitnoi run` reads them. Arguments after `--` go to the
  script.
- The run is that of a session no browser sees, as in `AppTest`:
  - widgets have their default values, apart from those that the query
    string sets;
  - `st.context` has no headers and no cookies;
  - `st.user` is not logged in.
- An app that needs other inputs is exported with `AppTest` (FR-5), or by
  its viewers (FR-4).
- On success, the command prints one line: `Exported page "sales" of app.py
  to sales.zip (3.2 MB, 14 media files).` It also prints the warnings of
  FR-10 and FR-12.
- Exit status:

  | Status | Meaning |
  |---|---|
  | 0 | Written. |
  | 1 | The script raised an uncaught exception. Nothing is written without `--allow-errors`. `st.stop()` is not an error. |
  | 2 | Invalid arguments: unknown page, output exists without `--force`, missing script. |
  | 3 | The run exceeded `--timeout`. Nothing is written. |

```bash
# Every Monday at 07:00, this week's KPI report, to an intranet folder.
0 7 * * 1  cd /srv/kpi && blitnoi export kpi.py --query-string "week=$(date +\%G-W\%V)" \
             -o /var/www/reports/kpi-$(date +\%G-W\%V) --force
```

### 4.3 From a running app

**FR-4.** A new module, `blitnoi.ext.export`, provides the following
function. With `import blitnoi as bn`, the module is `bn.ext.export` (policy
A-2), and its docstring marks it as a "Blitnoï extension" (A-6):

```python
def snapshot(*, format: Literal["zip", "html"] = "zip", sidebar: bool = True) -> bytes
```

It returns a snapshot of the **calling session's current page**, in the
given format. The main use is as the data of a download button: Blitnoï calls
the function when the viewer clicks, and the file reflects the widget values
the viewer chose.

```python
import blitnoi as bn

region = bn.sidebar.selectbox("Region", ["EU", "US", "APAC"])
bn.plotly_chart(sales_figure(region))
bn.dataframe(sales_table(region))

bn.download_button(
    "Download this report",
    data=bn.ext.export.snapshot,  # called on click
    file_name=f"sales-{region}.zip",
    mime="application/zip",
    on_click="ignore",
)
```

- **Which page.** The snapshot reflects the last complete run of the page
  and the fragment runs completed since (FR-1), at the moment of the call.
  When a run is in progress, the snapshot is the page as it was before that
  run started. A snapshot never contains half a run.
- **Where it can be called.**
  - From a callable passed to `st.download_button`.
  - From a widget callback, for example to email or store the report. The
    callback then sees the page as it was before the interaction.
  - From any thread that the session's code started.
  - Called from the script's own code while it runs (including a
    fragment's), it raises an error: the page is not complete yet (FR-8).
- **Opt-in.** A session can make a snapshot only when
  `blitnoi.export.inAppSnapshots` is true (FR-15), because the session must
  then keep the page's messages.

### 4.4 From a test or a pipeline

**FR-5.** `blitnoi.testing.v1.AppTest` gains the following method. It is a
new method on one of Blitnoï's own objects (policy A-3); Streamlit 1.63's
`AppTest` has no `export` attribute (A-4), and the docstring marks the
method as a "Blitnoï extension" (A-6):

```python
def export(self, path: str | os.PathLike, *, format: Literal["site", "zip", "html"] | None = None,
           sidebar: bool = True) -> Path
```

- It writes a snapshot of the page after the last `run()`, and returns the
  path written.
- `format=None` follows the path, as `--output` does (FR-3).
- This is the way to export with widget values, session state or secrets
  that the command line cannot set.

```python
from blitnoi.testing.v1 import AppTest

at = AppTest.from_file("kpi.py", default_timeout=120)
at.secrets["db"] = {"url": "postgresql://reports@db/kpi"}
at.run()
at.selectbox(key="region").select("EU").run()
at.export("reports/kpi-eu.zip")
```

### 4.5 What the viewer of a snapshot gets

**FR-6. Rendering.**

- Given the same browser, viewport and theme, a snapshot renders the page
  as the live page rendered at the end of the runs of FR-1.
- There are two differences, both from the frontend's static mode:
  - Widgets have their disabled appearance.
  - There is no running or connection indicator.

**FR-7. What works and what is frozen.**

| Works in the snapshot | Frozen or inactive |
|---|---|
| Vega-Lite charts: tooltips, and zoom and pan where the chart allows it | Every input widget, button, form, `st.chat_input`, `st.file_uploader`, `st.camera_input` and `st.audio_input`: disabled, showing the value of the snapshot |
| Plotly charts: zoom, pan, hover, legend toggles and the mode bar's image download | Selections on charts and dataframes, and `st.data_editor` edits |
| deck.gl maps: pan and zoom; tiles need the network | `st.download_button` (disabled by the frontend) |
| Dataframes and tables: scrolling, sorting, search, column resizing, fullscreen, and CSV download unless `client.disableDataExport` | Page navigation: links are shown but disabled |
| Tabs, expanders, popovers, the sidebar, element fullscreen | Fragments with `run_every`: they show their last output |
| App menu: Print, Settings (light or dark theme), Record screencast | App menu items that need a server (Rerun) do nothing |
| Links, `st.html` content, `components.v1.html` | Custom components: replaced (FR-10) |

**FR-8. Errors in the app.** When the script raised an uncaught exception
and the snapshot is written anyway (`--allow-errors`), the exception shows in
the snapshot as it showed in the app, subject to `client.showErrorDetails`.

### 4.6 Content, privacy and durability

**FR-9. What a snapshot holds.**

- It holds all that the page's browser received: the content of every tab
  and every collapsed expander, every row of every dataframe, the full
  specs and data of every chart, the media, and the page's config and
  theme.
- It holds nothing else: no `st.session_state`, no secrets, no source
  code, and no other page.
- Fields that would reveal the server are replaced before they are written:

  | Field (in `NewSession`) | Written as |
  |---|---|
  | `main_script_path` | The script's file name, without its folder |
  | `initialize.session_id`, `script_run_id` | Fixed placeholder values |
  | `initialize.user_info.installation_id` | Empty |
  | `initialize.environment_info.python_version`, `server_os` | Empty |

**FR-10. Elements that cannot work in a snapshot.**

- **Lazy dataframes.** Their rows are fetched from the server as the
  viewer scrolls. In a snapshot they are embedded in full, as eager Arrow
  data, and render the same.
- **Custom components** (`components.v1.declare_component`,
  `components.v2`, `st.pdf`). Their frames load from the server. Each one
  is replaced, at its place, by a warning element with the text "This
  custom component cannot be shown in a snapshot."
- The command line and `AppTest.export()` print one warning per replaced
  component. `snapshot()` logs it in the server log.

**FR-11. Sidebar.** With `sidebar=False` or `--no-sidebar`, the elements
the script wrote into `st.sidebar` are left out. Page navigation, if any, is
also left out when it is shown in the sidebar.

**FR-12. Network use.**

- Viewing a snapshot makes no request to `data.streamlit.io`, to any
  Streamlit or Snowflake service, or to the Blitnoï server that produced it.
- The only other requests are those the page's own content makes: images,
  videos and iframes given as external URLs, YouTube videos, map tiles, and
  what `st.html` content loads.
- The command line and `AppTest.export()` list the hosts of the external
  URLs they find in the page: `Viewing this snapshot needs access to:
  www.youtube.com, a.tile.openstreetmap.org.`

**FR-13. Durability.** A snapshot contains the frontend it was made with.
Viewing it depends on no Blitnoï version and on no file outside the snapshot,
apart from FR-12. A snapshot made today stays viewable when Blitnoï, Streamlit
or the app change.

**FR-14. Reproducibility.**

- Exporting the same script with the same inputs and the same data twice
  gives identical files: the same bytes for `protos.pb`, the site's files,
  the zip (entries in a fixed order, with fixed dates) and the single HTML
  file.
- The only exceptions are the parts of the page that the app itself makes
  vary, such as the current time or random numbers.

### 4.7 Configuration

**FR-15.** A new option, `blitnoi.export.inAppSnapshots` (bool, default
`false`), controls FR-4. It follows policy K-1 to K-5.

- It is set like Streamlit's options (K-3):
  - in `config.toml`, as `inAppSnapshots = true` in a `[blitnoi.export]`
    table;
  - with the environment variable
    `STREAMLIT_BLITNOI_EXPORT_IN_APP_SNAPSHOTS`;
  - with the flag `--blitnoi.export.inAppSnapshots`.
- `st.get_option("blitnoi.export.inAppSnapshots")` reads it. It is not
  scriptable: `st.set_option` rejects it as Streamlit rejects its own
  server-side options (`config-option-not-scriptable`), because sessions
  must know from their first run whether to keep their messages (K-4).
- With the default, Blitnoï behaves exactly as without the extension (P-2).
  In-app snapshots are not an ambient extension (P-3): they stay off until
  the deployment sets the option.
- When it is true, each session keeps the encoded messages of its current
  page (FR-1), so that `snapshot()` can use them. The memory this costs is
  about the encoded size of the page, per session.
- The media files the page refers to are kept already, while the page shows
  them.
- The option has no effect on the command line and on `AppTest.export()`.

### 4.8 Validation and errors

**FR-16.** Invalid uses of `snapshot()` and `AppTest.export()` raise
`StreamlitAPIException`, with a stable kebab-case `error_id` (policy A-9).
No message suggests that the feature exists on Streamlit:

| Condition | Message | `error_id` |
|---|---|---|
| `format` is not an accepted value | ``` `format` must be one of 'zip', 'html', not <value>.``` (with 'site' too for `AppTest.export`) | `export-invalid-format` |
| `snapshot()` while `blitnoi.export.inAppSnapshots` is false | ```In-app snapshots are disabled. Set inAppSnapshots = true in the [blitnoi.export] table of .streamlit/config.toml to enable them.``` | `export-snapshots-disabled` |
| `snapshot()` from the script's own code while it runs | ```bn.ext.export.snapshot() cannot be called while the script runs: the page is not complete yet. Pass the function itself to st.download_button (data=bn.ext.export.snapshot), or call it from a callback.``` | `export-snapshot-in-script-run` |
| No run of the page has completed yet | ```There is no page to export yet: the app has not completed a run.``` | `export-no-page` |
| `snapshot()` outside any session (for example at import time in a plain Python process) | ```bn.ext.export.snapshot() must be called from a running app.``` | `export-no-session` |
| `snapshot()` where protobuf is not installed (it comes with the `testing` extra; nothing else in an app needs it) | ```bn.ext.export.snapshot() needs protobuf: install it with `pip install "blitnoi[testing]"` or `pip install protobuf`.``` | `export-no-protobuf` |

The command line reports its argument errors on standard error with status 2
(FR-3):

- `No page named "x". Pages: "", "sales", "costs".`
- `Output reports/kpi exists; use --force to replace it.`

### 4.9 Interaction with existing behavior

**FR-17. Download buttons.**

- `st.download_button` already calls a callable given as `data` when the
  viewer clicks, so `data=bn.ext.export.snapshot` needs nothing more.
- With `on_click="rerun"` (Streamlit's default), the rerun and the snapshot
  do not interfere: the snapshot is taken from the last complete state
  (FR-4). The documentation recommends `on_click="ignore"`.

**FR-18. Caching, fragments and dialogs.**

- An export run uses `st.cache_data` and `st.cache_resource` as any run
  does. A command-line export starts a new process, so its caches start
  empty unless `persist="disk"`.
- The last output of each fragment is included.
- A dialog that was open at the end of the runs is open in the snapshot.

**FR-19. Themes, menus and embedding.**

- The snapshot uses the app's configured theme. The viewer can switch
  between light and dark in Settings, as in the app.
- `client.toolbarMode` and `client.showSidebarNavigation` apply as they do
  in the app.
- A snapshot served under a path prefix works: all its URLs are relative to
  its own folder, and `server.baseUrlPath` plays no part.

---

## 5. Compatibility requirements

- **C-1. Streamlit scripts are unaffected** (policy P-1 and P-2).
  - A valid Streamlit 1.63 script cannot use `bn.ext.export`, call
    `AppTest.export()` or set `blitnoi.export.inAppSnapshots`.
  - Until the extension is used, `blitnoi run` serves `index.html` and the
    bundle byte-identical to the pinned bundle, sends byte-identical
    messages, and writes no new log line, warning or file.
  - This holds with `blitnoi.export.inAppSnapshots` on too: keeping messages
    happens on the server only, so `index.html` and the messages stay the
    same. Only a call to `snapshot()` produces new output (its bytes, and
    the log lines of FR-10).
  - `tests/test_streamlit_parity.py` and `compat/run_e2e.py` give the same
    results as before, with scenarios showing that the unused extension
    changes nothing (policy D-3).
- **C-2. Names** (policy A-2, A-3, A-8, K-1 and K-2).
  - The module lives under `blitnoi.ext` (`bn.ext.export`). Nothing is added
    to the top-level `st` namespace or to the `st.*` commands.
  - `export` is not a Streamlit 1.63 CLI command, so `blitnoi export` cannot
    shadow one (A-8).
  - `AppTest.export()` is a method on Blitnoï's own testing object (A-3).
  - The option lives in Blitnoï's `blitnoi.export` section. No option is added
    to Streamlit's sections, and no top-level `export` section is created
    (K-2).
- **C-3. Portability back to Streamlit** (policy A-7 and K-5).
  - A script that uses `bn.ext.export` fails on Streamlit with an
    `AttributeError` for `bn.ext`.
  - The documentation shows how to offer the button only on Blitnoï: test
    `hasattr(st, "ext")` and create the button only then.
  - Streamlit reports a `[blitnoi.export]` table in `config.toml` as "not a
    valid config option" and ignores it. The documentation says so.
  - `streamlit export` does not exist; snapshots are made with Blitnoï only.
- **C-4. The static-app mode is an internal contract of Streamlit's
  frontend.**
  - It is undocumented and may change or disappear in a later Streamlit
    release.
  - Blitnoï pins its bundle. When a new bundle is fetched,
    `scripts/fetch-streamlit-frontend.py` or a test checks that the
    markers it relies on are still there: the `staticAppId` parameter,
    `stStaticAssetUrl`, `protos.pb`, `ForwardMsgList`, and the media URL
    rewrite.
    *2026-11-24:* 0.25.0 removed the bundle and the fetch script: the
    frontend is built from source, and exports always carry the session
    `Snapshot` (no `ForwardMsgList`).
  - Snapshots already made are not affected (FR-13).
- **C-5. Convergence with Streamlit** (policy A-5).
  - If Streamlit ships an export or static-app feature, Blitnoï adopts its
    names and semantics, and writes snapshots that Streamlit's feature can
    read, when that is possible.
  - When the semantics are compatible, Blitnoï's names (`bn.ext.export`,
    `blitnoi export`, `AppTest.export`, `blitnoi.export.inAppSnapshots`) stay
    as aliases for at least one minor release, with a deprecation warning.
  - If Streamlit ships one of these names with a different meaning, for
    example a `streamlit export` command, Streamlit's meaning wins at the
    baseline upgrade (A-5, A-8), and the release notes describe Blitnoï's
    replacement.
- **C-6. Licenses.**
  - A snapshot redistributes Streamlit's frontend.
  - The `site` and `zip` formats include the bundle's `NOTICES` file.
  - The `html` format includes the same notices, in an HTML comment at its
    top.
- **C-7. Frontend tier** (policy F-1 and §5).
  - The served app is at Tier 0: everything the extension does in
    `blitnoi run` happens on the server, and the page and bundle it serves
    are unchanged.
  - Snapshots are the Tier 1 exception the policy states for `blitnoi
    export`: they are not served apps, so they carry their own
    `index.html`, with the inline script of §7.1 and, for the `html`
    format, the module rewriting of §7.2. Neither is ever added to what
    `blitnoi run` serves.
  - The `site` and `zip` formats keep the bundle files byte-identical. The
    `html` format keeps the code of each chunk and rewrites only its module
    and asset specifiers, and the one line of Vite's preload helper that
    resolves them (§7.2). No patch of Tier 3 is involved.
  - The inline script wraps `window.fetch` for one URL,
    `https://data.streamlit.io/static.json`, and nothing else. This is part
    of the Tier 1 exception: it keeps a snapshot from calling Streamlit's
    service (FR-12) and falsifies nothing the frontend reports, since a
    snapshot has no server to report to. No other browser global is
    overridden (policy "Rejected approaches").
  - The loader of the `html` format also answers the static mode's fetch of
    `protos.pb` with the embedded messages, and defines
    `window.__blitnoiURL`, which the rewired preload helper calls (§7.2).
    Both exist in the exported file only.
  - As the policy asks of Tier 1 (D-3), the snapshot's `index.html` and
    loader are tested against the pinned bundle (C-4, AC-2, AC-3, AC-18).

---

## 6. Documentation requirements

- **D-1.** The README's "Extensions" section (policy D-1) lists
  `blitnoi export`, `bn.ext.export.snapshot`, `AppTest.export` and
  `blitnoi.export.inAppSnapshots`, with the tier of C-7 and their status,
  and explains C-3.
- **D-2.** A guide, "Share an app as a report", covers:
  - the three ways to make a snapshot, with the scheduled job of FR-3 and
    the `AppTest` pipeline of FR-5;
  - the formats, and how to serve a `site` (`python -m http.server`, nginx,
    object storage);
  - the table of FR-7;
  - a prominent warning on FR-9: a snapshot holds all the data the page
    received, including inactive tabs and table rows that were not visible.
- **D-3.** The docstrings of `snapshot` and `AppTest.export` mark them as
  "Blitnoï extension" (policy A-6), and document their parameters, FR-4's
  timing rule and the errors of FR-16.
- **D-4.** The page on things that differ says that the static-app mode is an
  internal feature of Streamlit's frontend (C-4).

---

## 7. How snapshots can be delivered (non-normative)

This section records the constraints that shape implementation. It does not
prescribe a design, which belongs in a separate technical design document.

### 7.1 The `site` and `zip` formats: Streamlit's own static-app mode

The static-app mode of §2.4 does most of the work with no change to the
bundle. Blitnoï writes what the mode reads:

- **`protos.pb`**: a `ForwardMsgList` of the page's messages (FR-1), with:
  - each `ref_hash` reference replaced by the element it stands for, which
    the session knows when it sends the reference;
  - lazy dataframes filled with all their rows from the session's
    registered source;
  - custom components replaced (FR-10);
  - the fields of FR-9 rewritten;
  - the sidebar's deltas dropped for FR-11.
- **Media**: each `/media/<file>` and `/app/static/<file>` that the
  messages refer to, at the path the mode's rewrite asks for,
  `<static_url>/<staticAppId>/media/<file>`. The messages keep their URLs.

Two things stand between a plain URL and that mode. Both are handled by a
small inline script in the snapshot's own copy of `index.html`, which runs
before the bundle's module script:

- **The `staticAppId` parameter.** A recipient opens `…/report/`, not
  `…/report/?staticAppId=…`. The script adds the parameter with
  `history.replaceState`, so there is no reload. The frontend reads the
  parameter only when it connects, after the modules load.
- **The asset base URL.**
  - The mode takes it from `localStorage["stStaticAssetUrl"]`, or else from
    `data.streamlit.io`. That would be a call to Streamlit's service, which
    FR-12 forbids.
  - The script writes the key on every load. When storage is unavailable,
    the script answers the one request to
    `https://data.streamlit.io/static.json` itself, by wrapping
    `window.fetch` for that URL only.
  - Local storage is shared by an origin. Two snapshots opened at the same
    time on the same origin could read each other's value. So the base
    written is the same for every snapshot of an origin (the origin itself),
    and the snapshot's own path goes into the ID, for example
    `?staticAppId=reports%2Fkpi-2026-W37%2Fdata`.

The bundle files stay byte-identical. Only the snapshot's copy of
`index.html` differs, and `blitnoi run` serves the original. This inline
script is the Tier 1 exception of the extensions policy (C-7); the served
app never gets a `<script>` element.

**The hard limit of this channel.** Browsers do not load ES modules or run
`fetch` from `file://` pages: Chromium blocks both, and Firefox blocks
`fetch`. A `site` therefore needs a web server. Any static server will do,
but opening `index.html` from a disk, or from an email, fails.

**Fallback.** If a later bundle drops the static mode, the inline script
could replace `window.WebSocket` with a stand-in that replays the messages.
The frontend would then believe it is connected, so widgets would stay
enabled and change without effect. That is why the static mode is the better
channel while it exists. Such a stand-in overrides a browser global and
falsifies the connection state the frontend shows, which the extensions
policy rejects ("Rejected approaches"); the Tier 1 exception for snapshots
does not clearly cover it. Adopting it would need its own exception, stated
in this specification and reviewed against the policy.

### 7.2 The `html` format: one file that opens from disk

A single file must bring about 70 to 300 modules, fonts, a worker and the
data. The unchanged chunks import each other with relative specifiers
(`./protobuf.D2FOsaUI.js`) and locate their assets from `import.meta.url`.
Once modules are turned into `blob:` or `data:` URLs, those relative
specifiers no longer resolve, because these URLs have no path. Import maps
do not help either: their keys are resolved against the page's own URL.
This is what jrieke called "pretty much impossible". The options:

- **A. Rewire modules at export time.**
  - The exporter embeds the chunks the page needs, compressed and
    base64-encoded.
  - A loader in the file decompresses them (`DecompressionStream`) into
    `blob:` URLs. Before it creates each one, it rewrites the chunk's
    relative import specifiers and `import.meta.url` asset references to
    the other chunks' `blob:` URLs.
  - `protos.pb` and the media become `data:` or `blob:` URLs, which the
    media rewrite leaves alone.
  - The code of the frontend is unchanged, but its module wiring is not.
    The rewrite is mechanical and can be checked against the pinned
    checksums, but it must be re-verified for each bundle.
  - The rewrite applies to the exported file only, never to the bundle
    `blitnoi run` serves. It is the module rewriting that the extensions
    policy allows export artifacts under its Tier 1 exception (C-7).
  - Size: the whole bundle is 8.9 MB with gzip (about 12 MB in base64).
    Leaving out the lazy chunks of element types that the page does not use
    (Plotly, deck.gl, Graphviz, the syntax highlighter) should bring a
    typical page to a few megabytes, under usual email limits. This must be
    measured.
- **B. Serialize the rendered DOM in a headless browser.** This is rejected
  for §2.3's reasons: canvas dataframes, lost interactivity, and a browser
  dependency. It may serve a later PDF or image export (Q7).
- **C. Ship only `site` and `zip`.** This is honest but does not meet the
  email case of the opening post.

Option A was prototyped and ships (§9, Q1). What it builds, and where it
departs from the sketch above:

- Relative specifiers become bare names (`bnjs/<chunk>.js`), and the loader
  adds an import map from these names to the chunks' `blob:` URLs. The
  chunks import each other in cycles, so no chunk's text can hold another's
  `blob:` URL, while bare names resolve in any order.
- Vite's preload helper resolves the dependencies of a lazy chunk with
  `new URL(dep, import.meta.url)`, which fails against a `blob:` URL. Its one
  line asks the loader's `window.__blitnoiURL` first, which answers with the
  `blob:` URL of the chunk or stylesheet, or with an empty `data:` module for
  a chunk left out.
- The static mode fetches `<base>/snapshot/protos.pb`, a URL with a path, so
  the loader answers this fetch with the embedded messages, as it answers
  `static.json` (C-7).
- The bundle's media (fonts, images) become `data:` URLs in the chunks and
  stylesheets; the page's media, `data:` URLs in its messages. The bundle's
  own stylesheet is inline.
- Left out: the chunks that only Plotly, deck.gl, Graphviz or Mermaid need,
  when the page shows none of these elements; the fonts in formats older
  than woff2, which every browser that runs the frontend reads; Source
  Serif, unless a text or the theme asks for a serif font.
- Measured, for a page with a title, tabs, a line chart, a dataframe, an
  image and a button: 5.6 MB, of which 0.78 MB are the notices of C-6 and
  about 3 MB the fonts and images of the bundle. With every chunk, 11.6 MB.
- Checked from `file://` in Chromium and Firefox (AC-18). Safari (WebKit)
  was not checked: the test machine lacks its system libraries.

### 7.3 Server side

- The command line and `AppTest.export()` build on `LocalSession`, which
  already collects the encoded messages of a run.
- In-app snapshots need a session to keep the messages of its current page:
  - from the `new_session` of its last complete run of the page, through
    the fragment runs since;
  - dropped when a new full run starts.
- No page model or delta engine is needed. Replaying exactly what the
  browser applied reproduces what it shows, and the static mode feeds the
  messages to the same handler.

### 7.4 Suggested delivery order

1. `blitnoi export` and `AppTest.export()`, in the `site` and `zip` formats,
   with FR-9 to FR-14. The bundle is unchanged. This answers the scheduled,
   archive and hosting personas.
2. `bn.ext.export.snapshot()` and `blitnoi.export.inAppSnapshots`: the
   viewer's own page.
3. The `html` format, after a prototype of option A that measures sizes and
   checks Chromium, Firefox and Safari from `file://`.

---

## 8. Acceptance criteria

- **AC-1. Parity.**
  - `tests/test_streamlit_parity.py` and `compat/run_e2e.py` give the same
    results as before.
  - `blitnoi run` serves the same `index.html` bytes as before, with the
    option off and on.
  - With `blitnoi.export.inAppSnapshots = true`, the messages a browser
    receives are identical to those with the option off.
  - With the option off and no use of `bn.ext.export`, a run writes no new
    log line, warning or file.
- **AC-2. Site.**
  - `blitnoi export dashboard.py -o out/` exits with 0.
  - Served with `python -m http.server -d out`, the page shows the same
    elements as the live app.
  - A screenshot at the same viewport differs from the live page only in
    the widgets' disabled appearance.
  - The bundle files in `out/` are byte-identical to `frontend/build/`.
- **AC-3. No calls home.** While a snapshot of an app without external
  content loads and is used:
  - every request goes to the static server that serves it;
  - none goes to `data.streamlit.io`, and none goes to `/_stcore/*` or to a
    WebSocket.
- **AC-4. Interactivity.** In a snapshot:
  - zooming a Plotly chart changes its axis range;
  - clicking the second tab shows its content;
  - sorting a dataframe column reorders its rows.
- **AC-5. Frozen widgets.**
  - Clicking a slider or a button changes nothing.
  - No error dialog appears, and no back message is sent.
- **AC-6. Inputs.** `blitnoi export app.py --query-string region=EU` gives a
  page that shows the EU results, for a selectbox with
  `bind="query-params"`.
- **AC-7. Exit status.**
  - A script that raises gives status 1 and writes nothing.
  - With `--allow-errors`, it writes a snapshot that shows the exception.
  - A script that sleeps longer than `--timeout` gives status 3.
- **AC-8. Lazy dataframe.** A 200,000-row dataframe that the app sends lazily
  scrolls to its last row in the snapshot.
- **AC-9. Media.** `st.image`, `st.audio` and `st.video` with in-memory data
  play from the snapshot. `st.image` with a file under `static/` (with
  `server.enableStaticServing`) shows too.
- **AC-10. Custom components.** A page with a `components.v1` component gives
  a snapshot with the warning of FR-10 in its place, and the command prints
  one warning.
- **AC-11. Privacy.** The snapshot's `protos.pb` contains:
  - no absolute path of the script;
  - no session ID and no run ID of the server;
  - no installation ID.
- **AC-12. Reproducibility.** Two exports of a deterministic app, in each
  format, give byte-identical outputs.
- **AC-13. In-app.**
  - With `blitnoi.export.inAppSnapshots = true`, a viewer who picks "US" and
    clicks a download button with `data=bn.ext.export.snapshot` gets a zip
    whose page shows "US".
  - With the option off, the click raises `export-snapshots-disabled`.
  - `bn.ext.export.snapshot()` in the script body raises
    `export-snapshot-in-script-run`.
- **AC-14. AppTest.** After `at.selectbox[0].select("EU").run()`,
  `at.export("x.zip")` writes a snapshot that shows "EU".
- **AC-15. Same origin.** Two snapshots served by one server, opened in two
  tabs at the same time, each show their own page.
- **AC-16. Sidebar.** With `--no-sidebar`, a page whose widgets are all in
  the sidebar gives a snapshot without a sidebar.
- **AC-17. Durability.** A snapshot opens and works after Blitnoï and Python
  are uninstalled from the machine that serves it.
- **AC-18. Single file** (delivery step 3). The `html` snapshot of AC-2's app:
  - opens from disk in current Chromium, Firefox and Safari, with no
    network;
  - passes AC-4 and AC-5.
- **AC-19. Option.**
  - `inAppSnapshots = true` in a `[blitnoi.export]` table,
    `STREAMLIT_BLITNOI_EXPORT_IN_APP_SNAPSHOTS=true` and
    `--blitnoi.export.inAppSnapshots=true` each enable AC-13.
  - `st.get_option("blitnoi.export.inAppSnapshots")` returns the value set,
    and `st.set_option` on it raises `config-option-not-scriptable`.
  - Streamlit 1.63, given the same `config.toml`, reports the
    `[blitnoi.export]` table as not a valid option and runs the app.
- **AC-20. Names.** `bn.ext.export.snapshot` exists; `blitnoi` has no new
  top-level `st.*` name; the signature parity check passes with no
  allowlist entry for this extension, since it adds no parameter to a
  Streamlit command.

---

## 9. Open questions

- **Q1. Is rewiring modules (option A of §7.2) acceptable** under the
  principle of serving Streamlit's frontend unchanged?
  - Resolved by the extensions policy (§5, Tier 1): yes, for export
    artifacts only. They carry their own `index.html` and may include the
    inline script and module rewriting they need; the served app stays
    unchanged (C-7).
  - The recommendation is yes, for the `html` format only. The frontend's
    code stays the same, its module links are rewritten in the exported
    copy only, and `blitnoi run` is not affected.
  - The prototype measured sizes and browser support (§7.2): the file
    opens from `file://` in Chromium and Firefox; Safari is not checked
    yet.
- **Q2. Default format of the command.**
  - The recommendation is to infer it from `--output`, with `site` as the
    default. A folder is what static hosting wants, and `zip` is one flag
    away.
  - Revisit if `html` ships and proves robust, since it is what most people
    in the thread pictured.
- **Q3. Opt-in for in-app snapshots.**
  - Should sessions keep their page's messages only when
    `blitnoi.export.inAppSnapshots` is set, or automatically once an app
    uses `bn.ext.export`?
  - The recommendation is the explicit option. The memory cost per session
    is visible and predictable, and automatic activation would miss the
    first run of the first session.
- **Q4. Excluding elements other than the sidebar.**
  - A context manager (`with bn.ext.export.exclude(): ...`) could keep
    controls out of reports that put them in the main area, as in the
    datapane pattern.
  - The recommendation is to defer this until users of the sidebar option
    ask for it.
- **Q5. Multipage apps.**
  - The frontend disables navigation links in static mode, so one snapshot
    cannot navigate. Exporting every page as a separate snapshot, with an
    index page, is possible.
  - The recommendation is to defer this; `--page` covers one page per run.
- **Q6. Size limits.**
  - Should the exporter cap embedded dataframes (for example with
    `--max-rows`) or refuse snapshots above a size?
  - The recommendation is no cap, and a warning in the command's output
    above 100 MB. Cutting data silently would falsify a report.
- **Q7. PDF.**
  - Should a later step add `--format pdf`, which prints the snapshot with
    an optional headless browser?
  - This answers #11832 and the "programmatic PDF" question in the thread.
    The recommendation is a separate specification, built on the snapshot.
  - Specified on 2026-09-24 in [11832](speci_issue_11832.md): `pdf` and
    `png` formats, rendered by an optional headless Chromium.
- **Q8. Download buttons in snapshots.**
  - The frontend disables them, so their files are useless in a snapshot.
    Should the exporter still embed their data?
  - The recommendation is not to embed it: it keeps snapshots smaller and
    avoids shipping data no one can reach.
- **Q9. Dependence on the static-app mode.**
  - Relying on an undocumented frontend feature is a risk at each bundle
    upgrade.
  - The recommendation is to accept the risk, with the checks of C-4 and
    the WebSocket stand-in of §7.1 as a fallback. Proposing the mode's
    documentation upstream would lower the risk.
  - The stand-in falls under an approach the extensions policy rejects
    (§5, "Rejected approaches"). Relying on it would need an explicit
    exception in this specification (§7.1).

---

## Appendix A. Evidence

- **Issue #611.**
  - Opening post: djouallah, 2019-11-03.
  - Comments: djouallah (2019-11-15, 36 reactions), claesenm (2021-02-25,
    27), menewol (2021-02-24, 7), asaini (2021-02-24), hayk-skydio
    (2022-03-02, 9), ZGainsforth (2020-08-25), connorferster (2022-05-17),
    Samreay (2022-12-21 datapane workaround; 2023-03-12 on PDF and
    SingleFile, 5), jrieke (2023-02-10, 20; 2023-11-14, 11),
    sfc-gh-jcarroll (2024-05-09), nsxydis (2024-05-24), danmarshall
    (2025-10-08).
  - 65 comments in total, the last on 2025-10-08.
- **Issue #11832.** "Export to PDF" (jrieke, 2025-07-01, 12 reactions).
- **Streamlit 1.63.0 frontend bundle,** `frontend/build/static/js/`:
  - `index.ByR4Z2EF.js`:
    - the `ConnectionState` values `STATIC_CONNECTING` and
      `STATIC_CONNECTED`;
    - `checkStaticConnection()`, which reads the `staticAppId` query
      parameter;
    - the static loader: `stStaticAssetUrl`,
      `https://data.streamlit.io/static.json`, `<static_url>/<id>/protos.pb`,
      and the `ForwardMsgList` decoding;
    - `buildMediaURL` / `buildStaticUrl` for `/media` and `/app/static/`;
    - `widgetsDisabled: … || t !== $.CONNECTED`;
    - `rerunScript`, `sendBackMsg` and `requireServerUri` when not
      connected;
    - the "Print" menu item and `window.print()`.
  - `protobuf.D2FOsaUI.js`: `ForwardMsgList`.
  - `index.html`: the ES module entry, and 69 preloaded chunks.
  - Sizes: 305 JavaScript files; the bundle is 23.7 MB raw and 8.9 MB with
    gzip.
- **Vendored protobufs,** `crates/blitnoi-proto/proto/streamlit/proto/`:
  - `ForwardMsg.proto`: `ForwardMsgList`, whose comment mentions static app
    generation.
  - `Dataframe.proto`: `lazy_data`.
  - `BackMsg.proto`: `backend_operation_request`.
  - `NewSession.proto`: `main_script_path`, `session_id`, `installation_id`,
    `python_version`, `server_os`.
- **Installed Streamlit 1.63.0 package:** no code that produces a static
  app.
- **Blitnoï:**
  - `crates/blitnoi-server/src/assets.rs`: the bundle is served unchanged.
  - `crates/blitnoi-server/src/session.rs`: `Session` keeps no page, and
    `LocalSession` collects the messages of a run.
  - `python/blitnoi/_files.py` and `_media.py`: deferred download data.
  - `python/blitnoi/cli.py`: the only subcommand is `run`.

## Appendix B. Glossary

- **Snapshot:** a record of one page of an app, as its browser showed it,
  that can be viewed without a server.
- **Static-app mode:** the undocumented mode of Streamlit's frontend that
  replays a `ForwardMsgList` fetched from static hosting instead of
  connecting to a server.
- **`ForwardMsg` / `ForwardMsgList`:** the protobuf messages a server sends
  to the browser, and a list of them in one message.
- **Lazy dataframe:** a dataframe whose rows the browser fetches from the
  server as it scrolls, instead of receiving them all with the element.
- **Static web server:** any server that returns files as they are, with no
  application code: nginx, `python -m http.server`, object storage,
  GitHub Pages.
