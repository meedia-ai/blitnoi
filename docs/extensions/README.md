# Extensions

Blitnoï adds features Streamlit lacks, and only those: what Streamlit
does, Blitnoï does as Streamlit does, and its documentation is
[Streamlit's](https://docs.streamlit.io). A script that works
on Streamlit behaves exactly as it does there, whether or not extensions
exist, and an extension does nothing until a script or the deployment uses
it.

- **New parameters** of existing commands are keyword-only, come after
  Streamlit's, and default to Streamlit's behavior.
- **New commands, widgets and modules** live under `bn.ext`, a namespace
  Streamlit does not have, so that Blitnoï never takes a name Streamlit might
  later give another meaning.
- **New options** live under `blitnoi.`, as `[blitnoi.<section>]` tables in
  `config.toml`, and are set by environment variables and flags as
  Streamlit's are: `blitnoi.cache.backend` by `STREAMLIT_BLITNOI_CACHE_BACKEND`
  and `--blitnoi.cache.backend`. Streamlit warns that such an option is not a
  valid config option, and ignores it.

Every extension has a page of its own, with its parameters, commands and
options, and most have two examples in
[`examples/bn-ext`](../../examples/bn-ext/README.md). How each reaches the page
is in the developer guide: [How extensions work](../extension-internals.md).

## Layout and display

| Extension | What it adds |
|---|---|
| [Page margins and density](margins-and-density.md) | `margin_left` and `margin_right` on `st.set_page_config`, the `blitnoi.layout.marginLeft` and `marginRight` options, and `blitnoi.layout.density` |
| [Grid layout](grid-layout.md) | `bn.ext.grid`, `bn.ext.grid_layout`, `at.ext_grid` in `AppTest`, and the `blitnoi.layout.grid*` options |
| [Sparsified tables](sparsified-tables.md) | `sparsify` on `st.table` and `st.dataframe` |
| [Cell tooltips](cell-tooltips.md) | `tooltip_field` on every column of `st.column_config`: a cell shows, on hover, the value of another column in its row |
| [Focus](focus.md) | `focus` on the input widgets, the buttons and `st.chat_input` |
| [A run under way](run-under-way.md) | `bn.ext.end()`, which clears at once what the last runs left after a place of a container, and the `blitnoi.ui.*` options: the fading of stale elements, the toolbar's running indicator |

## Forms and data

| Extension | What it adds |
|---|---|
| [Form validation](form-validation.md) | `required` and `validator` on the input widgets, `validator` on `st.form`, `skip_validation` on its submit buttons, and the `blitnoi.forms.showRequiredMarker` option |
| [Cross-filtering](cross-filtering.md) | `bn.ext.cross_filter`: views over one frame, each filtered by the others' selections |
| [Uploads on disk](uploads-on-disk.md) | `on_disk` on `st.file_uploader`, `DiskUploadedFile` in `bn.ext.typing`, and the `blitnoi.uploads.*` options |
| [Files in object storage](object-storage.md) | `bn.ext.storage`, `destination` on `st.file_uploader`, `StoredObject` and `StoredUploadedFile` in `bn.ext.typing`, and the `blitnoi.storage.*` options |
| [Browser storage](browser-storage.md) | `bn.ext.local_storage` and `bn.ext.cookies`, `at.local_storage` and `at.cookies` in `AppTest`, and the `blitnoi.clientstorage.*` options |
| [Image annotation](image-annotation.md) | `bn.ext.image_annotator`, `ImageAnnotationState`, and `bn.ext.to_coco`, `to_yolo`, `from_coco` and `from_yolo` |
| [3D viewer of pythonocc shapes](occ-viewer.md) | `bn.ext.occ_viewer`, `bn.ext.OccShape`, `OccViewerState` and `OccItem`, `at.get("occ_viewer")` in `AppTest`, and the `blitnoi.occviewer.*` options |

## Running the script

| Extension | What it adds |
|---|---|
| [Native asyncio](native-asyncio.md) | Top-level `await` in the script, async fragments, callbacks and streams, on an event loop per session; the `blitnoi.runner.*` options |
| [Background tasks](background-tasks.md) | `bn.ext.background_task`: work that outlives a run, with progress, cancellation and superseding, and reruns the session when it lands; the `blitnoi.tasks.*` options |
| [Shared state](shared-state.md) | `bn.ext.server_state` and `bn.ext.request_rerun`, and the `blitnoi.serverstate.*` options |
| [Shared cache](shared-cache.md) | The `blitnoi.cache.*` options, `bn.ext.cache_storage` for a custom backend, and `cache_storage_manager` on `st.App` |
| [Session hooks](session-hooks.md) | `bn.ext.sessions.on_start`, `on_end` and [`guard`](../specs/session_guard.md), `bn.ext.sessions.ending`, and the `blitnoi.server.exitWhenIdle` option |
| [Durable sessions](durable-sessions.md) | The `blitnoi.sessions.*` options, `bn.ext.sessions`, and `at.resume()` in `AppTest` |
| [Expired sessions](expired-sessions.md) | `bn.ext.sessions.expired`, the `blitnoi.sessions.expiredNotice` option, and `at.expire()` in `AppTest` |

## Languages

| Extension | What it adds |
|---|---|
| [Internationalization](i18n.md) | `bn.ext.i18n`: gettext catalogs or dicts, each session's locale, plurals, numbers and dates formatted with CLDR, a language picker; the `blitnoi.i18n.*` options |

## Sharing and distributing

| Extension | What it adds |
|---|---|
| [Static snapshots, PDFs, images and workbooks](static-snapshots.md) | `blitnoi export`, `AppTest.export()`, `bn.ext.export.snapshot()`, the `pdf`, `png` and `xlsx` formats and their options, and the `blitnoi.export.*` options |
| [The installed app](installed-app.md) | The `blitnoi.manifest.*` options: the name, short name, icon, colors and display of the app installed on a home screen |
| [The page's metadata](page-metadata.md) | The `blitnoi.meta.*` options: the title, description, preview image, canonical address and robots' instructions that search engines and link previews read |
| [The app in the browser](app-in-the-browser.md) | `blitnoi pack`, its `--vendor-pyodide`, `--pyodide`, `--app-dir`, `--persist`, `--wheel`, `--package`, `--micropip`, `--micropip-no-deps`, `--sys-path`, `--prelude`, `--discover`, `--component` and `--bidi-component` options |
| [The app as an executable](app-as-executable.md) | `blitnoi bundle`, its `--app-dir`, `--name`, `--icon`, `--requirements`, `--package`, `--wheel`, `--index-url`, `--extra-index-url`, `--find-links`, `--python`, `--python-dist`, `--python-build`, `--target`, `--onefile`, `--window`, `--lock`, `--slim`, `--keep-pip`, `--include-secrets` and `--launcher` options; `server.port = 0`; `bn.ext.bundle.info()` |

## Operating

| Extension | What it adds |
|---|---|
| [Accounts and sign-in](accounts-and-sign-in.md) | The `"password"` and `"ldap"` sign-in providers, the gate of `blitnoi.auth.required`, `bn.ext.auth`, `blitnoi auth`, `at.users` in `AppTest`, and the `blitnoi.auth.*`, `blitnoi.users.*` and `blitnoi.ldap.*` options |
| [Observability](observability.md) | The `blitnoi.observability.*` options: the run metrics, traces of runs through OpenTelemetry, a JSON log, and a token for the metrics endpoint; `bn.ext.metrics` for the app's own metrics |
| [Overload](overload.md) | The `blitnoi.overload.*` options, and the `blitnoi_overloaded` and `blitnoi_refused_sessions` metrics |
| [Behind a gateway](gateway.md) | The `blitnoi.gateway.*` options: an identity a gateway signs on every request, the control endpoint of a supervisor, the ready file; `blitnoi.audit.enabled` and `bn.ext.audit.record` |
| [The session protocol](../session-protocol.md) | `blitnoi.protocol.*`: the protocol, its cache policies, media and checkpoint budgets and administrative limits; `bn.ext.lazy_source` for an external lazy dataframe source with an explicit revision |
