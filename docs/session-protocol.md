# The session protocol

Blitnoï serves its own frontend, built from Streamlit's sources, over a
wire protocol of its own: the server holds each session's page and replicates
it to the browser, which acknowledges what it applied and sends commands with
stable identities. Scripts, rendering and behavior stay Streamlit's; what
changes is what travels, what the server can save, and how a page comes back
after a disconnection, a reload or a restart. The design is
[the specification](specs/session_protocol.md); its delivery state is
[the checklist](specs/session_protocol_implementation.md). This page is for
running it.

## The frontend

The server serves the source-built frontend (bundled in the wheel,
`frontend/build-session` in a checkout) and speaks `blitnoi.session.v1` on its
WebSocket. It is the only frontend Blitnoï serves. In a checkout,
`scripts/build-session-frontend.py` builds it ([Building](building.md)); until
it has, `blitnoi run` stops with a message naming that script.

*2026-11-24.* Blitnoï 0.25.0 removed Streamlit's prebuilt bundle and the
option that served it, `blitnoi.protocol.enabled`. Setting the option, by
flag, environment variable (`STREAMLIT_BLITNOI_PROTOCOL_ENABLED`) or
configuration file, stops the server with an error naming this page.
Sessions an earlier release saved under Streamlit's protocol do not resume:
each protocol has its own checkpoint format, and a browser that cannot be
resumed starts a new session. The same release removed Streamlit's
WebSocket protocol from the server: `/_stcore/stream` answers 404, and
`/_blitnoi/session` refuses with 400 a handshake that does not offer
`blitnoi.session.v1`. The repository's tests and tools (`compat/run_e2e.py`,
the Python server tests) speak the session protocol, through a test adapter.

`blitnoi pack app.py -o site` packs an app that runs in the browser with the
same frontend and a local transport to the Pyodide runtime; the script's
`config.toml` is honored, flags take precedence.

### Painting a reply in the frame after the click

```toml
[blitnoi.protocol]
crossOriginIsolation = true
```

After a click, Chromium holds back every task queued on the page's thread,
the WebSocket's own messages included, until the frame that follows the
click has rendered: the server's reply, however fast, is painted a frame
later, about 30 ms after the click on a 60 Hz display, where the server
answered in 2. With `crossOriginIsolation`, every response carries the
`Cross-Origin-Opener-Policy: same-origin` and `Cross-Origin-Embedder-Policy:
credentialless` headers, the page is cross-origin isolated, and the session
frontend keeps its socket in a worker that shares memory with the page: the
page reads the reply before that first frame is rendered and paints it in
it, about 13 ms after the click in the same measurement. Without shared
memory (the option off, or a browser without `credentialless`, Safari among
them), the frontend uses the browser's socket as before.

The cost is the embedder policy: a cross-origin iframe that does not carry a
compatible `Cross-Origin-Embedder-Policy` of its own no longer loads
(`st.video` with a YouTube URL, `components.html` or `components.iframe`
embedding another site, a custom component served from another origin in
development), and cross-origin images, scripts and media load without
credentials. Same-origin components, media, payloads and files are unaffected.
Turn it on for apps that embed nothing from other origins, or that embed
only sites sending the policy.

## What it gives

- **Reruns send what changed.** Elements the run kept unchanged travel as a
  few bytes; the end of a successful run removes exactly what the server
  removed, without the browser guessing what is stale.
- **Reconnection does not rerun the script** while the runtime is retained.
  The server replays the updates the browser missed, or sends a snapshot when
  that is cheaper, and the page continues where it was. Commands sent around
  the disconnection are executed once.
- **A reload shows the saved page before any run.** Widget values, the page
  tree, pending outcomes and effects are installed from the snapshot; a
  duplicated tab starts its own session instead of taking over the first one.
  Only a reload of the address the page last showed resumes: another page or
  query string loaded in the tab, and the page a sign-in or sign-out returns
  to, start a new session that runs that address, as in Streamlit.
