# Blitnoï's extensions

Blitnoï runs Streamlit's API, and adds to it in three ways, none of which
changes a Streamlit script until it is used:

- **keyword-only parameters** of Streamlit's commands, after Streamlit's own;
- **names under `bn.ext`**, with `import blitnoi as bn` (`st.ext` is the same);
- **options under `blitnoi.`**, in `.streamlit/config.toml` as
  `[blitnoi.<section>]` tables, or `STREAMLIT_BLITNOI_<SECTION>_<OPTION>`
  environment variables, or `--blitnoi.<section>.<option>` flags. A script
  cannot set them.

Always check a signature with `blitnoi docs st.<command>` or `blitnoi docs
bn.ext.<name>` before using it: the "Blitnoï extensions" section of a
docstring lists what Blitnoï adds to a command.

## Choose the extension before the workaround

| The user wants | Use | Instead of |
|---|---|---|
| Slow work (a query, a model, an API) that must not freeze the page | `bn.ext.background_task` | a thread, `time.sleep` loops, `run_every` polling |
| To follow a status that changes elsewhere | a background task that waits for a change, or one poller writing `bn.ext.server_state` | `@st.fragment(run_every=1)` |
| Values every viewer shares, updated live | `bn.ext.server_state`, `bn.ext.request_rerun` | `st.cache_resource` dicts and polling |
| Settings or drafts that survive a reload | `bn.ext.local_storage`, `bn.ext.cookies` | components that inject JavaScript |
| A wizard, a chat answer or a branch that shows fewer elements than the run before | `bn.ext.end()` at the end of the container | `st.empty()` placeholders, `time.sleep(0.1)` |
| Charts and tables that filter each other | `bn.ext.cross_filter` | hand-written selection plumbing |
| A dashboard the viewer rearranges | `bn.ext.grid` | `streamlit-elements` |
| Sign-in with passwords or LDAP, roles | `bn.ext.auth` and the `"password"` / `"ldap"` providers | streamlit-authenticator |
| A PDF, a PNG, an HTML file or an Excel workbook of the page | `blitnoi export app.py -o report.pdf`, `bn.ext.export.snapshot()` | screenshots, wkhtmltopdf |
| Several languages | `bn.ext.i18n` | dicts of strings |
| Files in S3, GCS or Azure | `st.connection(..., type=StorageConnection)` from `blitnoi.ext.storage` | boto3 by hand |
| The app's own Prometheus metrics | `bn.ext.metrics.registry()` | a second HTTP server |

## Background tasks

```python
import blitnoi as bn

task = bn.ext.background_task(slow_query, args=(params,), key="query")
if task.running:
    bn.info("Querying…")
elif task.done:
    bn.dataframe(task.result)
elif task.failed:
    bn.error(str(task.exception))
```

The run returns at once; the session reruns by itself when the task lands.
The same `key` returns the same task without calling the function again.
`supersede=True` restarts it when its arguments change, and `task.latest`
keeps the last result meanwhile. Inside the function, call
`bn.ext.task_cancelled()` in loops and `bn.ext.task_progress(fraction, text)`
to report progress. A task returns data; it never draws (`st.*` commands
raise there).

## Shared state

```python
state = bn.ext.server_state
if "board" not in state:
    state["board"] = load_board()
bn.dataframe(state.board)  # this session follows "board"
with state.lock("board"):  # read, change, write
    board = state.board.copy()
    board.loc[42, "owner"] = bn.user.email
    state.board = board  # reruns the other sessions showing it
```

A value equal to the current one reruns nobody. Assign a new object; never
mutate the shared one in place.

## Browser storage

```python
ls = bn.ext.local_storage
if not ls.ready:  # the browser's keys arrive with a rerun
    bn.stop()
settings = {**DEFAULTS, **ls.get("settings", {})}
ls["settings"] = settings  # JSON values; ls.set(key, value, expires_in=timedelta(...))
```

`bn.ext.cookies` works the same, and can set `HttpOnly` cookies.

## Sessions

`bn.ext.sessions.on_start` and `on_end` decorate functions run when a
session starts and leaves; `bn.ext.sessions.expired` is true in the first
run of a session that replaces one the browser lost (show a message there);
`bn.ext.sessions.resumed` and `on_resume` concern sessions resumed from a
store (`blitnoi.sessions.backend = "store"`).

## Parameters added to Streamlit's commands

| Parameter | Commands | What it does |
|---|---|---|
| `required`, `validator` | input widgets, `st.form` (`validator`) | The form refuses a submission until they pass, with an error after each field |
| `skip_validation` | `st.form_submit_button` | A "Save draft" button that checks nothing |
| `focus` | input widgets, buttons, `st.chat_input` | The cursor is in the widget when it appears |
| `on_disk` | `st.file_uploader` | The upload has a `.path` on disk |
| `destination` | `st.file_uploader` | The upload goes straight to a bucket |
| `sparsify` | `st.table`, `st.dataframe` | Multi-level labels shown once |
| `tooltip_field` | every `st.column_config` column | The cell shows another column's value on hover |
| `margin_top`, `margin_bottom`, `margin_left`, `margin_right` | `st.set_page_config` | The page's margins, in px or rem |

## Options worth knowing

- `blitnoi.layout.density = "compact"`: halved spacing, for dense dashboards.
- `blitnoi.ui.staleOpacity`, `staleDelay`, `runningIndicator`: how a run under
  way looks.
- `blitnoi.manifest.name`, `icon`: the app installs on a phone under its name.
- `blitnoi.meta.title`, `description`, `image`, `robots`: what link previews
  and search engines read.
- `blitnoi.sessions.disconnectedTtl`, `backend`: sessions that outlive a
  lost connection, a reload, a restart.
- `blitnoi.cache.backend = "redis"`: `st.cache_data` shared by replicas.
- `blitnoi.auth.providers`, `blitnoi.auth.required`: sign-in and the gate.
- `blitnoi.observability.metrics`: run metrics on `/_stcore/metrics`.

`blitnoi config show` prints them all with their defaults.

## Testing

`blitnoi.testing.v1.AppTest` is Streamlit's, with additions: `at.resume()`,
`at.expire()`, `at.wait_for_tasks()`, `at.local_storage`, `at.cookies`,
`at.login()`, `at.export()`.

## Portable scripts

A script that must also run on Streamlit uses extensions only where they
exist:

```python
import blitnoi as st  # or: import streamlit as st

if hasattr(st, "ext"):
    ...
```
