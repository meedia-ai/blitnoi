# Examples of Blitnoï's extensions

These apps use what Blitnoï adds to Streamlit's API: keyword-only parameters
of Streamlit's commands, names under `bn.ext`, and options under `blitnoi.*`
(see [Extensions](../../docs/extensions/README.md)). Unlike
the other examples, they import `blitnoi` and run on Blitnoï only.

Two apps per extension, and a third where one joins two extensions:

| Extension | Example | What it shows |
|---|---|---|
| [Page margins](../../docs/specs/speci_issue_6336.md) | [`margins_dashboard.py`](margins_dashboard.py) | A dense dashboard: 16-pixel side margins, with Streamlit's minimal toolbar and theme paddings |
| | [`margins_presets.py`](margins_presets.py) | Side margins the viewer picks, set for each run by `st.set_page_config`, in pixels, px or rem, or `"auto"` |
| [Sparsified labels](../../docs/specs/speci_issue_5370.md) | [`sparsify_pivot_table.py`](sparsify_pivot_table.py) | A pivot table with a Styler, whose repeated row and header labels show once, for each value of `sparsify` |
| | [`sparsify_dataframe.py`](sparsify_dataframe.py) | A grouped `st.dataframe` whose row labels, and the grid lines inside a group, regroup when the grid is sorted, with a row selection |
| [Uploads on disk](../../docs/specs/speci_issue_904.md) | [`uploads_on_disk_path.py`](uploads_on_disk_path.py) | Uploaded files read from their path: pandas with `st.cache_data`, `zipfile`, and `sqlite3`, which needs a file |
| | [`uploads_on_disk_folder.py`](uploads_on_disk_folder.py) | A whole folder, its structure kept, shown by `st.image` and downloaded back, with the upload options |
| [Static snapshots](../../docs/specs/speci_issue_611.md), [PDFs and images](../../docs/specs/speci_issue_11832.md) | [`export_report.py`](export_report.py) | A report exported by `blitnoi export`, one file per region through the query string, or by `AppTest.export()`; as a PDF or PNG, both tabs and the method printed |
| | [`export_download.py`](export_download.py) | Buttons that download the page the viewer sees, as a zip file, one HTML file or a PDF, and its schedule as an Excel workbook |
| [Internationalization](../../docs/specs/speci_issue_1353.md) | [`i18n_catalogs.py`](i18n_catalogs.py) | A dashboard in English, French and German: gettext catalogs, the language picker, plurals, contexts for option labels, an amount formatted, a cached function that translates |
| | [`i18n_formats.py`](i18n_formats.py) | Numbers and dates formatted for six languages, Arabic written right to left, and Streamlit's own texts translated, the main menu's and the file uploader's too; the page's language in `<html lang>` and in the URL |
| [Form validation](../../docs/specs/speci_issue_7165.md) | [`forms_signup.py`](forms_signup.py) | A registration refused until it is complete: `required` with its own message, a widget's `validator`, the form's own for the dates, a "Start over" button that skips the rules, `clear_on_submit=True` clearing the form only once a submission is accepted, and the red asterisk of a required field |
| | [`forms_expense.py`](forms_expense.py) | Rules written once and used by a whole form, a claim checked across its fields, and what needs care: pills, an empty optional field, and a draft saved without checking anything |
| [Image annotation](../../docs/specs/speci_issue_875.md) | [`annotator_detections.py`](annotator_detections.py) | A model's boxes corrected on the frame they come from, in the image's own pixels, a color per label, a confidence that chooses them, and the result saved as COCO and YOLO |
| | [`annotator_review.py`](annotator_review.py) | A review queue in a form: edits sent with "Save", a polygon around the damage, a point that marks the gauge, one key per frame, and the last frame saved shown read-only |
| [3D viewer of pythonocc shapes](../../docs/specs/occ_viewer.md) | [`occ_viewer_inspect.py`](occ_viewer_inspect.py) | An assembly, built or uploaded as STEP, its parts in their colors: a click measures the face, edge or vertex it picks through `item.resolve()`, and the event gives the point and the normal. Needs pythonocc-core |
| | [`occ_viewer_check.py`](occ_viewer_check.py) | A design check that highlights the holes thinner than a drill through `st.session_state`, faces only, and a click that says whether a face passes. Needs pythonocc-core |
| [Files in object storage](../../docs/specs/speci_issue_10827.md) | [`storage_reports.py`](storage_reports.py) | A connection to a store: a report written by parts, read back with a `ttl`, listed, downloaded from the store itself, and deleted |
| | [`storage_uploads.py`](storage_uploads.py) | Uploads that go to the store as they arrive, read back from it by ranges by `st.image` and pandas, with their URL and key |
| [Shared state](../../docs/specs/speci_issue_10067.md) | [`server_state_board.py`](server_state_board.py) | A board every session shares: a locked read-modify-write, the viewers rerun without polling, and a fragment that follows a key of its own |
| | [`server_state_alerts.py`](server_state_alerts.py) | An alert that expires on its own, a list changed in place and `notify`, changes that rerun nobody, and `request_rerun()` |
| [Native asyncio](../../docs/specs/speci_issue_8488.md) | [`async_dashboard.py`](async_dashboard.py) | Three services, four metrics and one blocking audit in a single run: async fragments that keep the column they reserved, placeholders filled as the answers arrive, `asyncio.to_thread`, and a client cached for the session's loop |
| | [`async_chat.py`](async_chat.py) | An answer streamed by `await bn.write_stream`, its sources looked up at the same time and landing above it, an async callback, and a new prompt that interrupts the answer where it stands |
| [Cross-filtering](../../docs/specs/speci_issue_12395.md) | [`cross_filter_dashboard.py`](cross_filter_dashboard.py) | One chart and one table filtering each other: the chart is drawn first and follows the rows selected below it, and the metrics count what is left |
| | [`cross_filter_drilldown.py`](cross_filter_drilldown.py) | Four views that narrow one another, a slider that filters them all, a table in a fragment of its own with `scope="app"`, and the filters carried in the URL |
| [Browser storage](../../docs/specs/speci_issue_5105.md) | [`browser_storage_preferences.py`](browser_storage_preferences.py) | A chart's settings and an unsent note kept in local storage, back after a reload: one JSON value with its defaults, a note that expires a week after it was last touched, a placeholder until the browser's keys are in, and "Forget my settings" |
| | [`browser_storage_sign_in.py`](browser_storage_sign_in.py) | Signing in with a token in an `HttpOnly`, `SameSite=Strict` cookie the server sets, a consent banner answered by a cookie the page sets itself, and signing out, which removes the cookie |
| [Grid layout](../../docs/specs/speci_issue_11101.md) | [`grid_dashboard.py`](grid_dashboard.py) | Nine tiles placed by column and row, which the viewer drags and resizes once "Rearrange" is on: a static headline, the layout kept in local storage and back after a reload, and "Reset layout" |
| | [`grid_floorplan.py`](grid_floorplan.py) | A warehouse plan: zones at given columns and rows with empty aisles between them, which `st.grid` cannot place, redrawn by the viewer, two zones never overlapping, and "Back to the plan" |
| [Observability](../../docs/specs/speci_issue_9159.md) | [`observability_metrics.py`](observability_metrics.py) | An orders desk on two pages whose runs, cache and orders are counted: `bn.ext.metrics.registry()` with a counter by shop and a histogram of order values, beside Blitnoï's run metrics on `/_stcore/metrics` |
| | [`observability_tracing.py`](observability_tracing.py) | A slow report, traced: the cached query's miss and its own span, a call to another service, a warning whose JSON line carries the run's trace, and a run that fails on purpose |
| [Background tasks](../../docs/specs/speci_issue_6687.md) | [`tasks_search.py`](tasks_search.py) | A search that outlives the run: a new query supersedes the one running, `latest` keeps the rows on the page meanwhile, with progress, a Stop button and a timeout |
| | [`tasks_reports.py`](tasks_reports.py) | Four reports built at once, each in its own fragment and rerunning it alone, the decorator form, a failure shown as a value, and the caps that refuse a fifth task |
| | [`tasks_order_status.py`](tasks_order_status.py) | One order followed three ways, with [shared state](../../docs/specs/speci_issue_10067.md): a fragment polling every second, a background task that waits for a change with a growing delay, and one poller for every viewer; counters of the calls to the service and of the runs ([guide](../../docs/polling.md)) |
| [Durable sessions](../../docs/specs/speci_issue_6602.md) | [`sessions_form.py`](sessions_form.py) | A grant application in four steps that a reload brings back on the step it was on, every field showing what was typed |
| | [`sessions_workspace.py`](sessions_workspace.py) | Notes that go to a store when the tab is left alone and come back after a reload or a restart: a database connection excluded and opened again by `on_resume`, a toast on the resumed run, and "Save and leave" |
| [Accounts and sign-in](../../docs/specs/speci_issue_8518.md) | [`auth_roles.py`](auth_roles.py) | A report whose sections follow the viewer's roles: `require()` sends an anonymous viewer to the server's sign-in page and back, `has_role()` shows analysts the margins and administrators the accounts, and the sidebar changes the password and signs out |
| | [`auth_admin.py`](auth_admin.py) | The accounts page of an administrator: `admin_panel()` creates, invites, grants roles, disables, unlocks and ends sign-ins without ever knowing a password, and a tab lists where the viewer is signed in |
| [Focus](../../docs/specs/speci_issue_3899.md) | [`focus_search.py`](focus_search.py) | A search box with the cursor as the page opens: the table narrows as the viewer types, a category change reruns the script and leaves the focus where the viewer put it, and "Clear" gives the box a new key so it appears and takes the cursor again |
| | [`focus_dialog.py`](focus_dialog.py) | A dialog whose name field takes the cursor as it opens, and a note form whose first field has `focus=True` and `required=True`: submitted empty, the field in error gets the cursor back, the form's move after the widget's own |
| [Compact density](../../docs/specs/speci_issue_6867.md) | [`density_dashboard.py`](density_dashboard.py) | A wide operations dashboard on the compact density, with 16-pixel side margins, theme paddings and the minimal toolbar: eight metrics, two charts, a table and a sidebar of six widgets, the caption naming the density in force and what compact halves |
| | [`density_console.py`](density_console.py) | An incident console that shows each container compact trims, expanders, tabs, a form of five fields, a chat thread and columns, to run twice, with and without the flag, the `gap="large"` columns compacted like the others |
| [Session hooks](../../docs/specs/speci_issue_7688.md) | [`hooks_audit.py`](hooks_audit.py) | An audit trail of sessions: `on_start` records the arrival, its address and browser, `on_end` the departure with `ending` and how long the session lasted, the counts and the trail shown to every session |
| | [`hooks_resources.py`](hooks_resources.py) | A SQLite database per session, opened by `on_start` and closed by `on_end` after `last_seen` is written, the count of open databases across sessions, and a server that stops two minutes after the last tab closes |
| | [`hooks_online.py`](hooks_online.py) | The sessions connected, at the top of the page: `on_start` and `on_end` count them in `bn.ext.server_state`, and every tab that shows the count reruns when it changes, with no polling |
| [Right-to-left pages](../../docs/specs/speci_issue_552.md) | [`rtl_arabic.py`](rtl_arabic.py) | A sales dashboard whose texts are Arabic, served as `<html lang="ar" dir="rtl">`: the sidebar on the right, the labels right-aligned, the amounts and dates formatted for Arabic, and a caption on what the browser mirrors and what a chart library does not |
| | [`rtl_bilingual.py`](rtl_bilingual.py) | One app in English, Hebrew and Arabic from dict translations, whose page flips direction with the picker or with `?lang=he`, a table and a bar chart, and a paragraph the script lays out itself with `direction` |
| [Persistent cache folder](../../docs/specs/speci_issue_3018.md) | [`cache_persist_folder.py`](cache_persist_folder.py) | A two-second aggregation kept in a folder of the app's choosing: the option and its resolved path, the `.memo` files and their sizes, the time of each call before and after the disk, a "Clear" button and the `blitnoi cache clear` command that does the same |
| | [`cache_persist_home.py`](cache_persist_home.py) | An app installed where it cannot write, whose three datasets, one per tab, go to a per-user folder set by the environment variable, `~` expanded, with what happens without the option and how a relative path is resolved |
| [Shared cache](../../docs/specs/speci_issue_5849.md) | [`shared_cache_replicas.py`](shared_cache_replicas.py) | A three-second forecast computed once for two replicas: the process that computed it, the time each call took, the entries in the store, and "Clear this region", which reaches the other replica |
| | [`shared_cache_scopes.py`](shared_cache_scopes.py) | What is shared and what is not: an `st.cache_data` with a `ttl` in the store, an `st.cache_resource` in each process, a `scope="session"` cache in each session, and a function `blitnoi.cache.exclude` keeps local |

