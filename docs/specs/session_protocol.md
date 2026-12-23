# A session protocol of our own

| | |
|---|---|
| Scope | Replacing Streamlit's wire protocol between the server and the browser (`ForwardMsg` / `BackMsg` over a WebSocket) with Blitnoï's own, while scripts, rendering and behavior stay Streamlit's |
| Status | Adopted as direction on 2026-10-03: [Extensions policy](extensions_policy.md) §5 (Tier 4) and the [roadmap](../roadmap.md), step 7, amended. Implemented; see the [implementation checklist](session_protocol_implementation.md). |
| Date | 2026-10-03; revised after the latency, security, robustness and hosting-cost review |
| Baseline | Streamlit 1.69.0 (Python API, protobufs and frontend as pinned in `frontend/SOURCE`) |
| Policy | [Extensions policy](extensions_policy.md) §5, Tier 4, as amended for this spec (section 7) |
| Builds on | [Durable sessions](speci_issue_6602.md), [UI latency](ui-latency.md), [Static snapshots](speci_issue_611.md), [The app in the browser](wasm_spike.md) |

Rule identifiers: G goals, B the build, S the session protocol, C
compatibility, R resolutions. They are this spec's own; the policy's P-1 to
P-4 are cited as "the policy's P-n".

---

## 1. The question

Blitnoï is compatible with Streamlit at three levels: the Python API, the
rendered page, and the wire protocol, which lets it serve Streamlit's own
frontend bundle. The first two are what users see. The third is a means:
it gives the page for free, but it also fixes what the server can tell the
browser, and so what the server can save.

Sections 2 and 3 ask what Blitnoï gains by keeping the first two levels and
giving up the third, and what that costs, from an inventory of both sides
made on 2026-10-03 against the Streamlit frontend sources of that date and this
repository. Sections 4 to 12 are the design adopted.

## 2. What the protocol prevents today

- **Every rerun resends the page.** Each `st.*` call of a run sends its
  element at its `delta_path`, whether it changed or not. Large elements
  that the browser has cached go as a `RefHash`, but small ones, which are
  most of a page, go in full every time. `crates/blitnoi-delta` is a stub:
  there is nothing to diff against in the protocol, because the browser
  marks as stale every element the current run has not sent again.
- **Stale elements are a side effect of the protocol.** The browser fades
  an element that the run has not reached yet, and removes the ones the
  run never reached when `script_finished` arrives
  (`AppRoot.clearStaleNodes`). The server knows the final page; the browser
  has to guess it. `bn.ext.end()` exists to work around this.
- **A reconnection reruns the script.** On reconnect, the frontend asks for
  a rerun when the last run was interrupted, a rerun was pending, or the
  page has fragments or auto-reruns (`App.handleConnectionStateChanged`).
  The server may still hold the runtime and queued output, but has no
  versioned page state with which to say "you already have this".
- **Large payloads ride the WebSocket.** Arrow tables, Vega-Lite datasets
  and Plotly, deck.gl, Graphviz and ECharts specs are inline in the
  element. An 8 MB table delays the slider update queued behind it, cannot
  be cached by HTTP, and is downloaded again by each session that shows it.
  Lazy dataframe chunks are requested over the WebSocket too
  (`BackendOperationRequest{DataframeChunk}`).
- **The first paint waits for a run.** The page shows nothing until the
  bundle is loaded, the WebSocket is open, `new_session` is received and
  the run has sent its first elements, even for a viewer who reloads a page
  the server still holds.
- **The frontend is patched, not built.** 58 TOML patches (170
  replacements, about 1,440 lines) edit minified chunks with exact strings
  and regular expressions (`scripts/fetch-streamlit-frontend.py`). Each
  Streamlit release can break any of them, and some extensions are out of
  reach because a regular expression cannot express them.

Hashing is not on this list. The message hashes (`script.rs`, Blake2b-16)
and the cache keys (`blitnoi-py/src/hashing.rs`) are computed by the server
and only compared by the browser, so their algorithm is Blitnoï's choice
already (section 8).

## 3. What the inventory found

### 3.1 The frontend's protocol boundary is narrow

The wire format is handled by the files below, about 8,600 lines out of a
frontend of 117,000 (TypeScript, tests left out):

| Layer | Files | What it does |
|---|---|---|
| Connection | `connection/src/WebsocketConnection.tsx` (872), `ConnectionManager.ts` (336), `ForwardMessageCache.ts` (217), `StaticConnection.tsx` (150) | Connection state machine, reconnect, decode, `RefHash` cache, static replay |
| Dispatch | `app/src/App.tsx` (3,119), `handleMessage` and about 20 handlers | One switch over `ForwardMsg.type`; reconnect policy; `BackMsg` senders |
| Page tree | `lib/src/render-tree/` (about 1,900) | `AppRoot.applyDelta` by `delta_path`, stale and transient clearing, visitors |
| Outbound | `lib/src/WidgetStateManager.ts` (1,652), `BackendOperationClient.ts` (339) | Widget states into `rerun_script`; chunk and download requests |

**The components do not know the protocol.** `ElementNodeRenderer.tsx`
switches on `node.element.type` (about 55 cases) and hands each component
its protobuf message as a prop; `Block.tsx` does the same for the 6 block
types. Of the 135 files that import `@streamlit/protobuf`, the 78 under
`components/elements` and `components/widgets` import types and enums only.
A new page tree that keeps handing out `Element` and `Block` objects of the
same shape leaves every element and widget component as it is.

What a new tree must keep supplying, because components read it:

