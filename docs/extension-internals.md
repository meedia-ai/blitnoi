# How extensions work

The [extensions policy](specs/extensions_policy.md) sets the rules every
extension follows; the [user guide](extensions/README.md) tells what each
one gives an app. This page tells how each reaches the page.

- **The frontend** is Streamlit's, built from its sources. An extension
  changes only what the server sends, adds a style to the page, ships a
  component, or, as a last resort, patches the frontend's sources.
- **The patches** are in `frontend/patches`: diffs of Streamlit's source
  tree, which `scripts/build-session-frontend.py` applies in the order
  `frontend/patches/series` gives before it builds the frontend
  ([Building](building.md)). The series gives each its category:
  `extension` for the extensions below, `protocol` for
  [the session protocol](session-protocol.md). They read Blitnoï's own
  protobuf fields (`crates/blitnoi-proto/proto/blitnoi`), numbered from
  1000, which Streamlit's frontend skips, and render exactly as Streamlit's
  without them.

*2026-11-24.* Up to 0.24.0, the extensions' patches were `.toml` files of
regular expressions that `scripts/fetch-streamlit-frontend.py` applied to
Streamlit's minified bundle, checked against `frontend/PATCHED`; 0.25.0
removed that bundle, the script and those files, whose changes the source
patches carry.