## Run them

From the root of the checkout, once `uv sync` has built Blitnoï:

```bash
python3 scripts/fetch-streamlit-frontend.py   # the frontend, with Blitnoï's patches
uv run blitnoi run examples/bn-ext/margins_presets.py
```

The patched frontend is what gives dataframes their sparsified labels. Some examples show
more with options, given as flags:

| Example | Run with |
|---|---|
| `margins_dashboard.py` | `--client.toolbarMode minimal --theme.paddingTop 16 --theme.paddingBottom 16`: Streamlit's theme paddings above and below the page, with no header over it |
| `uploads_on_disk_folder.py` | `--blitnoi.uploads.directory /tmp/blitnoi-uploads --blitnoi.uploads.spoolThreshold 0`: where the files go, and every upload written to disk as it arrives |
| `export_download.py` | `--blitnoi.export.inAppSnapshots true`: without it, the buttons are disabled |
| `i18n_formats.py` | `--blitnoi.i18n.translateBuiltins true --blitnoi.i18n.setHtmlLang true --blitnoi.i18n.queryParam lang`: Streamlit's own texts translated, the page's language declared, and `?lang=fr` in the URL |
| `storage_uploads.py` | `--blitnoi.storage.uploadChunkSize 8 --blitnoi.storage.uploadConcurrency 2 --blitnoi.storage.deleteOnRemove true`: how each upload travels to the store, and whether removing a file deletes its object |
| `server_state_board.py` | `--blitnoi.serverstate.minRerunInterval 0.5`: how often a burst of changes may rerun a session |
| `tasks_reports.py` | `--blitnoi.tasks.maxPerSession 2`: the two panels left over show how the app is refused a fifth task |
| `sessions_form.py` | `--blitnoi.sessions.disconnectedTtl 7200`: a reload keeps the form, for two hours |
| `sessions_workspace.py` | A store, as its docstring shows: `--blitnoi.sessions.backend store --blitnoi.sessions.namespace workspace --blitnoi.sessions.evictAfter 30`, with the store's URL and a signing key in the environment |
| `auth_roles.py` | Accounts made with `blitnoi auth --script … user add`, then `--blitnoi.auth.providers password`, as its docstring shows |
| `auth_admin.py` | A first administrator made with `blitnoi auth --script … user add root --role admin`, then `--blitnoi.auth.providers password --blitnoi.auth.required true` |
| `density_dashboard.py` | `--blitnoi.layout.density compact --client.toolbarMode minimal --theme.paddingTop 16 --theme.paddingBottom 16`: the gaps, the labels' space, the sidebar's padding and the insides of expanders, tabs, forms and chat messages halved, under Streamlit's 16-pixel top padding |
| `density_console.py` | `--blitnoi.layout.density compact`: run it twice, with and without, and compare |
| `hooks_audit.py` | `--blitnoi.sessions.disconnectedTtl 0`: a closed tab ends its session at once, and Ctrl-C ends the open ones with `shutdown` |
| `hooks_resources.py` | `--blitnoi.sessions.disconnectedTtl 0 --blitnoi.server.exitWhenIdle 120`: the server stops two minutes after the last tab closes |
| `hooks_online.py` | `--blitnoi.sessions.disconnectedTtl 0`: a closed tab leaves the count at once |
| `rtl_arabic.py` | `--blitnoi.i18n.defaultLocale ar --blitnoi.i18n.setHtmlLang true --blitnoi.i18n.setHtmlDir true`: the page served from right to left |
| `rtl_bilingual.py` | `--blitnoi.i18n.setHtmlLang true --blitnoi.i18n.setHtmlDir true --blitnoi.i18n.queryParam lang`: the direction follows the picker, or `?lang=he` in the URL |
| `cache_persist_folder.py` | `--blitnoi.cache.persistDir /tmp/blitnoi-cache-demo`: where the `.memo` files go |
| `cache_persist_home.py` | `STREAMLIT_BLITNOI_CACHE_PERSIST_DIR='~/.cache/blitnoi-demo'` in the environment, as its docstring shows |
| `shared_cache_replicas.py`, `shared_cache_scopes.py` | `--blitnoi.cache.backend custom --blitnoi.cache.storageManager cache_backends.folder:factory` and a namespace, with the signing key in the environment, as their docstrings show: two replicas, on two ports, sharing a folder |