- **A restart restores the page from the checkpoint store**, with its media,
  while the runtime is rebuilt: interactions wait for the rebuild and are
  checked against the rebuilt widgets. See [Durable sessions](sessions.md)
  for the store, reloads and `on_resume`.
- **Large payloads leave the WebSocket.** Arrow tables, chart specifications
  and component arguments above a threshold are fetched over HTTP by content
  hash, cached under an explicit policy, and never hold back a slider update.
  Lazy dataframe chunks resolve through the same endpoint, bound to the
  dataset's content revision. They go compressed to a browser that takes
  Brotli or gzip, which divides an Arrow table by three to four and a chart
  specification by two to three: a content is compressed once, by its
  first viewer, for every session that shows it. A payload that fits a
  frame (64 KiB) comes instead on the socket, ahead of the update that
  first references it on the connection: the browser has it without a
  request, a round trip sooner, and the server still keeps one copy for
  every session that shows it.
- **Media and payloads are authorized on every request**: a URL alone grants
  nothing, possession by an authorized session and the viewer's identity are
  checked before a body, a range or a `304` is returned.
- **Interactions send what changed.** Once the server has replicated the
  widget state to the browser, a rerun carries only the widgets whose values
  differ from it (a patch against that revision); the server reconstructs the
  complete input, so scripts and callbacks see every value as before. When
  the server's widgets changed after the patch's base, the browser sends the
  full state again under a new sequence; a rerun sent while an earlier one
  is unfinished carries the full state. Reruns queued behind a run are
  coalesced as Streamlit coalesces pending reruns: one that carries only
  values, no click or submission, is replaced by the rerun behind it
  (`superseded`). A rerun of the whole app stops the run in progress, which
  ends at its next command or pending await, as in Streamlit; a fragment's
  rerun waits for its turn, and commands keep their order. Commands are
  admitted at a bounded rate per connection; beyond it they wait on the
  socket, none is lost.
- **Large widget values leave the WebSocket too.** A widget value larger
  than a frame (64 KiB), such as the image a custom component returns in
  base64, is stored first with `PUT /_blitnoi/blob/<scope>/<hash>`, under
  the session's credentials, and the command carries a reference to it
  (`ValueReference`, negotiated as `value_references`). The command stays
  small, the socket keeps carrying acknowledgements while the value
  travels, and the script receives the value whole. A value may be as large
  as Streamlit lets a browser's message be: `server.maxMessageSize` (and
  `server.maxWidgetStateSize`), 200 MB by default, which `Welcome`
  announces as `value_bytes`; a larger one is refused by the page before
  anything goes ("Action not sent"). A stored value waits `outcomeAgeMs`
  at most for its command, a session holds that much of them, and they
  draw from `memoryBytes`. A command whose value the server no longer
  holds (it restarted in between) is rejected with `value_unavailable`;
  after a reconnection, the page stores its values again before sending
  their commands. The packed app (`blitnoi pack`) sends values inline.

## Cache policy

`blitnoi.protocol.cachePolicy` selects how browsers and proxies may keep
payloads and media, with `blitnoi.protocol.cacheMaxAge` (seconds, default 300)
for the two policies with a freshness window:

| Policy | Response | Promise |
|---|---|---|
| `private` (default) | `private, no-cache`, ETag | Every HTTP reuse revalidates authorization; an unchanged body can be a `304` |
| `sensitive` | `no-store` | The browser is told not to retain the response |
| `private-fresh` | `private, max-age=<n>, immutable` | No reauthorization during the window; revoking access takes up to `cacheMaxAge` |
| `public` | `public, max-age=<n>, immutable` | Shareable without session authorization: only for data meant for every viewer |

Presigned object downloads (`blitnoi.storage.presignDownloads`) are bearer
URLs the store honors on its own; they are issued only with the `public`
and `private-fresh` policies. With `private` and
`sensitive`, Blitnoï captures the object and serves it itself.

## Media, uploads and lazy data