- `scriptRunId` (Balloons, Snow, Particles, Tabs, TextInput, ChatInput, and
  the fading of stale elements in `Block/utils.ts`), `fragmentId` (every
  widget, for `WidgetStateManager`), `deltaPath` (the toast's id), a stable
  `elementHash` (memoization in Table, DataFrame, VegaLite), and element
  `id`s (React keys).
- **The `setValue` event.** A widget takes a value pushed by the server
  from `element.setValue` / `element.value` in an effect keyed on the
  element object, then clears the flag in place
  (`hooks/useBasicWidgetState.ts`, and ChatInput, Pagination). A changed
  element must therefore be a new object, never a mutated one, and two
  identical effects are still two (`AppRoot.canReuseElementPayload` never
  reuses an element with `has_one_shot_effect`).
- **Transients.** A position holds, besides its element, a list of
  transient elements such as spinners (`Transient`, `TransientNode`).
- **The finish status.** `handleScriptFinished` clears stale elements only
  after a successful run, full or fragment, and runs its completion
  handlers after every status.

### 3.2 Payloads: most are already URLs

Images, audio, video and downloads are URLs built by
`StreamlitEndpoints.buildMediaURL`; a new prefix there serves them from
another endpoint without touching a component. Eight components read
inline payloads: DataFrame, Table and VegaLite (Arrow bytes parsed
synchronously by `Quiver`), the two custom component versions (Arrow and
bytes arguments), Plotly, deck.gl, Graphviz and ECharts (JSON specs). A
resolver that fetches the payload and fills the field before the element
enters the tree keeps all eight as they are. It does not remove their
synchronous decoding or rendering cost: S-29 budgets that work separately.

### 3.3 Server side

- `delta_path` is computed in Python (`_delta_generator.py`, the cursors),
  elements are built in Rust, and `RunSender::encode` (`script.rs`) hashes,
  decides `RefHash` and queues encoded bytes (`OUTBOX_CAPACITY = 256`).
  A diff engine fits between `enqueue` and `encode`, in Rust, with no
  change to Python.
- `/media/` (`media.rs`) serves ranges from bytes, files or the object
  store, with a per-viewer access check for private media. A file shown by
  an anonymous session is accessible to anyone with its URL. This is not
  the session-possession check required for private payloads by S-27.
  Its ids are not full-content hashes and it sends no `immutable` caching.
- A parked session keeps its outbox, and nothing more: no page tree, no
  version ([Durable sessions](speci_issue_6602.md)). A run whose browser is
  gone blocks once the outbox is full.
- Restoring durable widget values does not restore an executable session:
  `_sessions.restore` rebuilds values, not widget metadata, callbacks,
  fragment functions or lazy data sources. Those are registered by running
  the script. A saved page therefore needs the runtime readiness rule of
  S-25 before it can accept interactions on another process.
- `blitnoi export` and in-app snapshots record a `ForwardMsgList` and replay
  it with Streamlit's static mode. PDF and PNG render in headless Chromium.
  Nothing renders HTML on the server.

### 3.4 What following Streamlit costs

The files the protocol patches touch changed this much over five successive
releases (non-test lines, `git diff --shortstat`):

| Release | Their files | Their lines | Whole frontend |
|---|---|---|---|
| First | 2 | +127 −31 | 57 files, +5,198 −3,269 |
| Second | 6 | +317 −31 | 103 files, +8,161 −4,211 |
| Third | 6 | +228 −135 | 139 files, +4,477 −4,505 |
| Fourth | 10 | +204 −92 | 160 files, +6,116 −2,551 |
| Fifth | 27 | +400 −228 | 416 files, +5,716 −3,217 |

Between 2 % and 7 % of each release's changed lines land in those files,
mostly in `App.tsx`; the 27 files of the fifth are a move of
`ElementNodeRenderer` into `Block/` and a rename across the visitors. The
rest, new elements and widgets included, applies as it comes. The
extension patches cost what they cost today, re-ported at each release,
but against sources instead of minified code.

## 4. Goals and non-goals

**Goals.**

- **G-1.** A rerun sends only the elements that changed, and a few bytes
  for each one that did not.
- **G-2.** The page in the browser is the page the server holds: the end
  of a run removes exactly what the server removed.
- **G-3.** When the runtime is retained, a reconnection resumes without
  rerunning the script and transfers the cheaper of the missing updates
  and a snapshot. After runtime loss, the saved page is shown while the
  runtime is rebuilt, before interactions are executed (S-25).
- **G-4.** Large payloads are fetched over HTTP, cached by content, and
  hold back small updates by no more than a measured budget (section 9).
- **G-5.** A viewer who reloads a retained page sees it without waiting for
  a script run. Snapshot rendering and connection establishment proceed in
  parallel; neither waits for the other merely to impose an order (S-32).
- **G-6.** The transport is replaceable.
- **G-7.** Scripts, rendering and behavior stay Streamlit's (C-1 to C-3),
  with the explicit event-admission, recovery and limit exceptions in
  section 7.
- **G-8.** Each part of the protocol states what it exposes and to whom.
  A message reaches only its session's browser, a payload only a viewer
  authorized under its declared cache policy (S-27), and a session resumes
  only with valid credentials (S-21). Private data is reauthorized on every
  HTTP reuse by default; already delivered data cannot be recalled.
- **G-9.** Accepted commands are not lost or executed twice across a
  transport disconnection while the runtime is retained. Reload and crash
  recovery have explicit command identities, retention and outcome rules
  (S-17 to S-19); arbitrary external effects are not exactly-once.
- **G-10.** A slow browser costs bounded protocol memory and catches up
  with current state. Socket backpressure does not block its script;
  exhausted state or event budgets cause an explicit limit outcome (S-14
  to S-16), never an unbounded queue or silent loss of accepted commands.
- **G-11.** Improvements are measured as click-to-result latency and
  hosting resources at the same latency target, not just fewer bytes.
  Section 9 measures browser work, server CPU, memory and storage traffic.

**Non-goals.**

- A new API, or any change to what a script can do.
- A new look. The element and widget components are Streamlit's, built
  from source, changed only by the extension patches (B-3).
- Speaking Streamlit's protocol to third-party clients. No known tool
  depends on it besides Streamlit's frontend.
- Server-rendered HTML and WebTransport in this delivery (S-34, S-35).
- Checkpointing Python execution, or exactly-once effects in external
  systems after a process crash. A wire protocol cannot make an arbitrary
  callback and its external writes one transaction.

## 5. The build

**B-1. Source, not bundle.** The frontend is built from Streamlit's sources
at the pinned tag, with a patch series applied to them, as a Linux
distribution builds a package: `frontend/SOURCE` names the tag and its
checksum, `frontend/patches/` holds ordinary `.patch` files in a `series`,
and the build runs `yarn` in a pinned Node. The built bundle is what the
server embeds; a checkout of Blitnoï does not need Node unless it rebuilds
the frontend (R-5).

**B-2. Two kinds of patches.** The *protocol* patches replace the
connection, dispatch and page-tree layers (section 3.1): the policy's
Tier 4. The *extension* patches are today's 58 TOML files, ported to
source diffs: the policy's Tier 3. An extension that patches TypeScript
instead of minified JavaScript is shorter, typed, tested by the frontend's
own test suite, and does not break on a re-minification.
*2026-11-24:* the TOML files are removed (R-8); `frontend/patches/series`
lists each source patch with its kind, `extension` or `protocol`.

**B-3. Components are touched by extension patches only.** No protocol
patch touches a file under `lib/src/components/elements` or
`lib/src/components/widgets`; the build checks it. Those files differ from
Streamlit's only by Tier 3 patches, which render as Streamlit does when
their extension is not used (the policy's P-2).

**B-4. Upgrades.** A new Streamlit release is an upgrade of the patch
series, as today's upgrade notes record, with the frontend's tests
and Blitnoï's browser tests as the gate.

## 6. The protocol

The protocol replicates a session's state from the server to the browser.
The server holds the state; the browser holds a copy at a known revision,
applies the server's updates to it, acknowledges what it applied, and
sends commands with stable identities. State, command outcomes and
observable effects have distinct retention and recovery rules below.
The encoding stays protobuf, and Streamlit's `Element`, `Block` and
`Transient` messages stay the payloads, so that components receive what
they receive today;
`ForwardMsg` and `BackMsg` give way to `blitnoi.session.v1` messages.

### 6.1 The replicated state

- **S-1.** A session's replicated state is everything the browser shows or
  acts on:
  - the session's part of `new_session`: configuration, theme, pages, the
    current page and the query string;
  - the run's state: the current run and fragment, running or not, the
    status of the last run;
  - the page (S-4);
  - the value of every widget on the page, as the server's session state
    holds it;
  - runtime readiness (S-25), and the accepted command cursor for each
    retained client incarnation (S-17).

  Checkpoints and snapshots also carry command recovery records, retained
  outcomes and effect records (S-15). Their delivery/handling cursors are
  separate from the page revision; acknowledging delivery does not itself
  create another page update requiring acknowledgement.
- **S-2.** The state has one revision: an `epoch`, new each time the
  session's state is created from nothing (a new session, a restart, a
  restore that could not keep it), and a `version` within the epoch,
  raised by every update, whatever part of the state it changes. A
  browser's copy is at exactly one `(epoch, version)`. A consistent restore
  may retain both; runtime loss alone does not prove that replicated state
  was lost. Client command identity and connection identity are separate.
- **S-3.** The server sends updates as `Update{epoch, base_version,
  version, operations}`. The browser applies an update whole, or not at
  all, and only on a copy in the same epoch at `base_version`. Messages
  also belong to the connection generation negotiated by S-21; messages
  from a superseded connection are ignored. A mismatch on the active
  connection asks for resynchronization (S-21), with a bounded retry count
  before surfacing a protocol error rather than looping indefinitely.
  *Corrected 2026-10-29:* the browser sends its pending acknowledgement
  before the request, and the server accepts until the new snapshot an
  acknowledgement of a revision it sent before resetting the connection's
  baseline: one sent meanwhile closed the connection as `invalid_ack`. The
  browser keeps the node count and depth bounds `Welcome` announces
  (`maxNodes`, `maxPathDepth`), not fixed ones, which refused larger pages
  the server admitted.
- **S-4.** The page is a tree of positions. A position holds its content,
  an element or a block, and, separately, the list of transient elements
  shown there (a spinner and the text written inside it share the position
  `[0, 0]`, and removing the spinner keeps the text). The content carries
  the hash of its message and a generation, raised only when the content
  itself is inserted, replaced or removed. Async results are matched on
  `(epoch, key, generation, payload reference)`; removing and reinserting
  a key cannot reuse a generation while an earlier result can still arrive.
- **S-5.** A position's key is its `delta_path`, as the script's cursor
  gives it, interned per session to a small integer in document order. An
  element inserted before others shifts their paths, and those are sent
  again, as they are today; stable keys and a move are measured before
  they are adopted (R-3). *Delivered 2026-10-05:* keys are assigned in
  insertion order, and when the server compacts paths after removals it
  sends `Relocate{key, path}`, which moves a key to its new path without
  resending its content; this is the path compaction of S-10, not the
  stable-key move R-3 defers.
- **S-6.** Encoded contents and payloads live in a store that counts their
  references: from a page, a parked page, a snapshot being sent, or the log
  of S-22. A referenced entry remains retrievable, but need not remain in
  RAM: it may be moved to disk or object storage under explicit budgets.
  Reference accounting includes the retained bytes, not just identifiers.
  Publishing a durable snapshot first makes its referenced blobs durable;
  garbage collection cannot remove them during publication or restore.
  The content caches of `script.rs` (`HASHES`, `ARROW_HASHES`), bounded and
  evictable, only speed up hashing and are not relied on for anything a
  page needs.

### 6.2 Runs and page changes

- **S-7.** A run begins with `RunStarted{run_id, page, fragment}`, from
  which the browser takes the `scriptRunId` and `fragmentId` that
  components read (section 3.1).
- **S-8.** As the script runs, the server compares each content with the
  one at its key, in Rust (`blitnoi-delta`), and the update carries:
  - `Insert{key, parent, index, element | block}`;
  - `Replace{key, element | block}`, a whole new message: never a patch of
    fields, so that the browser always builds a new object (section 3.1);
  - `Keep{ranges | keys}`, for contents reached unchanged, as ranges of
    keys where they are contiguous and as a list otherwise: the browser
    gives them the current `scriptRunId`, which stops their fading;
  - `Remove{keys}`;
  - `Transients{key, elements}`, the whole list of transients at a
    position, as Streamlit's `new_transient` gives it; an empty list clears
    them, and the content is untouched.

  The tree shares unchanged subtrees and records visited ranges without
  cloning every kept node. Compact `Keep` bytes must not hide a full-page
  allocation or render on each batch. Effective run identities and fading
  remain those of C-2, including fragments. The server preserves the
  existing recognition of Arrow references before encoding large buffers;
  the prototype measures hashing, encoding, allocations and tree visits.
  This diff does not avoid executing the Python script or constructing its
  output. Mutable Python data is never cached by identity alone.
- **S-9.** An element with a one-shot effect (`has_one_shot_effect`, set
  with `set_value`) is always sent as `Replace` or `Insert`, never as
  `Keep`, even when its bytes equal the previous ones: two runs that both
  reset a field to `""` are two effects, and the browser has consumed the
  first. This is the rule `AppRoot.canReuseElementPayload` applies today.
  Such replacements also identify the effect under S-15. Transport replay
  does not turn the same effect into another assignment.
- **S-10.** `RunFinished{status}` ends a run, with Streamlit's four
  statuses, and the browser does for each what `App.handleScriptFinished`
  does today: the run's completion handlers and counter, which ChatInput
  and others wait for, on every status, and the cleanup below only on
  some.
  - After `FINISHED_SUCCESSFULLY`, the contents that the run neither
    inserted, replaced nor kept are removed by the server, in the same
    update; after `FINISHED_FRAGMENT_RUN_SUCCESSFULLY`, the same within
    the fragments that ran. The browser applies a removal instead of
    computing staleness.
  - After `FINISHED_EARLY_FOR_RERUN` and `FINISHED_WITH_COMPILE_ERROR`,
    nothing is removed: what the run did not reach stays, faded, until a
    run completes, as in Streamlit, without flicker on `st.rerun()`.
  - Transients and the event, sidebar and bottom roots follow Streamlit's
    rules. All of it is checked against Streamlit's reducer (C-2).
- **S-11.** The other messages of today (session status, page
  configuration, page information, navigation, logo, auto-rerun, parent
  messages, file URLs, backend operation responses, authentication
  redirects) become operations of updates, with their Streamlit payloads.
  `new_session`, which Streamlit sends at every run, is sent when its
  content changes.
- **S-12.** Updates are batched. The first change of a burst goes at once;
  later ones are gathered up to a size and a delay, and every batch is
  flushed at a run's start and end, so that the page fills in while the
  script runs, as now, without an update per element. This extends what
  the UI latency work does today (first delta at once, then batches of at
  most 64). The size and the delay are measured, for example delays from 2
  to 8 ms, before they are set (R-10). A content not yet kept by the
  current run is faded by the browser after the same delay as in
  Streamlit; batching `Keep` must not hold it faded longer than a delay.
  *Revised 2026-10-05:* a batch is held for the delay from its first
  change, the run's start included, and flushed before the delay by the
  run's end (the idle status that follows its finish), an effect, the size
  or a frame's worth of bytes. A run that ends within the delay therefore
  reaches the browser as one update, from its start to its idle status,
  which the browser renders once; a longer run fills the page in every
  delay. The script's output does not wake the connection per element: the
  connection wakes at its deadline, and at once for what cannot wait. The
  server journals a batch as one entry, with its kept elements as one
  `Keep`, rather than an entry per element. *Revised again 2026-10-05:* a
  batch that holds nothing but `Keep` changes nothing the browser shows,
  and the browser needs the renewed run identities only once a run has
  lasted 300 ms; such a batch waits a longer keep delay (100 ms,
  `updateKeepDelayMs`) from its first change, and goes at once when a
  visible change, an effect or the run's end joins it. A run of ten
  thousand kept texts is two updates (its start, then its result with its
  finish) instead of one every batch delay. *2026-11-23:* the script's
  elements below 64 KiB are not ingested by the script's thread either:
  it hands them to the session as they are, and whoever takes the
  session's lock next ingests them first, in their order, the connection
  at its deadline most often. With the interpreter attached, the
  ingestion (encoding, hashing, comparing with the node it replaces)
  held up every other session's script: a server limited by the
  interpreter opened 5 to 6 % fewer sessions a second than with the
  inherited protocol, 3 % fewer since. A session whose lock nobody takes,
  without a connection, holds at most 256 elements or 256 KiB handed
  over before its script ingests them, the interpreter detached. A run
  past its budget learns of its refusal at the next ingestion rather
  than at the element that crossed it; what it sends meanwhile is
  refused all the same.

### 6.3 Acknowledgements and flow control

- **S-13.** The browser acknowledges the version it has *applied*, not
  received, in its next message or after a short delay when it has
  nothing to send. Applied means committed to the replicated tree, not
  payload fetched or pixels painted; effect handling has its own cursor
  (S-15). ACKs and heartbeats are transport controls, not commands that
  change replicated state or themselves require an ACK. The server tracks
  `acked_version`, `sent_version` and bytes outstanding per connection.
  ACKs must be monotonic, in the current connection and epoch, and cannot
  exceed what was sent. R-12 sets the ACK delay and credit limits.
- **S-14.** The writer checks byte credit before enqueueing an update.
  With no credit it stops sending, while the script updates the bounded
  state independently of the socket. When credit returns, the next update
  starts at `sent_version`, not `acked_version`: earlier updates may still
  be in flight. If the server sent through 12 and received ACK 10, its
  next update is 12 to the current version, never 10 to that version.
  On a new connection, replay starts at the browser's applied revision.

  Unsent state changes may be composed from the log. If the gap is no
  longer covered or a snapshot is cheaper, an ordered `SnapshotBegin`
  barrier replaces the state at an explicit revision; later updates start
  there. Large snapshots use bounded chunks with credit acknowledged on
  staging, independently of the applied-version ACK. The client commits
  only a complete, validated snapshot. Staging bytes count against its
  negotiated memory limit; oversized snapshots fail explicitly rather
  than deadlocking behind credit smaller than one snapshot.
  An update larger than the credit window is split at legal commit
  boundaries or uses the snapshot path; an indivisible operation above
  the negotiated limit fails explicitly rather than waiting for more ACKs.

  Byte credit alone does not bound memory. Per-session and global limits
  cover tree nodes, widget values, path dictionaries, retained blob bytes,
  logs, commands, effects, snapshots and network queues, with separate RAM
  and backing-store budgets. Shared bytes are counted once globally and
  reference retention is attributed to the sessions keeping them alive.
  Compact obsolete state, reclaim expired optional effects, and spill
  retrievable blobs before admitting more work. If that cannot fit, reject
  new commands before acceptance or terminate the producing run at a
  cooperative cancellation point with a `resource_exhausted` outcome.
  Reserve bounded capacity for control errors and accepted-command terminal
  outcomes; never block indefinitely on the socket or silently discard an
  accepted command. Arbitrary Python allocations remain outside the
  protocol-memory guarantee.
- **S-15.** State, outcomes and effects have different retention rules:
  - State changes compose to the latest state at each position.
  - Accepted commands keep their result, failure or cancellation until
    acknowledged, within the advertised retention window. Request replies
    and requested-run completions cannot be replaced by a page snapshot.
    Admission reserves outcome capacity; large replies use bounded blobs.
  - Observable effects carry `(epoch, effect_seq)`, their originating
    command/run, and any required position generation or state revision.
    The browser deduplicates and acknowledges **handled** effects, not
    effects merely sent or received. Replies, completion handlers,
    navigation, history, parent messages and authentication redirects are
    ordered across compaction barriers that could change their meaning.
  - Toasts and play-once animations have a bounded retention window and
    may expire while disconnected. Expiration is recorded so the effect
    cursor can advance; it is not reported as successful playback. Value
    assignments may be superseded only when their result is represented
    in state without changing any intervening observable effect.

  A snapshot carries the retained outcomes and pending effects separately
  from current state, with enough context to handle them or an explicit
  cancellation if their target no longer exists. It never infers handling
  from transmission. The compatibility corpus defines each effect's
  ordering, supersession and expiry rule before compaction is enabled.
  Deduplication survives a transport reconnect in the same page. A reload
  may interrupt an effect between execution and saving its cursor; browser
  side effects cannot be promised exactly-once across that boundary.
- **S-16.** Disconnection stops sending, not state production. An already
  running script may finish within S-14's budgets; disconnection neither
  starts new periodic runs nor extends session TTL. Parked sessions retain
  the durable-session policy of coalescing owed background reruns until
  resume. Budget exhaustion has S-14's explicit outcome. Preserving every
  event from an unbounded producer while disconnected is not a guarantee.

### 6.4 What the browser sends

- **S-17.** Each application command is identified by
  `(client_instance_id, seq)`, scoped to its authorized session. The server
  registers a random client incarnation at handshake; `seq` increases by
  one within it. Reload either resumes that incarnation with its retained
  queue and counter or registers a new one, never resets the counter under
  the old identity. A tab identifier (S-32) is separate and is not an
  authorization credential.

  Accepted means validated and admitted to the retained command queue,
  not executed. The server advances `last_accepted_client_seq` only over
  contiguous accepted commands. Gaps are rejected with the expected
  sequence; duplicates return acceptance or the retained outcome rather
  than executing again. Reusing an identity with different content is a
  protocol error. Deduplication records, pending commands and their cursor
  are checkpointed consistently. Retired incarnations are never silently
  reopened when their records expire. `Welcome` advertises retention and
  whether acceptance is in memory or committed to durable storage; no
  durable promise is made without the corresponding write.
- **S-18.** The browser retains unaccepted commands and their immutable
  contents within bounded count, byte and age limits, then retransmits
  them in order after resumption. Only commands not yet assigned a sequence
  and submitted may be locally coalesced. A full queue stops admission
  with visible feedback; it does not silently drop a submission.

  The in-memory queue survives a transport reconnect. Reload recovery
  requires a permitted, bounded tab-local journal; sensitive contents are
  not persisted without an explicit policy. Without that journal, unsent
  or uncertain commands are not claimed to survive reload. After a server
  crash or incomplete restore, commands whose execution cannot be proved
  are reported as `outcome_unknown`, never automatically replayed across
  an epoch reset. Replaying arbitrary external side effects safely needs
  application idempotency or a transaction beyond this protocol.
  *Corrected 2026-10-29:* a command unaccepted for longer than the outcome
  retention is dropped as `expired`, and those queued after it are
  renumbered from `accepted_seq + 1`: kept at their sequence, they each
  failed with `sequence_gap` and the page could do nothing until a reload.
  `Welcome.retained_seqs` names the accepted sequences whose records the
  server still holds; an accepted command missing from it lost its result
  to expiry (a tab asleep longer than `outcomeAgeMs`) and is settled as
  `outcome_unknown`/`expired`, instead of waiting forever for an outcome
  that never comes and filling the queue to `resource_exhausted`.
  *Corrected 2026-12-03:* the browser and the server count the queue the
  same way, the commands awaiting their outcome by encoded length. The
  server counted each command's decoded copy too, about twice its bytes:
  a custom component's value of 1 MiB passed the browser's 2 MiB and broke
  the server's, which closed the connection with `resource_exhausted`
  (a production app, whose component returned a diagram as a base64
  image). A
  command the server cannot hold, beyond its limits or the memory budget,
  is now rejected alone with `resource_exhausted`; its sequence is taken,
  so the commands behind it go on, and the session stays.
- **S-19.** Values and events are separate. Each event has a stable ID
  within its command and the widget values/revision at the time it was
  produced. Two submissions of the same widget remain two events; a
  boolean `trigger_value` is only the representation presented to one run,
  not the event queue. Later typing cannot rewrite an earlier submission's
  values. The dispatcher preserves event order and gives each admitted
  event one dispatch; value-only reruns may coalesce only between event
  barriers. Replaced commands receive a `superseded` outcome. Tests cover
  repeated clicks, chat entries, blur followed by submit, and callbacks.
  This stronger event-admission contract, and the recovery/limit outcomes,
  are explicit differences from Streamlit's pending-rerun coalescing; they
  do not change the Python widget payload shapes (section 7).
  *2026-11-24:* a rerun of the whole app stops the run in progress, which
  ends at its next command or pending await, as in Streamlit; the order of
  events and their one dispatch hold (R-4).
  *2026-12-09:* the one dispatch did not hold under rapid clicks, where a
  click could be lost three ways. Each is closed: a rerun that replaces one
  still waiting for its turn takes that one's events with it; the
  dispatcher hands the session a rerun only once a script has taken the
  one before, which the session would otherwise merge with it; and a run
  that a newer one replaces finishes the callbacks of the events it
  brought before it stops, where Streamlit stops it among them at the
  next use of `st.session_state`. The browser's Stop and its departure
  still stop a run at once.
- **S-20.** Initially rerun commands carry all widget values, as today,
  without `cached_message_hashes`. Python still receives complete state
  for inactive widgets and callbacks. R-11 prototypes a negotiated
  `WidgetPatch{base_revision, changes, removals}` early: the server applies
  it to the retained widget state and reconstructs the complete input.
  Initial connection and a missing base require full state; the command
  is not accepted until its input is reconstructible. A full-state repair
  exchange must not change captured event values or reuse a submitted
  command's ID for different content. The patch does not alter event values
  fixed by S-19. Stop, clear-cache, file-URL and deferred
  download commands keep their payloads; ACKs and heartbeats follow S-13.
  Commands retain today's origin, authentication and per-operation access
  checks, with bounds on decoded size, nesting, widget count, rate and
  outstanding requests. Compression does not bypass decoded-size limits.
  *Delivered 2026-10-05:* `WidgetPatch{base, state, changes, removals}` is
  negotiated through the `widget_patch` capability; the server reconstructs
  the input against the retained widget state when its revision is at or
  before `base`, and otherwise rejects with `widget_base_stale`, on which
  the browser sends the full state under a new sequence. The browser sends
  a patch only when it is smaller than the state. Command rate is bounded
  per connection by `commandRatePerSec` (a token bucket that delays reading
  the socket, losing nothing); widget count is bounded through bytes and a
  100,000-entry cap per patch.
  *Corrected 2026-10-14:* a run that finishes (a fragment's too) drops from
  the retained widget state the widgets the page no longer has, in a
  revision of its own, as the browser's `removeInactive` does. A reloaded
  page seeds its widgets from the retained state before any run: a value
  kept for a widget gone from the page went back with the next command, and
  the widget's callback ran when the page showed it again (a production app,
  after a sign-out that cleared `st.session_state`; also a tab or a menu of
  the previous viewer, open again after the next sign-in).
  *Corrected 2026-10-29:* a stale patch is not sent again behind a later
  rerun, which carries the whole state of its time: resent after it, the
  patch's older values undid the later input. Only its events go again,
  with that newer state; a patch without events is superseded.
  *Corrected again 2026-10-29:* that repair sent the stale submission with
  the later values (submit Alice, then Bob: Alice's submission went with
  Bob), and the later rerun had already run first. The server now rejects,
  with the stale patch, the reruns and patches of the same browser queued
  behind it (`behind_stale`), and those it receives before the browser
  acknowledged the rejection; the browser acknowledges it at once, then
  sends each again as the full state it was sent with, in their order. Each
  interaction keeps its own values and its place.
  The rate no longer stops reading the socket: acknowledgements, snapshot
  receipts and pongs went behind the delayed commands, and a browser that
  answered was timed out. Commands beyond the rate wait in order on the
  server, as many as the announced `pendingCommands` and
  `pendingCommandBytes`; a browser beyond them broke its limits, and its
  connection closes with `resource_exhausted`.
  *Corrected 2026-12-03:* a command beyond them is rejected alone with
  `resource_exhausted` (S-18). Only a client that sends more than it was
  told loses its connection: more commands waiting on the socket than the
  limits, as the browser counts them, a frame larger than
  `pendingCommandBytes`, or more than four times `pendingCommands` records.
  *Delivered 2026-12-03:* a widget value larger than a frame goes apart
  from its command, negotiated through `value_references`: the browser
  stores the encoded `WidgetState` with `PUT /_blitnoi/blob/<scope>/<hash>`
  (BLAKE3, the session's credentials, at most `Limits.value_bytes`, which
  is Streamlit's `server.maxMessageSize`), then sends the command with a
  `ValueReference{widget_id, hash, size, event}` in place of the widget.
  The server binds the stored values to the command at admission, so they
  live as long as it waits, and puts them back into its input at dispatch;
  the script receives the full state as before. A value the server does
  not hold rejects the command with `value_unavailable`, one that does not
  match its reference with `invalid_value`. A referenced event is an event
  barrier (S-19). Values sent apart do not count in `pendingCommandBytes`,
  which bounds the commands only; they draw from `memoryBytes` and wait
  `outcomeAgeMs` at most for their command. After a reconnection the
  browser stores them again before sending their commands, in order.

### 6.5 Resuming

- **S-21.** The browser sends `Hello` with its supported protocol versions,
  capabilities and limits, app/build identity, tab and client incarnation,
  applied `(epoch, version)` and handled-effect cursor, or no saved state.
  Authentication and origin checks remain those of today's handshake,
  including the resume token of [Durable sessions](speci_issue_6602.md)
  under FR-9 and, where issued, S-32's ticket. Neither a session ID, tab ID
  nor a content hash authorizes resumption. S-32 refines FR-8's tab handling.
  *2026-11-24:* durable sessions' resume token and its cookie are removed
  (R-4); the ticket alone authorizes a resume.

  `Welcome` selects a protocol version and capabilities and supplies a
  connection generation, current revision, command cursor/outcomes,
  retention limits and runtime readiness. The session has one active
  writer: takeover fences old connections; a cross-replica restore uses
  an atomic ownership claim and fencing checked before accepting commands
  or committing state. State synchronization sends:
  - nothing, if the browser is at the current revision;
  - the missing updates from the log, if the browser's epoch is the
    current one and the log covers its version (S-22);
  - otherwise a `Snapshot` (S-23).

  Pending effects/outcomes are delivered under S-15 even when the browser
  already has the current state revision.
  Recovery follows S-25. The browser reconciles acceptance/outcomes before
  sending retained commands again (S-18), and executes none against a
  runtime that is still rebuilding. A protocol or app-schema mismatch
  returns a typed incompatibility/reload response rather than repeated
  snapshots. Unknown optional fields may be ignored; an unsupported
  required operation cannot be silently skipped.
- **S-22.** The server keeps a log of its recent updates per session,
  bounded in bytes and in age (R-13). A resumption replays it when it
  covers the gap and costs less than a snapshot. Effects and command
  outcomes follow S-15's separate acknowledgements and retention, even
  when the state log expires. Repeated fetch or resynchronization failures
  have bounded retries with backoff and jitter. *Delivered 2026-10-05:* the
  cost compared is the encoded bytes of the covering log entries against
  the logical bytes of the current state; a replay that would carry more
  than the state is replaced by a snapshot. *2026-11-23:* an acknowledged
  revision also releases the entries through it: a resumption replays from
  the browser's applied revision, which is never behind one it
  acknowledged, so those entries can serve no resumption. Kept for the
  log's age, they held the page's earlier versions, and the session
  protocol took 41 KiB more per session than the inherited one on
  `gdp-dashboard-template` and 100 KiB more on `support-tickets-template`
  in the minute after an interaction; 14 KiB more and none since.
- **S-23.** A `Snapshot` is the whole state of S-1 at one revision, every
  part of it at that same revision, and is followed by updates whose
  `base_version` is that revision, with no gap. Publication pins the state
  and referenced content until transfer completes or its deadline expires.
  The page is an inert representation: one-shot flags are cleared there;
  pending effects and outcomes are carried separately under S-15, based on
  handling, never merely on having been sent. A value assignment already
  represented by snapshot values is reconciled once, not executed again
  after later local edits. Installing a snapshot and then reapplying the
  client's pending edits has one defined order, tested under C-2.
- **S-24.** A browser with no page (a reload) fills `WidgetStateManager`
  with the snapshot's widget values before it renders anything, so that
  each widget starts from its value (`useBasicWidgetState` reads the
  manager first). A browser that kept its page takes the snapshot's
  values, overlays its still-pending local edits, then sends unaccepted
  commands again under S-18 and S-19. Accepted pending commands are not
  submitted a second time. Snapshot installation must not visibly roll
  back an unsent edit merely to replay it on the next update.
- **S-25.** Page readiness and runtime readiness are distinct:
  - When the runtime is retained, reconnecting causes no rerun.
  - After eviction, restart or migration that lost it, the snapshot may
    render immediately, but the server reports `runtime_rebuilding`.
    It restores permitted Python values and runs the script to register
    callbacks, deserializers, fragments, form validators and lazy sources,
    including the existing `on_resume` lifecycle. This is an ordinary
    recovery run, not claimed to be free of application side effects.
  - Pending interactions are bounded and wait until that run succeeds.
    They are checked against the rebuilt widgets before dispatch; removed
    targets get an explicit outcome. Failure leaves a visible recovery
    error, never an apparently usable page whose first callback is lost.

  A durable checkpoint atomically names the replicated state, its revision,
  command recovery records and referenced durable blobs. The state log
  need not be persisted; missing history uses a snapshot. Blob availability,
  ownership fencing and app/schema compatibility are verified on restore.
  A store that gives no answer leaves an owner its lease until the local
  deadline, never longer: it writes again over each head an unanswered
  write may have left. A head it does not know ends it at once.
  A checkpoint is not an atomic transaction with arbitrary application
  effects: interrupted/uncertain commands follow S-18. Keeping the runtime
  resident avoids rebuilding but has a measured memory cost (R-1).

### 6.6 Payloads

- **S-26.** A payload above a threshold is stored once by content (S-6)
  and sent as a reference: the Arrow bytes, Vega-Lite datasets, chart
  specs and component arguments of section 3.2. The reference is the
  BLAKE3 hash of the content, chosen for its speed on large buffers. The
  threshold is set by a benchmark of its own (R-9): a payload fetched
  apart costs a request when the browser does not have it, so the
  threshold of Streamlit's message cache, 10,000 bytes, is only where the
  measurement starts. *Delivered 2026-10-05:* a reference names its field
  by protobuf field numbers from the `Element` root, a repeated field
  followed by the index; Arrow buffers are referenced by field, other
  large contents as a whole element whose reference has an empty path.
  *2026-10-23:* an effect's content above the threshold is sent the same
  way, as a whole element: the effect journal keeps it inline (so a
  checkpoint carries it), the session serves it until the effect is
  handled, and the browser fetches it before applying the effect. An
  effect that still cannot fit a frame fails its run at ingestion
  (`resource_exhausted`), never the connection. *2026-11-23:* to a
  browser that offers `pushed_content`, the body of a reference that fits
  a frame goes on the socket as a `PayloadBody` frame, ahead of the
  update that references it, once per connection: fetched apart, it cost
  a round trip after the update, which made the session protocol 30 ms
  slower than the inherited one through a network of 50 ms on
  `support-tickets-template` (125 ms against 93), and level with it once
  pushed. The bodies count against the credit of the update they precede
  (S-14); a body that does not fit what the credit leaves is fetched as
  before. The browser checks the body's hash before it uses it, keeps
  pushed bodies by authorized scope within 16 MiB, and fetches a body it
  no longer has. The server's content store still holds one copy.
- **S-27.** Payloads are served at `/_blitnoi/blob/<scope>/<hash>`, with
  range requests and an ETag. Physical deduplication by hash grants no
  access: every private request proves both viewer authorization and
  possession by an authorized session. This includes HEAD, ranges and
  conditional requests **before** returning `304`; unauthorized requests
  return a non-cacheable 404. Anonymous private sessions need their own
  credential, not the anonymous/public policy of today's `media.rs`.

  The scope is keyed by the application/tenant and authorization context,
  with a separate context for anonymous private sessions. A hash or scope
  is not a credential. *Delivered 2026-10-05:* the scope is the session's
  epoch, bound to its application; a session's ticket is the credential of
  an anonymous private session. Private bodies are therefore not reused
  across sessions over HTTP, only in the server's content store. Fetch and decoded-content caches use the full
  authorized reference, not a bare hash shared across identities. Network
  errors and authorization failures cannot populate a shared negative
  cache. Payload type, length and permitted use are checked before decode.

  A deployment selects an explicit `blitnoi.*` cache policy:

  | Data policy | Response | Guarantee |
  |---|---|---|
  | Private, default | `private, no-cache`, ETag | Every HTTP reuse revalidates authorization; an authorized unchanged body can use `304` |
  | Sensitive | `no-store` | The browser is instructed not to retain the HTTP response; application caches also exclude it |
  | Public, explicit opt-in | `public, max-age=<n>, immutable` | Shareable without session authorization; only data intended for every viewer |
  | Private with freshness window, explicit opt-in | `private, max-age=<n>, immutable` | No reauthorization during freshness; access revocation is not immediate |

  `private` controls cache placement, not user authorization; `no-cache`
  requires validation rather than forbidding storage
  ([RFC 9111](https://httpwg.org/specs/rfc9111.html#section-5.2.2)).
  `immutable` applies only during freshness
  ([RFC 8246](https://www.rfc-editor.org/rfc/rfc8246.html#section-2)).
  Changing identity or permissions invalidates frontend references and
  decoded caches and rechecks open-session access. Sign-out also requests
  `Clear-Site-Data: "cache"` as supplementary cleanup, not as the access
  control: it clears caches for the origin, including reusable app assets
  ([Clear Site Data](https://www.w3.org/TR/clear-site-data/#clear-cache)).
  Neither cache policy nor sign-out can erase data a viewer already copied.
- **S-28.** A payload lives as long as something references it (S-6):
  a page, a parked page, a snapshot, the log, or a retained reply/effect.
  An authorized active transfer pins it through completion or timeout.
  Durable pages reference durable blobs retrievable from the owning
  replica; they cannot rely on process-local buffers surviving migration.
- **S-29.** Fetching a payload never holds back updates.
  - A change that carries a reference is applied at once, in its turn; the
    position records the reference and its content's generation (S-4).
  - The payload is fetched apart: one request per authorized reference at
    a time, shared by positions that wait for it, with a bounded number of
    requests at once (R-9). A fetch that no position waits for any more is
    cancelled.
  - When the payload arrives, a position shows it only if its epoch, key,
    generation and reference still match (S-4): a `Replace` or `Remove` in
    between makes it obsolete, while a `Keep` or a change of transients
    does not.
  - Until then an inserted element shows its skeleton and a replaced one
    keeps showing the previous element.
  - A failed fetch is retried a bounded number of times, with backoff; then
    the element shows an error in its place. Repeated references to the
    same failed content do not reset its retry budget; a bounded cooldown
    or explicit retry allows another attempt. Authorization failures wait
    for new authorization rather than being retried as network failures.
    *Delivered 2026-10-05:* the explicit retry is the element coming into
    view again after a 30-second cooldown; the content store's own
    cooldown bounds the requests this can cause.
  - Fetch, decode and presentation have separate bounded queues and byte
    budgets. Visible content and interactive results precede offscreen
    prefetch; obsolete queued work is cancelled before decoding. Decoded
    immutable buffers may be reused within the authorized context, while
    mutable element objects and one-shot flags are never shared.
  - Decoding off the main thread is measured where transferable buffers
    and the renderer's interface allow it. Delivering several large
    payloads at once must not schedule all synchronous parsers and React
    commits in one task. R-9 measures main-thread blocking and concurrent
    interaction latency on completion, not just during download. If the
    component-local `Quiver` parser prevents the budget under B-3, that is
    an explicit delivery blocker requiring a scoped design/policy revision;
    moving fetches alone does not satisfy G-4. *Delivered 2026-10-05:*
    protobuf decode stays on the main thread, one element per presentation
    task; `Quiver` parses in render and is not patched. The measured
    long-task blocking on table completion is in
    the field-payload report;
    whether it prevents the budget is the B-3 statement recorded there.
- **S-30.** Lazy dataframe chunks move to the same endpoint
  (`useLazyDataLoader` already awaits a promise). Requests name the dataset
  revision and selection (range, columns, sort/filter), and are authorized
  before resolving to immutable chunk content. Visible chunks take
  priority, outstanding work is bounded, and superseded work is cancelled.
  *Delivered 2026-10-05:* among queued selections, the one whose dataframe
  is in the viewport is taken first; among equals, request order.
  A missing source after runtime loss waits for S-25 or reports an explicit
  unavailable result; an old revision cannot silently return new data.
- **S-31.** Media keeps using URLs. Its ids become hashes of the content and
  of what it is served with (type, file name), and it gains the scope and
  caching of S-27.

### 6.7 The first page

- **S-32.** Bootstrap distinguishes a reload from another tab before
  releasing private state. A live old socket alone proves neither: on F5
  its close may not yet have reached the server. The frontend maintains a
  reload-stable tab identity separately from the resume credential. A
  shared cookie alone is insufficient to choose an active tab's session.
  Tab-local storage may be copied when a tab is duplicated; conflicting
  ownership requires a bounded handoff/old-connection check, not blind
  takeover. An unresolved conflict releases no snapshot and offers retry
  or a fresh session. A distinct tab starts its own session; differing
  identity or app follows durable sessions' FR-9. This refines FR-8.

  The initial HTML may embed a snapshot only when the request already has
  unambiguous authorized session ownership. When tab proof is available
  only after JavaScript starts, serve the shell promptly and resolve it
  through an authenticated bootstrap request or `Hello`. A reservation
  ticket is short-lived, single-use and bound to the session, viewer, tab
  and app. Bootstrap and WebSocket join the same reservation atomically;
  duplicate requests neither create another session nor steal a live one.
  Tickets and resume credentials are never placed in URLs or logs.

  Snapshot lookup time and inline bytes have limits (R-14); storage stalls
  or large snapshots use deferred transfer rather than blocking HTML and
  bundle loading. Snapshot rendering and connection setup run concurrently.
  `Hello` advertises a snapshot revision only after it was installed; if
  the socket wins the race, its synchronization takes precedence over a
  late bootstrap response. Private bootstrap HTML and responses are
  `no-store`, encode embedded data safely, and contain no replayable
  application effects. Runtime readiness remains S-25's decision.
- **S-33.** `blitnoi export` and in-app snapshots use the same `Snapshot`
  format, replayed by the same code, instead of a `ForwardMsgList` and
  Streamlit's static mode: one format of a recorded page, not two (R-6).
  *Delivered 2026-10-05:* the recorded run is still kept as the script's
  `ForwardMsg` stream and reduced to a `Snapshot` at export time, which the
  session frontend installs through its live reducer inside Streamlit's
  static-mode carrier; one replay path, with the stream as the recording.
  Export is a rendering-only projection: it excludes credentials, command
  journals, live outcomes and effect queues, and packages the authorized
  assets needed for offline replay instead of depending on session URLs.
- **S-34.** Rendering HTML on the server, from React, is out of this
  delivery: it needs a JavaScript engine in the server. Any later experiment
  measures bundle transfer, parse and execution, hydration, server CPU and
  first useful paint; a warm HTTP cache removes transfer, not JavaScript
  execution or rendering costs (R-2).

### 6.8 Transport

- **S-35.** The connection layer sits behind an interface: open, send,
  receive, close, and the reconnect state machine of
  `WebsocketConnection.tsx`, which is kept. The WebSocket is the one
  implementation delivered; acknowledgements (S-13) give it the
  backpressure that the browser's WebSocket API lacks on receipt. HTTP/2
  on the browser-facing endpoint is the target for concurrent payloads;
  it may terminate at the reverse proxy, without requiring native HTTP/2
  in every backend. HTTP/1.1 remains functional with reduced concurrency
  and separately reported performance. HTTP/2 multiplexing does not remove
  TCP head-of-line blocking or shared bandwidth contention
  ([RFC 9113](https://www.rfc-editor.org/rfc/rfc9113.html#section-1)).
  Bounded priority queues in S-29 therefore remain necessary. WebTransport
  is deferred until those measurements justify a second transport and its
  fallback. *2026-11-23:* the frames one turn of a connection has ready
  (an update and the effect behind it, an outcome and the update behind
  it, a body and its update) go in one write and one flush. Flushed one
  by one, each took a TCP segment of its own; after an idle connection
  Linux sends ten segments before the first acknowledgement, and the
  eleventh frame of a run waited a round trip: 30 ms of the 105 a click
  took on the BI dashboard demo through a network of 50 ms, 76 since. Protocol negotiation and compatibility (S-21, R-4) apply
  independently of transport; compressed and uncompressed connections are
  compared for latency, CPU and per-connection memory after diffing.
  *Revised (thirtieth increment):* the WebSocket may be held by a dedicated
  worker behind the same interface. Chromium holds back the tasks of the
  page's thread, the socket's messages included, until the frame that
  follows a click has rendered; a worker's thread is not held back. On a
  cross-origin isolated page (`blitnoi.protocol.crossOriginIsolation`, which
  puts `Cross-Origin-Opener-Policy: same-origin` and
  `Cross-Origin-Embedder-Policy: credentialless` on every response), the
  worker writes each frame into a ring in shared memory as well as posting
  it, and the page reads the ring in `requestAnimationFrame`, before that
  frame is rendered: the reply is painted in the frame after the click.
  Frames are applied once, in order, from whichever path brings them first.
  Without isolation the page's own WebSocket is used; nothing else of the
  protocol changes (docs/specs/ui-latency.md).

## 7. Policy

[Extensions policy](extensions_policy.md) §5 rejected forking the frontend,
and the [roadmap](../roadmap.md) listed "a new frontend" as a non-goal. Both
were amended on 2026-10-03, keeping the reason behind them (the page is
Streamlit's, visual parity first) and changing the means:

- The policy's F-1 builds the frontend from Streamlit's sources with a
  patch series; Tier 3 patches those sources instead of the minified
  bundle; a new Tier 4 covers the infrastructure, under rules that match
  this spec's B-3 and C-1; "a new look" replaces the fork among the
  rejected approaches.
- The policy's P-2 holds for the protobufs a run produces, not for how
  they travel.
- The roadmap states the direction: Streamlit compatibility for scripts,
  rendering and behavior, the infrastructure rebuilt for security and
  performance; the non-goal becomes "a new look", and Streamlit's wire
  protocol is no longer promised.

This revision states the behavioral exceptions explicitly: admitted
events are preserved individually (S-19), disconnected decorative effects
may expire (S-15), and exhaustion/recovery has visible outcomes (S-14,
S-18, S-25). These prevent silent loss and unbounded resource use; they are
tested separately from equivalence of a given script's output stream.
The deployment setting of R-4 selects the protocol during validation: the
new one by default since 2026-11-23, the old one on request.
*2026-11-24:* the setting is removed; browsers get the new protocol only
(R-4).
S-25 refines durable sessions' recovery behavior and S-32 its FR-8 tab
rule; release documentation must carry those changes before rollout.
B-3 remains binding: inability to meet the browser budget does not silently
authorize a protocol patch to element/widget components.

## 8. What does not need the fork

These can be done on `main` as well, with Streamlit's bundle:

- **BLAKE3** for message hashes and cache keys (section 2).
- **HTTP/2** for the page and assets (`docs/architecture.md`, Planned). It
  can be supplied by the browser-facing reverse proxy (S-35); native
  backend HTTP/2 is not a prerequisite for prototyping payload separation.
- **Measuring the network.** `bench/ui_latency.py` with a simulated round
  trip and loss, to know what share of an interaction the transport is.

## 9. Compatibility and testing

- **C-1. The run stream stays Streamlit's.** The script still produces
  Streamlit's deltas at Streamlit's `delta_path`s; the diff happens after.
  `tests/test_streamlit_parity.py` (88 tests), `compat/run_e2e.py` and
  AppTest (`LocalSession`) keep reading that stream, unchanged.
- **C-2. Equivalence.** Streams recorded from every app of `compat/` and
  every interaction of its corpus are fed, in the frontend's test suite, to
  Streamlit's `AppRoot` and to the new page tree after the server's diff;
  the two trees must hold the same elements and transients, in the same
  places, with the same run and fragment identities, and the same one-shot
  effects delivered. The corpus includes runs interrupted by `st.rerun()`,
  compilation errors, fragment runs, spinners, and callbacks that set a
  widget to the same value twice. Normal delivery preserves those effects;
  replay, compaction and expiry are checked against S-15's explicit rules.
  Event admission differences in S-19 are tested before producing the
  output stream, not mistaken for tree-reducer equivalence.
- **C-3. Rendering.** The browser tests compare the built frontend with the
  bundle served today (Streamlit's, with the TOML patches), on the same
  apps and the same interactions, by DOM and by screenshot.

  *2026-11-24:* the patched bundle is removed (R-4). The comparison now
  runs against Streamlit itself and against a reference recorded from the
  patched bundle before its removal, when both frontends observed the same
  (`tests/test_session_differential_browser.py`,
  `tests/session_differential_reference.json`).
- **C-4. Custom components** v1 and v2 talk to the page by `postMessage` and
  `WidgetStateManager`, not by the protocol: `compat/run_components.py`
  keeps its 18 of 19.
- **C-5. The app in the browser** (`blitnoi pack`, Pyodide) feeds the
  frontend through its own connection; it moves to the interface of S-35,
  and the diff engine builds for its WebAssembly target as the rest of the
  Rust core does (R-7).
- **C-6. Export.** A page exported before and after the change renders the
  same (S-33).

**Acceptance criteria.**

Extend `bench/ui_latency.py` rather than using WebSocket-to-`RunFinished`
alone as the latency measure. Compare the current protocol and candidate
on the same apps, hardware, browser, Python build and load. Use pages of
100, 1,000 and 10,000 elements; identical, partly shared and personal data;
cold and warm caches; normal and throttled browser CPU; local and delayed
networks with bandwidth limits and loss. Include long disconnects, bursty
input, reconnection storms and gradual concurrency increases.

| Objective | Required measurement |
|---|---|
| Interaction latency | Input to relevant DOM result, then presentation proxy; p50/p95/p99, separating local feedback from server-dependent results |
| Diagnosis | Input/flush, server admission, Python, diff/encode, receive/apply, payload fetch/decode and React commit; correlated by command ID |
| Capacity | Successful interactions/second and active users at the same p95/p99 latency target and error rate |
| Hosting cost | CPU time/interaction, RAM for active and parked sessions, shared blobs, queues and compression contexts; egress and storage operations/bytes |
| Recovery | Time to saved page, runtime readiness and first successful interaction; replay/snapshot/rebuild frequency |
| Browser cost | Main-thread blocking, missed frames, decoded/staging memory, tree visits, allocations and render count |

A two-frame proxy is not a physical pixel timestamp. Retain raw samples
and repeat runs with enough observations to assess tail latency; do not
infer a reliable p99 from a handful of interactions. Set numerical budgets
and a tolerated regression envelope from the baseline before tuning the
candidate. Fewer bytes alone are not acceptance: lightweight interactions
must remain within that envelope, and the target workloads must improve
click-to-result latency or resources at the same service level. Include
storage/spill costs rather than presenting reduced RAM as a free saving.

Functional gates:

- A rerun changing one output on the 17-widget page sends that change,
  `Keep` ranges and run boundaries. Report CPU/allocations as well as bytes;
  a compact range must not clone or rerender every kept element.
- Reconnecting with a current page and a retained runtime sends no rerun
  and no elements. A gap covered by a cheaper replay uses it; an expired
  or larger gap uses a snapshot without losing retained outcomes/effects.
- A missed `RunFinished` completes the pending UI state after resume.
  Replaying an already handled effect does not execute it again in the
  retained page; unhandled effects are not suppressed because they were sent.
- With updates through 12 in flight and only ACK 10, catching up continues
  from 12 without a base mismatch. Old-connection ACKs, future ACKs and
  duplicate messages cannot release credit or corrupt the active state.
- A snapshot larger than one credit window completes through bounded
  staging. Concurrent updates have no gap; replacement during transfer,
  timeout and cancellation release all pins and staging memory.
- Commands sent just before a transport disconnect, received or not,
  produce one dispatch in the retained runtime. Reload after accepting
  sequence 42 does not discard the new page's first command as a duplicate.
  Gaps, reused IDs with different contents and expired incarnations fail
  explicitly. ACKs/heartbeats do not create command or update feedback loops.
- Two admitted clicks on the same button remain two events. Submitting
  "Alice" then typing "Bob" executes the submission with "Alice". Cover
  chat, forms, blur/submit ordering, value-only coalescing and widget patches
  with a missing base, removed widgets or server-side value changes.
- A callback resetting a field to "" does so on each new event, including
  the second. Snapshot installation preserves later pending local edits.
  Text inside a spinner remains when the spinner disappears; `st.rerun()`
  halfway through a script leaves the rest until a successful run cleans it.
- On reload, a saved "Alice" is rendered without waiting for a new script
  run. An old socket whose close is delayed is handled through S-32's
  handoff, not automatically treated as another tab. A distinct live tab,
  including duplicated tab storage, cannot take the first tab's session.
  A late bootstrap snapshot cannot overwrite newer WebSocket state.
- With the runtime lost, the page renders while readiness is rebuilding;
  the first callback, fragment, form validation and lazy chunk work after
  readiness. Missing blobs or rebuild failure produce an explicit error.
- A disconnected finite run completes within budgets. Continuous state
  updates to a slow browser converge within bounded memory. An event flood
  or oversized state reaches the specified limit outcome, without silently
  dropping accepted commands or affecting other sessions' latency budgets.
- With an 8 MB table and a slider, p95/p99 interaction latency stays within
  the declared budget relative to the slider alone, including when the
  table finishes downloading and decoding. Cover payloads from 1 KB to
  50 MB, visible/offscreen content and simultaneous completions.
- Delayed payloads do not block subsequent updates. Replace/remove/reinsert,
  an epoch change and an identity change discard obsolete fetch and decode
  results. Cancellation releases buffers; retries and repeated references
  cannot bypass per-reference retry/concurrency budgets.
- Authorized sessions in the same private cache scope reuse a table body
  after revalidation; the public policy can reuse it without a round trip.
  Sharing a body never shares mutable widget objects or grants access.
- Private GET, HEAD, Range and conditional requests without session access
  return non-cacheable 404, never 304. Test anonymous sessions, different
  users in one browser, permission revocation and identity changes. Sensitive
  data is excluded from HTTP/application caches. Test freshness-window mode
  against its documented revocation delay rather than claiming immediate
  revocation. Test sign-out without relying on cache clearing for access.
- Export remains render-equivalent, works offline with packaged assets,
  and contains no live credentials, command journal or replayable effects.
- Old tabs/new servers and new tabs/old servers negotiate capabilities or
  show a bounded, explicit incompatibility outcome. Rollback, store outage
  and concurrent replica takeover do not create two session writers.
- No protocol patch touches `components/elements` or `components/widgets`;
  failure to meet the decode budget under that constraint remains visible.

Use deterministic state-machine/property tests and fault injection for
command receipt/admission/execution/checkpoint/ACK boundaries, effect
handling, snapshot publication, ownership transfer and crash recovery.
Assert bounded resources, monotonically advancing cursors and eventual
convergence when progress is possible. Uncertain post-crash external effects
must produce the S-18 outcome, not a test asserting impossible exactly-once
execution. Browser tests cover the observable rendering and cache behavior.

## 10. Cost

| Part | Size | Where |
|---|---|---|
| Replicated state with keys, versions, payload resolver | 1,500 to 2,500 lines | `lib/src/render-tree`, `App.tsx` |
| Connection interface, resume, payload cache | 800 to 1,200 lines, `ForwardMessageCache` removed | `connection/src` |
| Outbound | 150 lines | `App.tsx`, `WidgetStateManager.ts` |
| Diff engine, replicated state, versions, log, resume | new | `blitnoi-delta`, `script.rs`, `session.rs`, `ws.rs` |
| Acknowledgements, flow control, request numbering | new, both sides | `ws.rs`, `session.rs`, `connection/src`, `WidgetStateManager.ts` |
| Content store with reference counts | new | `blitnoi-server` |
| Payload store and endpoint | adaptation of `media.rs` | `blitnoi-server` |
| Build from source, patch series, B-3 check | new | `scripts/`, `frontend/` |
| 58 extension patches ported to source | 1,440 lines of TOML rewritten | `frontend/patches/` |
| Snapshot format for export | adaptation | `python/blitnoi/_export.py`, `snapshots.rs` |
| Runtime readiness and recovery, ownership fencing | new | durable sessions, runner, store, frontend |
| Command outcomes, effect retention and resource admission | new | session dispatcher, store, browser journals |
| Cache authorization policies and decode scheduling | new | payload endpoint, resolver, frontend |
| Bootstrap ownership and protocol negotiation | new | HTTP bootstrap, connection layers |
| Equivalence and rendering tests | new | `tests/`, `compat/`, frontend tests |

Line estimates above predate this review and are not delivery budgets.
The inventory's 2 % to 7 % measures changed upstream lines in the affected
files, not the future maintenance effort. Include recovery, security and
compatibility testing in that estimate. Hosting comparisons include new
trees/logs, blob retention, compression contexts and storage I/O alongside
the network and reruns saved, at the same latency and error-rate targets.

## 11. Resolutions

Taken on 2026-10-03. Those that depend on a measurement say which, and what
follows from it.

- **R-1. Memory per session (S-1, S-6).** Measured first, before any
  frontend work, with a prototype of the server-side diff and of the
  content store, behind the current protocol: 5,000 sessions whose pages
  are identical, partly shared, and personal. The budget counts the
  trees, widget values, payloads, logs and network queues. If the personal
  profile does not fit, S-1 and S-22 are revised before anything else is
  built. Measure active/parked sessions, reference churn, simultaneous
  snapshots and long disconnects, with CPU/allocations and storage costs.
  Set both per-session and global limits; compare capacity at the same
  latency target with the current protocol, compression on and off.
- **R-2. Server-rendered HTML (S-34)** is not in this delivery. It comes
  later, with its engine (`deno_core` or a Node sidecar) chosen then, if a
  measurement of first visits shows a gain over S-32.
- **R-3. Keys (S-5)** stay the layout path. Stable keys (the element `id`
  where there is one) and a `Move` change are measured on the corpus of
  `compat/` once the diff works, and adopted only if they improve total
  work/latency or traffic without changing widget identity or effects.
  Dictionary growth and generation reuse are included in the budget.
- **R-4. Transition.** The server keeps speaking Streamlit's protocol,
  behind a setting, while the new one is proven: the rendering tests (C-3)
  compare both on the same server. The switch and old path remain during
  a documented production validation window, with selected-version and
  fallback metrics. Test rollback and mixed browser/server versions before
  rollout. Remove the old path in a later announced release only after the
  latency, cost and recovery gates pass; pin compatible assets throughout
  the window, and never silently reinterpret an incompatible snapshot.

  *2026-11-23:* the new protocol is the default, `enabled = false` the old
  one. Measured against the old protocol: no unexpected Playwright failure
  beyond the 33 documented divergences; a click through a network of 50 ms
  answered in the same time; a first visit as fast or faster on 7 apps of
  8; on two cores of Python 3.13, where one script thread holding the
  interpreter is the limit, 4 % fewer users served at a ramp's peak, as
  many on 3.15t; a session with content as large or smaller, one without
  108 KiB instead of 35 to 52. The production validation window and the
  removal conditions above still apply.

  *2026-11-24:* the new protocol, used by default, was validated in
  production by the user, which closes the validation window. The old path
  goes in two phases. Phase 1 removes what browsers could
  still get: the `blitnoi.protocol.enabled` setting, which now stops the
  server with an error naming the replacement; Streamlit's prebuilt bundle
  with its TOML patches and `scripts/fetch-streamlit-frontend.py`; the
  resume cookie of durable sessions ([6602](speci_issue_6602.md), FR-7),
  which the protocol's tab identity (S-32) replaces; and the
  `?blitnoi_protocol=legacy` query fallback of the frontend (patch 0043).
  Rolling back means installing the previous release. Phase 2 removes
  Streamlit's protocol on `/_stcore/stream`, which the repository's tests
  and tools (`compat/run_e2e.py`, the Python server tests) still speak,
  once they have moved to the session client.

  *2026-11-24:* phase 2 is done too. `/_stcore/stream` answers
  404, and `/_blitnoi/session` refuses a handshake without
  `blitnoi.session.v1` with 400. The legacy socket loop, its session store
  (`session:<id>` entries, resumed by the session ID alone) and
  Streamlit's browser message cache (`RefHash`, `cached_message_hashes`)
  are removed; `global.minCachedMessageSize` and
  `global.maxCachedMessageAge` are accepted and have no effect. Durable
  sessions go through checkpoints only, and
  `blitnoi.sessions.resumeAcrossVersions` is removed. The tests and
  `compat/run_e2e.py` speak the session protocol through a test adapter,
  `tests/session_socket.py`, which gives them Streamlit-shaped `ForwardMsg`.
  A rerun of the whole app now stops the run in progress at its next
  command or pending await, as in Streamlit, where the protocol had made it
  wait for that run to end; a fragment's rerun still waits
  for its turn, and commands keep their order (S-19).
- **R-5. Node.** Building the frontend needs a pinned Node and `yarn`. The
  built bundle is stored with the release artifacts, so that a checkout
  needs Node only to rebuild the frontend (B-1).
- **R-6. One snapshot format.** Export and in-app snapshots use the
  `Snapshot` of S-32 (S-33).
- **R-7. The app in the browser** moves to the transport interface, and the
  diff engine builds for `wasm32-unknown-emscripten` (C-5).
- **R-8. The 58 extension patches are ported first.** Building from source
  with the TOML patches ported to source diffs, and nothing else changed,
  is the first frontend step: it proves the build, and the page must be the one the
  patched bundle gives today, checked by C-3 and `compat/run_e2e.py`.

  *2026-11-24:* done; the TOML patches and the bundle they patched are
  removed (R-4), and the source patches of `frontend/patches/series` are
  the only ones.
- **R-9. Payloads.** The threshold of S-26 and the number of fetches at once
  of S-29 are set by a benchmark: cold and warm browser caches, payloads
  from 1 KB to 50 MB, over browser-facing HTTP/2 and the HTTP/1.1 fallback.
  Include cache-policy revalidation, main-thread decode, render scheduling,
  concurrent completions, RTT/loss, CPU throttling and storage egress.
  Set the slider coexistence budget before tuning the threshold. Report a
  component-boundary blocker under B-3 instead of asserting fetch is enough.
- **R-10. Batching.** *Delivered 2026-10-05:* 4,096 revisions and 8 ms,
  set by the sweep and the 1,000-text profile in the measurements report;
  the delay applies to a batch's first change too (S-12, revised), measured
  in the fast-path report;
  keeps alone wait 100 ms (S-12, revised again), measured in
  the slots report.
  The size and the delay of S-12 are set by measuring
  bytes, renders and click-to-result latency, immediate flush and delays
  from 2 to 8 ms among others. Bound bytes and main-thread work as well as
  element count; do not trade away isolated-interaction tail latency for
  throughput without reporting that regression.
- **R-11. Widget states.** Sending only the widgets that changed (S-20) is
  prototyped with command identities, before finalizing outbound messages.
  Adopt the negotiated patch capability only if reconstructed Python input
  and event barriers remain correct and end-to-end CPU/bytes/latency justify
  it; otherwise keep full widget state as the compatible baseline.
- **R-12. Flow control.** The budgets of S-13 to S-18 are set by slow-browser,
  event-flood, large-snapshot and reconnect-storm tests. Document finite
  defaults for byte credit, ACK delay, queues, staging, retry/decode limits,
  state and blob retention, and the outcome at each limit. A small control
  reserve must allow terminal errors without an ACK or allocation deadlock.
- **R-13. Logs and recovery records.** Bounds for state replay, command
  outcomes and optional effects are measured and configured separately.
  A shorter state log may require snapshots; it must not erase accepted
  commands. Define expiry outcomes and durable acceptance cost before
  promising crash recovery. Validate arbitrary disconnection lengths,
  not just the gaps observed in successful benchmark runs.
- **R-14. Bootstrap.** Measure HTML lookup timeout and inline snapshot
  limits against time to useful page and time to first working interaction.
  Test delayed old sockets, copied tab storage, bootstrap/Hello races and
  stalled stores. Resolve tab ownership before exposing private state.
- **R-15. Delivery budgets.** Record baseline and candidate raw samples,
  declared p95/p99 targets and the tolerated regression envelope before
  performance acceptance. Publish resources at equal service level; include
  blob/store operations, compression and runtime rebuilds. Hash changes,
  WebTransport and server rendering follow measured bottlenecks, not byte
  savings alone. These are acceptance requirements, not claimed results.

## 12. Order of the work

Non-normative. Build and validate these stages behind R-4's rollout setting.
Each stage has a functional and performance gate; production validation
precedes removal of the old protocol.

1. Resolve the command/effect state machines, cache policies and saturation
   outcomes, and write their deterministic failure scenarios. Prototype
   server-side diff/content retention and measure memory, CPU and storage
   (R-1), network latency (section 8) and the baseline budgets (R-15).
2. Building from source, with the extension patches ported (R-8, R-5).
3. Introduce the transport interface and protocol negotiation, then the
   replicated state, acknowledgements, bounded snapshots, command identities
   and effect/outcome handling (6.1 to 6.4). Prototype widget patches (R-11).
   Gate on reducer equivalence, event ordering and slow-browser limits.
4. Resuming (6.5): replay, runtime readiness, atomic checkpoint publication,
   durable blobs and ownership fencing. Inject failures at every admission,
   execution, publication and acknowledgement boundary.
5. Payloads (6.6), lazy chunks and media, with cache authorization, bounded
   fetch/decode/render work, and browser-facing HTTP/2. Gate on the table
   completion/slider test and resources at equal latency, including fallback.
6. The first page, tab handoff, safe bootstrap races and export projection
   (6.7, R-6, R-7, R-14). Test the first real interaction after restoration.
7. Rendering tests (C-3) across `compat/`, mixed-version/rollback tests and
   production validation with published latency/cost/recovery results.
   Retire the old protocol only under R-4's later-release conditions.
   *2026-11-24:* production validation done; retirement under way in two
   phases (R-4).