A deployment sets them in `.streamlit/config.toml` instead, in
`[blitnoi.<section>]` tables:

```toml
[blitnoi.export]
inAppSnapshots = true

[blitnoi.i18n]
translateBuiltins = true
queryParam = "lang"
```

or in environment variables, such as
`STREAMLIT_BLITNOI_EXPORT_IN_APP_SNAPSHOTS=true`.

## The task examples

`tasks_search.py` and `tasks_reports.py` are worth watching rather than
reading: the page renders at once and fills in by itself, with no
`run_every` and no polling. In the search, keep typing while it works —
each change calls off the query running for the words before, and the rows
already found stay on the page. In the reports, stop one panel and watch the
other three carry on.

## The async examples

`async_dashboard.py` and `async_chat.py` await at top level, which needs a
Blitnoï entrypoint: `python -m streamlit run` reports a syntax error, and so
does Blitnoï with `--blitnoi.runner.nativeAsyncio false`. Both are worth
watching rather than reading: the dashboard fills its panels and metrics one
by one inside a single run, and the chat streams its answer while its sources
appear above it.

To see a run interrupted, slow the chat down ("Seconds per word"), ask
something, and ask something else before the answer ends: the first answer
stops at its next await, and the page says where it stopped. The
[async guide](../../docs/async-apps.md) covers the session loop, resource
scope and cancellation.