Media files are identified by the hash of their content, type and download
name, and served at `/media/<epoch>/<hash>.<ext>` with a proof bound to the
session, its epoch and its tab. Files and objects shown by a replicated
session are captured once into a private spool, so a source that changes or
disappears after the run does not change what the page shows. Spools live in
`<temp>/blitnoi-media-<uid>/<pid>-<uuid>/` (`<temp>/blitnoi-media/` on
Windows), one folder per server process, locked while it runs, under a
folder only its user may enter; a server sweeps the folders of dead
processes when it starts.
`blitnoi.protocol.mediaSnapshotMaxBytes` (default 1 GiB) bounds what a process
holds in spools, in-progress captures and active transfers included; a capture
beyond it fails with `media_snapshot_budget_exhausted` and the element shows
an error.

Durable checkpoints carry the bodies of the media a page shows, within
`blitnoi.protocol.checkpointMediaMaxBytes` (default 16 MiB, `0` for none), so a
restored page shows its images before its runtime is rebuilt. Bodies above
the budget come back with the rebuild run, if the script can produce them
again. Uploaded files are not checkpointed: after a restart in another
process, an uploader whose files are gone shows no file, and the script sees
`None`, consistently.

Lazy dataframes (`st.dataframe(..., lazy=True)`) are served by the content
revision the server verified. In-memory data is versioned by its bytes. An
external source is served over HTTP only if its author declares a revision:

```python
import blitnoi as bn

source = bn.ext.lazy_source(lazy_frame, revision="orders-2026-10-05")
bn.dataframe(source, lazy=True)
```

`revision` is a promise that the rows at that revision never change. The
server verifies the declared revision before and after each chunk; it cannot
verify the rows behind it. A source class of your own, with `row_count`,
`schema`, `sortable`, `access_mode` and `load_rows`, is versioned when it
defines a `revision()` method. Without a revision, chunks are requested over
the WebSocket as before and report `dataframe_revision_unavailable` over HTTP.

In the browser (`blitnoi pack`), media stay in the live runtime of the page's
worker, within `blitnoi.protocol.localMediaMaxBytes` per store (default
64 MiB; the Python and JavaScript stores each hold a copy), and go when no
place of the page shows them after a run.

## Limits

Every limit is finite, has an outcome, and is set at startup through
`blitnoi.protocol.*` options; the server refuses values out of bounds or
inconsistent with one another, and all protocol servers of one process share
one configuration. Scripts cannot change them.