| Extension | Specification | How it reaches the page |
|---|---|---|
| [Page margins and density](extensions/margins-and-density.md) | [Page margins](specs/speci_issue_6336.md) and [density](specs/speci_issue_6867.md) | The options: a style in the page Blitnoï serves. The parameters: a style sent with the run. |
| [Grid layout](extensions/grid-layout.md) | [Grid layout](specs/speci_issue_11101.md) | Tiles that are `st.container`s with a key, placed by a style-only `st.html` with CSS grid; an arrangeable grid adds a component of `st.components.v2`, whose module ships with Blitnoï. No patch. |
| [Sparsified tables](extensions/sparsified-tables.md) | [Sparsified tables](specs/speci_issue_5370.md) | `st.table`: rules added to the table's Styler CSS. `st.dataframe`: a Blitnoï field that the frontend reads when it draws the grid's cells. |
| [Cell tooltips](extensions/cell-tooltips.md) | [Cell tooltips](specs/speci_issue_7564.md) | The column's position in the column config's JSON, which a patch of the grid reads to give each cell its `tooltip`, which the grid already shows. |
| [Focus](extensions/focus.md) | [Focus](specs/speci_issue_3899.md) | A Blitnoï field of the element, which the frontend's element renderer reads once, when the element mounts, to put the keyboard focus in the widget's first control. |
| [A run under way](extensions/run-under-way.md) | [A run under way](specs/speci_issue_10126.md) | `end()`: empty elements sent to those places, which the bundle hides. The options: a style in the page Blitnoï serves, whose custom properties a patch of the frontend's stale style reads. |
| [Form validation](extensions/form-validation.md) | [Form validation](specs/speci_issue_7165.md) | The server runs the rules in the run the submission triggers; each message is an error alert of the page, and a required widget's label ends with a red asterisk. Blitnoï fields have the frontend clear a form once its submission is accepted, mark the fields in error and required, and move focus to the first in error. |
| [Cross-filtering](extensions/cross-filtering.md) | [Cross-filtering](specs/speci_issue_12395.md) | Nothing: it reads the selections the elements already return, and gives each one the frame it draws. |
| [Uploads on disk](extensions/uploads-on-disk.md) | [Uploads on disk](specs/speci_issue_904.md) | The server only: the frontend uploads as it does. |
| [Files in object storage](extensions/object-storage.md) | [Files in object storage](specs/speci_issue_10827.md) | The server, which serves stored objects by ranges; with `blitnoi.storage.presignDownloads`, the browser fetches them from the store itself. |
| [Browser storage](extensions/browser-storage.md) | [Browser storage](specs/speci_issue_5105.md) | A Blitnoï field of the run's last message, whose operations the frontend applies to `localStorage` and `document.cookie`; `HttpOnly` cookies and removals by a `Set-Cookie` header of `/_blitnoi/cookies`. The browser reports back in a Blitnoï field of `BackMsg`. |
| [Image annotation](extensions/image-annotation.md) | [Image annotation](specs/speci_issue_875.md) | A component of `st.components.v2`, whose module and styles ship with Blitnoï and are served from it; nothing is loaded from the network. The image goes through the media store, as `st.image` sends it. No patch. |
| [3D viewer of pythonocc shapes](extensions/occ-viewer.md) | [3D viewer of pythonocc shapes](specs/occ_viewer.md), [guide](occ-viewer.md) | A component of `st.components.v2`, three.js bundled into its module, which ships with Blitnoï; nothing is loaded from the network. Each shape's mesh goes through the media store. Needs pythonocc-core, imported on the first call. No patch. |
| [Native asyncio](extensions/native-asyncio.md) | [Native asyncio](specs/speci_issue_8488.md), [guide](async-apps.md) | The script runner: a script that awaits runs on its session's event loop. No patch. |
| [Background tasks](extensions/background-tasks.md) | [Background tasks](specs/speci_issue_6687.md), [guide](background-tasks.md) | The server: the function runs beside the app, and the session reruns when it lands. No patch. |
| [Shared state](extensions/shared-state.md) | [Shared state](specs/speci_issue_10067.md) | The server: a change reruns the sessions that follow the key, keeping their widget values, as `st.rerun()` does. |
| [Shared cache](extensions/shared-cache.md) | [Shared cache](specs/speci_issue_5849.md) | Nothing: `st.cache_data` keeps its entries in a store instead of the process, and scripts do not change. |
| [Session hooks](extensions/session-hooks.md) | [Session hooks](specs/speci_issue_7688.md) | The server: the first run of a session runs `on_start`'s function, every interaction runs `guard`'s before the callbacks, its end runs `on_end`'s on a thread of the script runner, and a server without a session for long enough stops as on `SIGTERM`. Nothing reaches the page. |
| [Durable sessions](extensions/durable-sessions.md) | [Durable sessions](specs/speci_issue_6602.md) | The server: sessions go to a store and come back from it; a reloaded page names its session from the tab's `sessionStorage`, as the session protocol does. No patch of its own. |
| [Expired sessions](extensions/expired-sessions.md) | [Expired sessions](specs/speci_issue_1628.md) | The server: it knows, at the handshake, which session the browser named and did not get back. The notice is a toast. No patch. |
| [Internationalization](extensions/i18n.md) | [Internationalization](specs/speci_issue_1353.md) | On the server. With `blitnoi.i18n.setHtmlLang`, the page's `<html lang>`, and with `blitnoi.i18n.setHtmlDir`, its `dir="rtl"` for a right-to-left locale ([552](specs/speci_issue_552.md)). Streamlit's own texts follow the locale: those the server sends travel in fields the frontend already reads, and those in the frontend are looked up, by patches of its sources, in a per-session table the server sends. |
| [Static snapshots, PDFs, images and workbooks](extensions/static-snapshots.md) | [Static snapshots](specs/speci_issue_611.md), [PDFs and images](specs/speci_issue_11832.md), [workbooks](specs/speci_issue_12325.md) | The snapshot's own copy of `index.html` gets a script that replays the page; a PDF or PNG is that copy rendered by a headless Chromium, with a print stylesheet and the page's messages rewritten into existing fields (Tier 0). The app `blitnoi run` serves is unchanged. |
| [The installed app](extensions/installed-app.md) | [The installed app](specs/speci_issue_16157.md) | A web app manifest and the icon, served below `_blitnoi/`, and the `<link>` and `<meta>` elements of the page's head that name them. No script, no patch. |
| [The page's metadata](extensions/page-metadata.md) | [The page's metadata](specs/speci_issue_7648.md) | The page's `<title>`, and `<meta>` and `<link>` elements of its head; a preview file served below `_blitnoi/`. No script, no patch. |
| [The app in the browser](extensions/app-in-the-browser.md) | [The app in the browser](specs/wasm_spike.md) | A folder any static web server serves, where the app runs in the viewer's browser with Pyodide: the frontend speaks the session protocol, over a local transport, to a worker that holds Python, and a Service Worker serves media files and takes uploads. The frontend is the one `blitnoi run` serves; the native module is built without the server. Spike. |
| [The app as an executable](extensions/app-as-executable.md) | [The app as an executable](specs/speci_issue_1370.md), [guide](bundle.md) | The server only: a launcher starts `blitnoi run` with a standalone Python, on a free port of the loopback interface, and opens the page in the browser, or in a WebView2 window; the frontend is unchanged. |
| [Accounts and sign-in](extensions/accounts-and-sign-in.md) | [Accounts and sign-in](specs/speci_issue_8518.md) | The server: sign-in pages of Blitnoï's own below `/_blitnoi/auth/`, without any script, which set the cookie `st.login` sets; the browser is sent there as `st.login` sends it to a provider. The bundle, the protobufs and `index.html` are untouched. |
| [Observability](extensions/observability.md) | [Observability](specs/speci_issue_9159.md), [guide](observability.md) | The server: families added to `/_stcore/metrics`, spans exported by OpenTelemetry's SDK, lines on standard error. Nothing reaches the page. |
| [Overload](extensions/overload.md) | [Overload](specs/overload.md) | The server turns a new session away with HTTP 503 and `Retry-After`; the frontend tries again. |
| [Behind a gateway](extensions/gateway.md) | [Behind a gateway](specs/gateway_contract.md), [guide](gateway.md) | The server: assertions checked before the router, routes below `/_blitnoi/control/`, lines on standard error. Nothing reaches the page. |
| [The session protocol](session-protocol.md) | [The session protocol](specs/session_protocol.md), [guide](session-protocol.md) | The frontend built from Streamlit's sources with a patch series, and a wire protocol of Blitnoï's (Tier 4): elements and widgets are Streamlit's, built from source; the connection, dispatch and page tree are Blitnoï's. The only frontend and protocol Blitnoï serves to browsers since 0.25.0. |

## The grid layout

Nothing in Streamlit's frontend changes. The grid and each tile are
`st.container`s with a key, which Streamlit gives them as a CSS class, and a
style-only `st.html` in the grid and in each tile places them with CSS grid;
both styles are hidden. An arrangeable grid adds a component of
`st.components.v2`, hidden in the grid too, whose module ships with Blitnoï:
it adds the handles, shows a gesture as it goes, and reports the layout as
the component's state. Printing and static snapshots keep the layout the
styles give, without handles.

[New features](specs/new_features.md) evaluates the others specified,
in the order planned.