## The cross-filter examples

`cross_filter_dashboard.py` and `cross_filter_drilldown.py` are made for
clicking. In the dashboard, select a few rows in the table and watch the
chart *above* it follow in the same run, then click a bar and see the table
narrow while the chart still shows every city — a view is filtered by the
others and never by its own selection, which is what lets a click be taken
back. In the drill-down, narrow the region, then the channel, then brush the
weeks, and read the line at the bottom: it says what each view holds, and its
button clears the lot. The [cross-filtering
section](../../docs/extensions/cross-filtering.md) covers the selection
shapes, fragments and lazy sources.

## The grid examples

`grid_dashboard.py` is made for rearranging. Turn on "Rearrange", drag the
chart by the grip at its top onto the table, and watch the table move down
out of its way; widen the orders from the corner, then reload the page: the
tiles are where you left them, read back from local storage. Tab to a
handle and use the arrow keys for the same without a mouse. Narrow the
window below 640 pixels, and both examples stack their tiles in one column.
The [grid section](../../docs/extensions/grid-layout.md) covers the layout
format and the fallback for Streamlit.

## The catalogs

The internationalization examples read their translations from
[`locales/`](locales/), in gettext's layout:
`locales/<language>/LC_MESSAGES/messages.po`, next to the scripts. The other
examples do not use `bn.ext.i18n`, so the folder changes nothing for them.
Streamlit's own texts are translated in the context `blitnoi`, as
[`docs/i18n/blitnoi-builtins.pot`](../../docs/i18n/blitnoi-builtins.pot) lists
them.