| Option | Default | What it bounds | At the limit |
|---|---|---|---|
| `creditBytes` | 256 KiB | Bytes in flight to a browser before it acknowledges | The writer waits; the script keeps running within `stateBytes` |
| `frameBytes` | 64 KiB | One WebSocket frame | Updates are split at commit boundaries |
| `snapshotBytes` | 32 MiB | A snapshot or checkpoint page | `resource_exhausted`; the connection reports a protocol error |
| `ackDelayMs` | 8 | How long a browser may wait before acknowledging | Advertised to the browser |
| `pendingCommands`, `pendingCommandBytes` | 128, 2 MiB | Commands awaiting their outcome, by count and encoded length, as the browser counts them; values sent apart do not count | The page shows "Action not sent"; a command the server cannot hold, beyond them or beyond `memoryBytes`, is rejected alone with `resource_exhausted` |
| `maxNodes`, `maxPathDepth` | 20,000, 64 | Elements of a page, nesting of positions | The script stops at its next command; the command ends `cancelled` with `resource_exhausted`; the page keeps what it had |
| `stateBytes` | 256 MiB | A session's page, widget values and the bodies of its referenced payloads | Same |
| `logBytes`, `logAgeMs` | 2 MiB, 30 s | The replay log a reconnection may use | Older gaps use a snapshot |
| `outcomeAgeMs` | 120 s | Retention of command outcomes not yet acknowledged; also the age past which an unaccepted command is not resent | `outcome_unknown` after expiry, `expired` for an unsent command |
| `effectAgeMs`, `effectBytes`, `pendingEffects` | 30 s, 2 MiB, 1,024 | Toasts, animations and other effects awaiting the browser | Decorative effects expire while disconnected |
| `inlineBytes` | 16 KiB | A payload sent inline rather than by reference | Larger payloads are fetched over HTTP |
| `contentBytes`, `contentEntries` | 512 MiB, 1,000,000 | Interned content of the process, counted once | New content is refused: `resource_exhausted` |
| `memoryBytes` | 2 GiB | Accounted protocol memory of the process | Sessions and resolutions are refused before allocation |
| `chunkRetainedBytes`, `chunkWorkers` | 16 MiB, 16 | Resolved lazy chunks a session keeps; selections resolving at once | `429 resource_exhausted`; the grid retries |
| `updateBatchSize`, `updateBatchDelayMs` | 4096, 8 | Revisions per live update; how long a batch waits from its first change, the run's start included, unless the run ends first | Set in the measurements report (R-10) |
| `updateKeepDelayMs` | 100 | How long a batch of kept elements alone, which changes nothing the browser shows, waits from its first change; a visible change, the run's end or an effect releases it | Under the 300 ms after which the browser rebuilds the elements a run kept |
| `ackTimeoutSecs` | 30 | Time without acknowledgement progress while bytes or a snapshot remain pending | The connection is closed; the browser reconnects |
| `crossOriginIsolation` | off | Whether every response isolates the page (above), so a reply is painted in the frame after the click | Cross-origin iframes without the policy do not load |
| `commandRatePerSec` | 50 | Commands admitted per second on one connection, with a burst of twice as many | Further commands wait on the socket; none is lost, the browser's own queue bounds them |
| `mediaSnapshotMaxBytes` | 1 GiB | Captured media spools of the process | `media_snapshot_budget_exhausted` |
| `checkpointMediaMaxBytes` | 16 MiB | Media bodies in a durable checkpoint | Larger bodies are left out |
| `localMediaMaxBytes` | 64 MiB | Media of a packed app's runtime, per store | `local_media_budget_exhausted` |

Repeated acknowledgements do not extend `ackTimeoutSecs`: an acknowledgement
must release state or control credit, stage new snapshot bytes, or commit the
snapshot. All acknowledgement cursors are validated before any data is
released. A rejected `Hello` with invalid limits leaves the session's tab,
client identity and connection generation unchanged, so a valid retry can
resume it.

Each delayed command consumes its own rate-limit token. While it waits,
the server continues sending output and handling expiry and connection
takeover; the decoded command remains covered by the memory budget.

`stateBytes` counts the bodies of the payloads a page references, shared by
the content store, so one page may show tables well beyond the 200 MB
message default of Streamlit's protocol; a packed app's local runtime keeps
32 MiB, with its content inline in the browser.

Accounting is conservative and covers protocol state, not the Python
process: a script's own allocations, sorted copies of lazy tables and cache
entries are outside these budgets. The defaults are measured, provisional
values.

## Metrics

`/_stcore/metrics` has these families, next to the
[run metrics](observability.md):

- `blitnoi_protocol_sessions`: replicated sessions the process holds.
- `blitnoi_protocol_accounted_bytes`, `blitnoi_protocol_accounted_limit_bytes`,
  `blitnoi_protocol_content_bytes`, `blitnoi_protocol_content_limit_bytes`,
  `blitnoi_protocol_content_entries`, `blitnoi_protocol_credit_limit_bytes`:
  the budgets and what they hold.
- `blitnoi_protocol_media_snapshot_bytes`,
  `blitnoi_protocol_media_snapshot_limit_bytes`,
  `blitnoi_protocol_media_spool_pending_deletions`: captured media.
- `blitnoi_protocol_refusals_total{reason}`: work refused at a limit
  (`memory`, `content`, `chunk_work`, `chunk_retention`, `media_snapshot`,
  `hello`).
- `blitnoi_protocol_dataframe_requests_total{outcome}`: lazy selections
  (`resolved`, `reused`, and each refusal code).
- `blitnoi_protocol_checkpoints_total{outcome}` (`stored`, `released`,
  `failed`, `ownership_lost`) and `blitnoi_protocol_restores_total{outcome}`
  (`restored`, `refused`, `failed`).