## The stores

`storage_reports.py` and `storage_uploads.py` point their connections at a
directory of their own under the system's temporary folder, so that they run
with no bucket. A deployment names its store in
`.streamlit/secrets.toml` instead, and the scripts do not change:

```toml
[connections.reports]
url = "s3://acme-reports/kpi"
region = "eu-west-3"
access_key_id = "AKIA..."
secret_access_key = "..."
```

The [object storage guide](../../docs/object-storage.md) covers S3, MinIO,
presigned downloads and large uploads.

## Two replicas

The shared-cache examples are worth two servers, on ports 8501 and 8502,
started with the same options and the same signing key. Their store is
[`cache_backends/folder.py`](cache_backends/folder.py), a backend written
against Streamlit's cache storage interface that keeps its entries in a
folder, so that they run with no Redis and no bucket. A deployment selects
Redis or a bucket instead, and the scripts do not change: the [shared cache
guide](../../docs/shared-cache.md) covers them, and how to write a backend.

## Two tabs

The shared-state examples are worth two browser tabs on the same app: a
change made in one reruns the other. Several replicas share the state
through Redis, as the [shared state guide](../../docs/shared-state.md)
shows.

## Reload, restart

The session examples are worth a reload, and `sessions_workspace.py` a
restart: stop the server with Ctrl-C, start it again, and the page, which
reconnects on its own, finds its notes. The
[durable sessions guide](../../docs/sessions.md) shows the deployments.