- `blitnoi_protocol_connections_total{event}` (`welcomed`, `rejected`,
  `ack_timeout`, `ping_timeout`, `snapshot_transfer`).
- `blitnoi_protocol_commands_total{event}`: `widget_patch`,
  `widget_base_stale`, `superseded`, `rate_delayed`, `refused` (beyond the
  pending limits or the memory budget), `with_values`.
- `blitnoi_protocol_values_total{outcome}`: widget values sent apart,
  `stored`, and each refusal (`value_unavailable`, `invalid_value`,
  `value_integrity`, `content_unavailable`, `resource_exhausted`).

Alert on `ownership_lost` and `failed` checkpoints, on `refusals` of any
reason, and on `rejected` connections after a deployment: the last one means
browsers hold a build the server does not speak to.

## Deploying

- **One writer per session.** Durable sessions need a store with conditional
  writes: the file store on one host, Redis, or S3-compatible storage. The
  lease is 60 seconds and a replica stops using it after 40: keep replica
  wall clocks within that 20-second margin, with NTP.
- **HTTP/2 at the proxy.** Payloads are fetched concurrently; a reverse proxy
  terminating HTTP/2 gives the browser that concurrency. HTTP/1.1 works with
  fewer parallel fetches. See [Deploying an app](deploy.md).
- **Caches between the browser and Blitnoï** must respect `Vary: Cookie,
  Authorization` on private responses; the policies above tell them what they
  may keep.
- **Memory.** Size `memoryBytes` and `contentBytes` with the process: a
  parked session costs its page and journals; a connected one adds its credit
  window; a lazy selection in flight reserves 24 MiB.

## Upgrading

1. Upgrade one replica or one deployment first, with the same
   `blitnoi.protocol.*` values on every replica that may restore its sessions.
   Mixed values are refused when a replica starts.
2. Pin the frontend with the server: the bundle a browser holds must come from
   the build it talks to. The page carries the served build's identity in a
   `<meta name="blitnoi-session-build">`, the browser echoes it in `Hello`, and
   a page from another build receives a typed, final `incompatible_build`
   refusal and reloads once onto the served build; a second refusal within a
   minute is shown instead of retried.
   `blitnoi_protocol_connections_total{event="rejected"}` counts those
   refusals, which should fall to zero once every browser reloaded.
3. Watch the metrics above and the run metrics, and measure latency: compare
   `bench/ui_latency.py` on your pages before and after (`--frontend DIR`
   serves another build of the frontend).

Up to 0.24.0, `blitnoi.protocol.enabled = false` rolled a deployment back to
Streamlit's bundle and protocol. From 0.25.0, rolling back means installing
the previous release; checkpoints it cannot read start new sessions.

Streamlit's `ForwardMsg`/`BackMsg` protocol is not promised to third-party
clients; the elements and widgets a script produces are.

## Testing

`AppTest` runs scripts as before; nothing of the protocol reaches it. The
browser tests of the repository compare what the frontend shows with what
Streamlit's patched bundle showed, recorded before it was removed
(`tests/test_session_differential_browser.py`), and run the recovery flows
across processes and stores; [the checklist](specs/session_protocol_implementation.md)
records what each increment validated, and what remains open.

### Waiting for a page to be painted

An end-to-end test that waits for a run's result can watch two attributes
(docs/specs/session_painted_signal.md):

```python
page.wait_for_function(
    "document.querySelector('[data-testid=stApp]').dataset.testScriptState"
    " === 'notRunning'"
    " && (document.documentElement.dataset.blitnoiPending ?? '0') === '0'"
)
```

`data-test-script-state` is Streamlit's, and turns `notRunning` in the same
commit as the run's last elements. A content larger than `inlineBytes` is
fetched apart, and until it arrives its position keeps showing what it showed
before, the previous run's element included: `<html data-blitnoi-pending>`
counts those contents, and reads `0` once all are shown. Neither attribute
covers the code of an element type the page shows for the first time, which
loads a moment later: wait for that element itself.