## Export the report

`export_report.py` is not run but exported: the script runs once, headlessly,
and its page becomes a snapshot, which a web server serves, or, as one HTML
file, which opens from disk.

```bash
uv run blitnoi export examples/bn-ext/export_report.py -o report.html
uv run blitnoi export examples/bn-ext/export_report.py --query-string region=South -o south.zip
uv run blitnoi export examples/bn-ext/export_report.py -o report.pdf
uv run blitnoi export examples/bn-ext/export_report.py -o report.png
uv run blitnoi export examples/bn-ext/export_report.py -o report.xlsx
```

The PDF and the PNG are rendered by a headless Chromium
(`pip install "blitnoi[pdf]" && playwright install chromium`), in the report
layout: both tabs, one below the other, the method's expander open, and the
table's rows as text.

A test, or a scheduled job, exports each region with `AppTest`:

```python
from blitnoi.testing.v1 import AppTest

for region in ["North", "South", "East", "West"]:
    at = AppTest.from_file("examples/bn-ext/export_report.py").run()
    at.selectbox(key="region").select(region).run()
    at.export(f"reports/{region}.html")
```

## Checked

`tests/test_examples_bn_ext.py` runs every example with `AppTest`, and
checks what each extension gives the page.
| [Expired sessions](../../docs/specs/speci_issue_1628.md) | [`expiry_quote.py`](expiry_quote.py) | A freight quote whose viewer is told, by a toast of the option and by the script's own warning, that the session expired and the form starts over |
| | [`expiry_draft.py`](expiry_draft.py) | A report draft kept in local storage as it is typed, which the first run after an expiry offers to restore, and a first visit does not |
| [A run under way](../../docs/specs/speci_issue_10126.md) | [`stale_chat.py`](stale_chat.py) | A chat whose shorter answer clears the longer one's paragraphs with `bn.ext.end()` while slow sources are looked up, a checkbox to see the ghosts without it, and the spinner |
| | [`stale_wizard.py`](stale_wizard.py) | A three-step wizard whose steps do not overlap: `bn.ext.end()` in the step's container, `staleOpacity = 1` so that what comes back does not flicker grey |
| [The installed app](../../docs/specs/speci_issue_16157.md) | [`manifest_inspection.py`](manifest_inspection.py) | A site inspection checklist for the phone, installed as "Inspect" with a PNG icon and the theme color, opening standalone |
| | [`manifest_wallboard.py`](manifest_wallboard.py) | A warehouse wallboard installed from the desktop browser, opening full screen on a dark splash, with an SVG icon, refreshing itself every ten seconds |
| [The page's metadata](../../docs/specs/speci_issue_7648.md) | [`meta_report.py`](meta_report.py) | A public report whose shared link previews with its title, description and a chart image served below `_blitnoi/`, and what crawlers read, shown in the page |
| | [`meta_internal.py`](meta_internal.py) | An internal refund desk that asks robots not to index it, with a small preview card and no image |
| [Cell tooltips](../../docs/specs/speci_issue_7564.md) | [`tooltips_catalog.py`](tooltips_catalog.py) | A catalog whose products show their description and whose prices show their source on hover, as Markdown, from columns `column_order` keeps out of the grid |
| | [`tooltips_timeline.py`](tooltips_timeline.py) | A data editor whose relative dates show the exact time on hover, and whose comments show their author |
