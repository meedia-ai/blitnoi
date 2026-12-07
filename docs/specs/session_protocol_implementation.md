# Session protocol implementation checklist

This tracks [the adopted specification](session_protocol.md). The server
selects the source-built frontend when `blitnoi.protocol.enabled=true`, the
default since 2026-11-23; `false` keeps the existing protocol through R-4's
window.

*2026-11-24:* R-4's validation window is closed (0.24.0 validated in
production) and phase 1 of the removal is done, for 0.25.0: the server
serves the source-built frontend and the session protocol only;
`blitnoi.protocol.enabled` and durable sessions' `resumeOnReload` stop the
server with an error; Streamlit's prebuilt bundle, its TOML patches,
`frontend/PATCHED` and `scripts/fetch-streamlit-frontend.py` are removed
(`scripts/pin-streamlit.py` pins a release); exports always write the
session `Snapshot`; `blitnoi pack` always uses the local session protocol.
Phase 2 removes Streamlit's protocol on `/_stcore/stream`, still used by
`compat/run_e2e.py` and the Python server tests. *Later on 2026-11-24:*
phase 2 is done, for 0.25.0 too: `/_stcore/stream` answers 404, the legacy
socket loop, session store and message cache are removed, durable sessions
go through checkpoints only, and the tests and `compat/run_e2e.py` speak
the session protocol through `tests/session_socket.py` (R-4). The increments below
record the state of their day: their mentions of the legacy bundle, the
setting and legacy packs are history. As of 2026-10-05 (eighteen increments,
below), every functional requirement of sections 5 to 8 of the specification
has an implementation with targeted tests, the administrative limits and the
metrics are in place, and [the user guide](../session-protocol.md) documents
enabling, lifetimes, limits, deployment and rollout. What remains open is
listed at the end: the performance acceptance gates of section 9 and R-9 to
R-15, which need measurements beyond those recorded in
the benchmark reports, the compatibility corpus beyond the
differential page, and the production validation window of R-4. A working
transport does not establish completion of those gates. The last whole-project
run on 2026-10-07: 3,736 Python tests pass (12 skipped, the Pyodide browser
suite deselected), the Rust workspace tests and Clippy pass; the release
wheel was last built on 2026-10-05 with both frontends. The
[conformance audit of 2026-10-05](session_protocol_audit.md) lists, rule by
rule, the behavioral gaps to fix before rollout (stale essential effects,
budget faults, build negotiation, resynchronization, command resubmission,
queue feedback) and the clauses still without a test.

Resumed on 2026-10-04 at the interrupted S-33 export work. That slice is now
validated: `frontend/build-session` was rebuilt from the pinned archive and
recorded patches, every packaged file hash was checked, and the native extension
was rebuilt. Targeted checks passed: 332 Rust tests (10 ignored), 46 TypeScript
tests from a fresh patched source tree, and 116 Python/browser tests covering
session checkpoints and exports. Connection TypeScript checking, Rust Clippy,
Rust formatting and Python lint/format checks also passed. These are targeted
results, not the whole-project or rollout gates listed below.

The next slice implements the in-browser transport (C-5, S-35, R-7).
`blitnoi pack app.py -o site --blitnoi.protocol.enabled true` selects it
(*2026-11-24:* always, without the setting, which is removed);
the script's configuration file is also honored, with CLI flags taking precedence.
The source frontend and the Pyodide wheel must both be rebuilt. The packer
checks the frontend's local-transport capability before replacing an output.
Targeted validation of this slice passed: 315 Rust tests (10 ignored), 89
TypeScript tests, and 60 Python/Chromium tests, including the server protocol
and exports. The native and `wasm32-unknown-emscripten` builds, connection
TypeScript checking, Clippy, Rust formatting, Python lint/format checks and
JavaScript syntax checks passed. The frontend was rebuilt from a fresh pinned
archive and its source identity and shipped file hashes verified.

The following slice starts S-30 with revision-bound HTTP lazy dataframe chunks
on the server transport. The negotiated `http_dataframes` capability routes the
existing dataframe client's requests through an authenticated selection resolver
and the shared immutable blob/hash/presentation pipeline. Dataset registrations
must have a verifiable in-memory content revision; unsupported or lost sources
report unavailable explicitly. This does not complete S-30 or the performance
gates. A separate extension patch fixes a stale request-queue closure after
sorting; the protocol patch does not change dataframe components.
Targeted validation passed: 318 Rust tests (10 ignored), 46 TypeScript tests
from a fresh patched source tree, 65 Python tests and 17 Chromium tests covering
lazy rows, session recovery, exports and existing interaction behavior. The
native extension and frontend were rebuilt; the frontend source identity and
all shipped hashes were verified before installing it in `frontend/build-session`.
Application TypeScript checking, the no-server Rust build check, Clippy, Rust
formatting and Python lint/format checks passed. This slice does not rebuild or
revalidate the Pyodide wheel.

The next S-30 increment supports content revisions for Arrow lists (including
large and fixed-size lists), structs, maps and unions, recursively including
dictionary contents. Parent validity/offset buffers and borrowed child buffers
participate in the fingerprint. Unknown nested layouts and extension types
remain explicitly unversioned. Registration verifies the revision again after
capturing the initial chunk and refuses a mixed revision without replacing the
previous registration. Sorted tables are cached against both the sort and the
content revision; modifying and re-registering a borrowed source cannot reuse
an old sorted table. Mutations detected during sorting discard the result.
Validation of this increment passed: 79 Python tests (lazy sources and session
checkpoints), 18 Chromium tests (including nested HTTP chunks, recovery, exports
and existing interactions), and Python lint/format checks. The native extension
was rebuilt to refresh its checkpoint compatibility identity. Frontend sources
are unchanged and the existing verified bundle was used. Fingerprinting still
scans the dataset, including when validating a sorted cache; these checks do not
establish the performance gates or atomic isolation from arbitrary concurrent
writes to borrowed buffers. The Pyodide wheel was not rebuilt in this increment.

The next S-28/S-30 increment includes live resolved dataframe chunks in the
signed, atomically published server checkpoint. A server-local protobuf envelope
carries the existing core checkpoint plus bounded chunk references and bodies;
the browser protocol and frontend do not change. Restoration verifies each body
hash, selection and current node/source generation before installing references
under the restored session's new epoch. Cached selections can resolve while the
runtime rebuilds; selections not captured still return explicit unavailable.
Old scope URLs and stale bindings remain unauthorized.

Chunk deadlines are captured as absolute wall-clock expiry, so time spent without
a process counts against the two-minute retention period; restoration clamps
remaining retention to that limit. Resolving a live reference renews it as before.
Chunk cache changes trigger periodic checkpoints even when the page revision is
unchanged. Materialization cannot publish a new reference across an active save
barrier. Checkpoint/restore reservations account for chunk bodies, and restored
body slices are detached from the enclosing checkpoint before content-store
retention. The build compatibility identity changes with this server format;
previous-build checkpoints are not migrated.
Validation passed: 322 Rust tests (10 ignored), 79 Python tests and 19 Chromium
tests, plus Clippy and Rust/Python format/lint checks. The new browser scenario
waits for checkpoint head publication and ownership release after eviction,
restarts the server in a fresh process, and reads retained rows while the resume
callback is deliberately blocked. Missing selections return `503`; once the new
source replaces the restored binding, old selectors return `409` and old blob
references return `404`. The native extension was rebuilt; the unchanged
frontend bundle was reused. Abrupt-death publication races remain a separate gate.

The first S-31 increment gives byte-backed media in replicated server sessions
a BLAKE3 identity over the complete content, MIME type and optional download
name, with domain separation and length framing. IDs are independent of the
sampled legacy key, registration order and session identity. Immediate and
deferred downloads with the same bytes and serving metadata share their result
ID; different MIME types, filenames, or inline/attachment use remain distinct.
Legacy sampled IDs are retained on non-colliding registrations; collision
fallbacks now include serving metadata, so they cannot reuse incorrect response
headers. File/object-backed sources and Pyodide retain their previous identities.

Cached native media elements rebind image/audio/video/subtitle/download URLs to
the current registration without protobuf transcoding. Captured local file
media retain their original bytes rather than rereading a potentially changed
path. Nested cache replay also records those media for its enclosing cache.
The replay record now includes its original URL; cache key format 3 deliberately
invalidates persisted entries from the previous format, which are recomputed.
This slice covers media identity and replay only: `/media` still uses its
existing authorization and HTTP cache behavior, and does not yet meet S-27.

Validation for this increment: 325 Rust tests passed (10 ignored), 121 Python
cache/media regressions passed, and 20 Chromium flows passed, including cached
images across sessions and immediate/deferred downloads with distinct serving
metadata. The native extension was rebuilt; Clippy, formatting, Python lint and
the native crate's no-default-features check passed. The unchanged frontend
bundle was reused; the Pyodide wheel was not rebuilt for this increment.

A second S-31 increment shares the media identity implementation in
`blitnoi-delta` between the server and the Pyodide native module. Byte-backed
media in local protocol sessions now have the same complete BLAKE3 identities
as on the server, including deferred results produced outside a script run.
Local legacy sessions keep their sampled IDs when unambiguous, but collisions
compare MIME type and download name as well as bytes before reusing a URL.
Tests cover collisions outside the sampled byte ranges, inline versus attachment
metadata, reversed registration order, and equivalent default/explicit names.
File/object-backed sources still need immutable content capture and identities;
the local Service Worker cache retains its existing scope and access behavior.

Validation for the second increment: 326 Rust tests passed (10 ignored),
44 Python tests passed, and 9 Chromium flows passed using a rebuilt Pyodide
wheel and native extension. Browser coverage exercises both local transports
and the server media flow; downloaded bytes, filenames, MIME types and protocol
IDs are checked against the server's shared implementation. Existing navigation,
uploads, reload persistence and cooperative background work also pass. Clippy,
Rust/Python formatting and Python lint passed; frontend bundles were unchanged.

A third S-31 increment captures proxied disk/object media before registration
in replicated server sessions. Reads and hashing use 1 MiB chunks outside the
media lock; a private spool file serves the captured bytes even if the original
source later changes or disappears. Its BLAKE3 ID matches byte-backed media
with the same content, MIME type and download name. New registrations capture
new content rather than reusing the original path/URL identity. Deferred source
downloads use the same policy, and object MIME inference precedes hashing.
Source metadata is checked after capture; observed changes or short reads fail
registration. This does not guarantee an atomic source revision on backends
without trustworthy version metadata, but the ID always covers the captured
bytes actually served.

Spool reservations are limited to 1 GiB per process, counting in-progress
captures and active transfer leases, with a minimum 4 KiB charge per file.
Admission failure reports `media_snapshot_budget_exhausted`; a duplicate capture
temporarily needs its own reservation before deduplication. Cleanup deletes the
spool after its last reference or response lease ends. These are process-local
copies, not durable recovery storage; crash-leftover collection, configurable
quotas and cache replay retaining source snapshots remain pending. Legacy server
sources keep their streaming behavior, and explicitly presigned object downloads
still use external URLs. Local Pyodide file registration now returns the canonical
ID of its captured in-memory bytes; remote object sources remain unsupported there.

Validation for the third increment: 329 Rust tests passed (10 ignored),
44 Python tests passed, and 9 Chromium flows passed. Coverage includes mutation
and deletion after registration, bounded range transfers surviving reference
cleanup, spool admission, immediate/deferred identity parity and serving metadata
across byte/file/object sources. Native and Pyodide extensions were rebuilt;
Clippy, Rust/Python formatting and Python lint passed. Frontend bundles were reused.

A fourth S-31 increment retains the captured file/object media of cached
audio/video elements instead of replaying their original mutable source handles.
`cache_resource` keeps a native immutable source lease: hiding the page does not
delete the spool, replay re-registers the same source for the current session
without recopying it, and clearing the last cache owner releases that lease.
Nested cached functions propagate the retained source through their replay
records. These references remain charged to the existing spool budget.

`cache_data` serializes the captured bytes, MIME type and optional download name,
so its persisted entries can replay in a fresh process after the original file
or object has disappeared. Pickle materializes those bytes in memory; this is not
a streaming persistent-media store, and large media in data caches retain the
usual serialization/memory cost. Pyodide uses the corresponding immutable byte
holder. Cache key format 4 invalidates older entries containing mutable source
handles, which are recomputed. Legacy uncaptured server sources and explicitly
presigned URLs retain their existing behavior; this increment adds no media
authorization or HTTP cache policy.

Validation for the fourth increment: 126 Python tests and 11 Chromium flows
passed. The server tests delete both original sources, hide all referencing
elements, replay through nested caches in another session, check spool release
after cache clearing, and restart the server against persisted data-cache entries
without recomputation. Both local transports replay cached captured files through
the rebuilt Pyodide wheel. Native rebuilding, Clippy, formatting and Python lint
passed; the frontend bundles were unchanged.

A fifth S-31 increment scopes server media and download URLs to their session
epoch: `/media/<epoch>/<hash.ext>?s=<session>&g=<proof>`. DOM media requests
cannot supply protocol headers, so a keyed, domain-separated proof binds the
media ID to the session, epoch and tab without exposing the resume ticket.
This is a limited bearer capability: possession of the complete URL delegates
access to that media, subject to the signed-in viewer check when applicable.
The server verifies the application, active owner lease, epoch/tab, registered
media grant and viewer before GET, HEAD, range or conditional responses.
Physical content sharing alone grants no access, and protocol-only media cannot
be fetched through an unscoped legacy alias. The authentication middleware
delegates these URLs to the media handler so denial is a non-cacheable `404`,
including for a signed-out viewer, rather than a login redirect.

Media now use the configured S-27 payload cache policy: private revalidation
by default, sensitive `no-store`, or explicitly selected private-fresh/public
max-age. The public policy omits the bearer proof and viewer requirement;
session scope and registration still apply at the origin. Responses carry
content-derived ETags and handle If-None-Match, If-Range and HEAD. Private
responses vary on Cookie and Authorization; authorization precedes a `304`.
Cached elements rebind URLs for the replaying session. Offline exports flatten
scoped URLs and remove their live proofs before serializing the snapshot while
packaging the same media bodies. Legacy registrations and local Pyodide URLs
retain their previous serving policy. (*2026-11-24:* packs no longer have
legacy registrations; local media URLs are always session-scoped.)

Validation for the fifth increment: 330 Rust tests passed (10 ignored),
66 Python tests passed and 22 Chromium flows passed. Coverage includes all four
cache policies, wrong proofs/viewers/apps/tabs, expired ownership, unregistered
session access, legacy alias denial, cached replay and offline export after
server shutdown. Authenticated browser tests also reject copied URLs after
sign-out and in a separate anonymous context. Native and Pyodide extensions
were rebuilt; Clippy, Rust/Python formatting and Python lint passed. The
unchanged frontend bundles were reused. This does not complete S-31/S-27:
local Service Worker scope/cache parity, durable media recovery and the wider
permission-change/frontend invalidation audit remain pending.

A sixth S-31 increment implements private media serving for the local Pyodide
transport. URLs include the local session ID (also its protocol epoch), while
the Service Worker routes each fetch to the requesting browser client and its
dedicated runtime through a reply port. The runtime looks up the full scoped
reference before serving or returning a conditional response. Possession comes
from that browser client/runtime channel, not the URL: copying even the complete
URL to another tab cannot read the first tab's media. Reload creates a new
session scope and invalidates the previous URLs without affecting other tabs.
This is isolation between cooperative local sessions, not a security boundary
against scripts already running with the same origin's privileges.

Protocol media stay in the live runtime instead of origin-wide persistent
CacheStorage. Legacy cache entries, including aliases left by older packs,
cannot answer a protocol session's media requests. The default response policy
is `private, no-cache`, with a content-derived ETag, authorization before `304`,
HEAD, single/suffix ranges and If-Range handling; denied references return
`404, no-store`. Registration and lookup respect a hosted app's base path.
The Service Worker limits pending media requests to sixteen per browser client,
with a ten-second timeout and a non-cacheable `503` when the runtime stalls.
An already running synchronous Python turn can therefore delay media reads.
Legacy transports keep their cache behavior after confirmation by their runtime.
(*2026-11-24:* the legacy local transport, the Service Worker's
`blitnoi-media` cache and its unscoped `/media/<id>` route are removed; a
legacy pack keeps working as it was built, but a new pack deployed over it at
the same URL leaves its open tabs without their media until they reload.)

Validation for the sixth increment: 20 Python/runtime tests and 9 Chromium flows
passed (one isolation test is intentionally skipped for the legacy transport).
Coverage includes cached audio replay, canonical immediate/deferred download
identities, subdirectory hosting, two tabs, stale cache entries, reload,
conditional/range authorization, worker admission and timeout cleanup. The
Pyodide wheel was rebuilt; Python lint/format and JavaScript syntax checks
passed. Native Rust and frontend bundles were unchanged. Explicit local
sensitive/public/private-fresh policies, local media reclamation and memory
budgets, and durable media recovery remain pending.

A seventh S-31/S-27 increment carries `blitnoi.protocol.cachePolicy` and
`cacheMaxAge` from script configuration and CLI overrides into packed apps.
The packer validates policy names and the same 0–31536000 second range as the
server before replacing an output. The runtime validates the manifest again
before starting Pyodide; omitted fields in older manifests keep private/300
defaults. The effective values are also visible to Python's configuration API.
Local media emit the selected private, sensitive, private-fresh or public
headers on GET, HEAD, range and conditional responses. Sensitive responses use
`no-store`; protocol bodies remain authoritative live-runtime resources and no
HTTP response copies are written to application caches or CacheStorage.

Explicit public media use `/media/public-<session>/<hash.ext>`. The Service
Worker can ask its controlled window clients for that reference, and each
runtime independently verifies both public policy and exact registration.
Changing a private URL's scope spelling cannot publish it. Another tab can read
a public URL without possession of the producing session; private policies
still require the requesting client's runtime. Publication lasts while the
producing runtime is live. This shares data within the same browser/Service
Worker context, not through the static host to other browsers or devices.
It creates no persistent public-media registry. Public discovery is capped at
sixteen window clients; pending requests are capped at sixty-four per Service
Worker as well as sixteen per client. Excess work and stalled runtimes return
non-cacheable `503` responses; definitive missing references return `404`.

The freshness policies declare their configured HTTP freshness window; this
slice adds no separate Service Worker response cache that skips runtime reads
during that window. Freshness/performance behavior across browsers still needs
measurement. Media reclamation and body-memory budgets, durable media recovery
and the broader revocation/rollout audits also remain pending.

Validation for the seventh increment: 28 Python/runtime tests and 12 Chromium
flows passed (four protocol-only cases are skipped in legacy mode). Tests cover
configuration precedence, rejection before output replacement, manifest
validation, all policy headers, conditional/range access from another tab,
public producer closure, false public scopes, and per-client/global admission
cleanup. The Pyodide wheel was rebuilt; Python lint/format, JavaScript syntax
and diff checks passed. Native Rust and frontend bundles were unchanged.

An eighth increment begins local media admission/lifetime accounting.
`blitnoi.protocol.localMediaMaxBytes` configures each runtime media store,
defaulting to 64 MiB, with accepted values from 4 KiB through 1 GiB. The Python
and JavaScript stores each enforce the limit; bodies held by both therefore
cost up to twice that configured capacity. Each unique registration charges
its body and serving metadata, with a minimum 4 KiB charge. Deferred callable
references also consume 4 KiB in the Python store. Duplicate canonical media
reuse their existing registration without another cross-language body copy.
Admission reports `local_media_budget_exhausted` before publication and keeps
previously admitted media readable. Failed sink publication does not consume
Python quota; file reads are bounded by the configured limit plus one byte.

A new local session clears its automatic media/reference owners in both stores.
A user-owned cached value can outlive that scope and re-register, subject to
the new session's budget. Entries remain retained throughout a live session:
this avoids evicting media still referenced by page/history/outcomes, but is
not yet collection after the last protocol reference disappears. User cache
objects, format conversion, temporary transfer copies and allocator overhead
are outside this store admission accounting; it is not a browser RSS bound.
Durable server-media restoration and complete transfer/lifetime accounting
remain separate work.

The UI latency harness now compares legacy and session transports on the same
apps with alternating run order, retaining raw samples, binary/frontend
identities and observable text/widget state. Its selected-page comparisons
start compatibility/performance evidence collection, without closing the full
corpus, p95/p99, load or rollout acceptance gates.

Validation for the eighth increment: 53 Python/runtime tests and 13 Chromium
flows passed (five protocol-only cases are skipped for legacy mode). Coverage
includes quota configuration, duplicate admission, deferred references/results,
bounded file reads, publication failure, cached replay into a fresh scope, and
repeated browser reruns with a full budget while accepted media remain readable.
An initial legacy IndexedDB reload check timed out; its diagnostic reproduction
and the subsequent complete browser suite passed. Native release and Pyodide
builds, Python lint/format, JavaScript syntax and diff checks passed.

The first paired UI comparison
records 480 measured interactions across four pages and two repetitions. All
eight comparisons match the selected observable text/widget states and results.
The text/slider cases expose slower session-protocol DOM results, with substantial
variation across repetitions; performance acceptance remains open. It identified
Keep/run-metadata invalidation and synchronous commits per update as profiling
targets. Raw samples and build identities are retained with that report.

A ninth increment implements bounded live update composition for S-12. Both
server and local transports select at most 64 retained revisions and a
conservative frame-byte budget before copying their operations. Composition no
longer clones the entire replay suffix before selecting the effect-barrier
prefix. Adjacent compatible Keeps still compact into ranges. Atomic revisions
are never split: an individually oversized revision retains the staged-snapshot
fallback, with the preceding updates acknowledged first.

Live batches stop before a new RunStarted and immediately after RunStarted or
RunFinished, so callbacks cannot accidentally observe the tree of a later run
composed into the same update. On the server the first update after an idle
interval or run boundary is immediate; subsequent partial batches wait until
four milliseconds after the preceding update. Arrivals do not extend that
deadline. Full batches, run boundaries and effect barriers bypass the delay;
outcomes, heartbeats, incoming commands and ACKs remain independently serviced.
The timer participates in the socket event loop and does not hold the replica
lock while waiting. State credit advances only when the batch is emitted.
The local transport uses the same bounded composition without a new timer.

The 4 ms / 64-revision values remain provisional, not accepted R-10/R-12 tuning.
One revision can contain multiple operations, including atomic cleanup, so this
is not a bound of 64 renderer nodes or a browser main-thread time budget. The
client still clones kept nodes to renew run metadata and synchronously commits
each update; the S-8 allocation/rendering requirement remains unfinished.

Validation for the ninth increment: 314 Rust unit tests passed (10 ignored),
plus seven socket integration tests and 26 Chromium cases (five protocol-only
cases skipped for legacy Pyodide). Tests cover bounded replay, compact Keeps,
run/effect barriers, non-sliding deadlines, incremental large pages, credit and
snapshot ordering, forms, effects, reconnect/recovery, exports, lazy dataframes
and local transport. A dataframe recovery test now waits for request completion
rather than trying to read a response whose body can still be cancelled. Native
release and Pyodide builds, Clippy, Python lint/format and diff checks passed.

The before/after batching comparison
records 960 interactions. Selected observable states/results match in both
transports and across the two binaries. Session medians improve from 295–302 ms
to 42–44 ms for 200 texts, and from 55–59 ms to 26–29 ms for 40 sliders. The text
case still trails legacy by 20–23% in the after measurement; timings vary on the
other pages. These measurements do not close performance or tail-latency gates.

A tenth increment reduces client-side index work for S-8. Run metadata renewal
keeps the existing path/content validation and index entries; a repeated Keep
with identical run, fragment and script identity reuses its node. Compact key
ranges are visited directly without constructing an expanded key array, and a
range containing exactly the configured node capacity is accepted. Whole-update
rollback still restores both nodes and path indexes after any later failure.

The render adapter separates unchanged paths from relocation/removal/insertion.
It caches sibling order until the corresponding parent structure changes,
removes empty parent indexes directly instead of scanning every parent on each
update, and reuses position metadata when path and active script are unchanged.
Relocation and removal invalidate the affected caches, including empty block
paths. Run/fragment renewal still creates immutable render nodes as required by
the existing React boundary; prior views retain their original run identities.
This is partial S-8 work: renewing a different run still copies each kept node,
affected ancestor child arrays are rebuilt, and React still commits each update.

Validation for the tenth increment: 21 targeted TypeScript tests, 63 Python
frontend-patch tests and 26 Chromium cases pass (five legacy Pyodide skips).
Connection/library TypeScript checks, the pinned source build, its eight-patch
B-3 check and output hashes, native release rebuild and diff checks pass.
Targeted ESLint reports the same 21 errors and one warning as the unmodified
four source files; no new diagnostics were introduced. Upstream `make check`
does not run its checks with the installed uv 0.9.24 (it requires >=0.11.8),
despite printing a success banner, so only the explicit checks above count.

The Keep/index comparison records 480
interactions with the same native binary and old/new frontend bundles. Selected
states and results match throughout. Smaller-page session medians improve in
this series, while the 1,000-text page stays near 225 ms and legacy timings also
vary. No general latency improvement or performance acceptance is established.

An eleventh increment adds a React memo boundary around the core leaf renderer.
When an immutable parent tree changes, unchanged sibling nodes can now skip
parent-driven rendering. React's standard shallow props comparison includes the
whole node identity and all renderer props, including widget disabling; no
custom comparator hides run, fragment, payload or effect changes. Context
updates continue to reach the renderer and its descendants, preserving fading
and fragment behavior. Renewed nodes still render even when their element
payload is physically shared. The patch changes only the core adapter, within
B-3; stock element/widget component implementations remain intact.

This removes repeated leaf rendering for unchanged siblings within a run. It
does not eliminate immutable Keep node copies, ancestor arrays, tree traversal
or the synchronous commit per update. Those parts of S-8 and the broader
main-thread/performance acceptance remain open.

Validation for the eleventh increment: 163 targeted TypeScript tests, 63 Python
frontend-patch tests and 26 Chromium cases pass (five legacy Pyodide skips).
Coverage includes untouched sibling render suppression, payload replacement,
fragment/context staleness, shared-payload Keep renewal and widget disabling,
plus existing forms, one-shot effects, reconnect, exports and local transport.
Targeted ESLint, library TypeScript checks, the nine-patch B-3 guard, pinned
source build and bundle hashes, native release rebuild and diff checks pass.
Upstream `make check` still cannot execute with installed uv 0.9.24 versus its
>=0.11.8 requirement; its success banner is not counted as validation.

The leaf-render comparison records
480 interactions with identical selected results before/after and across both
transports. On 1,000 texts, session median latency falls from 222–228 ms to
89–91 ms while the median message count stays at 21. The session path still
trails paired legacy medians by 19–23%; smaller-page results vary. This does not
close the broader compatibility, main-thread or tail-latency acceptance gates.

A twelfth increment makes the server's immutable media spool admission limit
configurable through `blitnoi.protocol.mediaSnapshotMaxBytes`. The default stays
1 GiB per process, with a minimum 4 KiB charge per captured file, including empty
files. For example, this `config.toml` entry sets 256 MiB:

```toml
[blitnoi.protocol]
mediaSnapshotMaxBytes = 268435456
```

The CLI flag is
`--blitnoi.protocol.mediaSnapshotMaxBytes 268435456` and the environment variable
is `STREAMLIT_BLITNOI_PROTOCOL_MEDIA_SNAPSHOT_MAX_BYTES`. Accepted values are
integers from 4096 through 18446744073709551615 bytes; zero does not disable the
limit. This is an administrative startup option, not script-settable.

Admission and configuration share a lock. Each capture owns a reservation that
survives in-progress writes, page/cache ownership and active response leases.
Failed file creation returns its reservation without deleting an existing file;
release follows the last source/response reference. Reconfiguration preserves
the current charge and rejects a limit below it. All protocol servers in one
process share this budget; starting one applies its configured limit. Legacy
servers do not reconfigure it. A duplicate capture still needs a temporary
reservation before deduplication. Exhaustion continues to report
`media_snapshot_budget_exhausted`, without registering the rejected source.

This bounds admitted live file/object captures, not total disk or memory usage:
crash leftovers and failed file deletion still need sweeping, byte-backed media
and cache serialization need separate accounting, and durable media recovery
remains open. Pyodide keeps its independent `localMediaMaxBytes` setting.

Validation for the twelfth increment: 34 Rust media tests, 76 Python media/config
tests and all six Chromium media scenarios pass. New coverage includes concurrent
admission, minimum per-file charges, integer overflow, failed file creation,
reconfiguration with live reservations, and release after cache/response owners
disappear. Browser tests exercise the actual CLI limit at 4 KiB and 8 KiB,
file/object capture, cross-session exhaustion and downloads already admitted.
The native release build, Clippy on both modified crates (all targets, warnings
denied), Rust/Python formatting, targeted Ruff and diff checks pass. No frontend
patch or Pyodide runtime change was needed.

A thirteenth increment completes the S-30 resolver contract. A lazy source's
id now names its registered content revision at its place on the page
(session, coordinates, revision and page size, hashed), instead of a random
id: a runtime rebuilt in another process that registers the same rows at the
same place yields the same id, the rerun keeps the node and its generation,
and the selections the checkpoint did not capture resolve against the rebuilt
source. Unversioned sources keep random ids. External sources can be
versioned explicitly: `bn.ext.lazy_source(data, revision=...)` wraps a Polars
LazyFrame or any `DataframeSource` object with its author's revision, and a
source class may define its own `revision()` method; a subclass inheriting the
in-memory computation is still unversioned. The resolver verifies the declared
revision before and after loading, but cannot verify the data behind it. The
request gains a `blitnoi_columns` projection (registered field 1011), validated
on the server (at most 256 unique names) and by Python against the schema; a
filter belongs to the source's identity, not to a selection, so there is no
filter selector. The runner's outcome codes keep their meaning on the wire:
`invalid_selection` 400, `resource_exhausted` 413, `dataframe_source_unavailable`
503, `dataframe_revision_changed` 409; anything else is 409
`dataframe_revision_unavailable`. A selection now waits up to five seconds for
a checkpoint save or a runtime rebuild to end instead of failing at once with
503, so cells a viewer scrolls to during a save are not reported as errors.

The local Pyodide transport answers `DataframeChunk` backend operations from
the same Python resolver: versioned sources use `load_revision_chunk` with
the server's bounds and outcome codes, unversioned ones the legacy chunk path.
No frontend change was needed; the browser falls back to the backend-operation
client when `http_dataframes` is not negotiated. The legacy bundle still needs
a scroll after sorting before it loads the sorted rows; the source build has
patch 0007 for that. The revision scan measurement
records about 0.4 ms per MB of table per scan and a sorted copy of the table's
size per sort; the sorted-chunk cache check no longer scans the table a third
time. Source-side working memory stays outside the protocol-memory guarantee.

Validation for the thirteenth increment: 65 Python lazy-dataframe tests, 2
local-runtime driver tests (legacy and session), 4 Chromium server flows
(nested chunks, and the restart flow with replaced and with unchanged rows),
2 Chromium Pyodide flows (both transports, rows beyond the first page and a
descending sort served by the worker runtime), 7 Rust integration tests and
the dataframe/checkpoint unit tests pass. The native extension and the Pyodide
wheel were rebuilt; Clippy, Rust formatting and Python lint/format pass.

A fourteenth increment closes the S-31/S-27 lifetime and access items.
Captured file/object media now spool into one folder per server process,
`<temp>/blitnoi-media-<uid>/<pid>-<uuid>/` (`<temp>/blitnoi-media/` on
Windows), held by an exclusive lock on its `.lock`
file: starting a protocol server, or capturing, deletes the folders whose lock
is free, which belonged to processes that died. A spool file whose deletion
fails stays charged to `mediaSnapshotMaxBytes` until a retried deletion or a
sweep removes it, with a warning logged, so the admission limit bounds disk
use rather than only live reservations. Grants record the viewer the session
had when the app showed the file: after a sign-out in an auth-optional app, a
URL granted to the signed-in viewer no longer serves the anonymous holder of
the session until the app shows the file to that viewer again; the public
policy keeps checking the session only. Presigned object downloads, a bearer
capability the store honors without the session's authorization, are issued
under the session protocol only with the explicit public and
freshness-window policies; private and sensitive deployments serve the
captured object through Blitnoï with possession checked on each request.

Durable checkpoints (format 2) carry the bodies of the media the page shows,
within `blitnoi.protocol.checkpointMediaMaxBytes` (default 16 MiB, 0 to
disable; 1 GiB at most), read outside the replica lock before the capture,
with their places. A restored page keeps the URLs of the epoch its checkpoint
was saved in until its rebuild run replaces them: the same session, ticket,
tab, viewer and grants authorize them, and the bodies are registered for the
restored session before any run, so the restored page shows its images while
`on_resume` still blocks the rebuild, even when the original source and the
dead process's spool are gone. Bodies above the budget are left out and come
back with the rebuild run. The page and its chunks keep their 32 MiB limit;
media have their own. Previous-build checkpoints are not migrated.

The local Pyodide stores reclaim media by reference: a whole run forgets the
places that showed media and refers to them again as the script registers
them; media no place shows after the run go from both the Python store and
the worker store, releasing their charge, and a download produced on request
survives one cleanup, as on the server. Legacy packed apps keep their cache
behavior (*2026-11-24:* as they were built; Blitnoï no longer packs them). Deferred references release their 4 KiB charge with their place.

Validation for the fourteenth increment: 39 Rust media/checkpoint unit tests
(spool sweep with a held lock, deletion failure retention, grants by viewer,
media across save/restore with a corrupt body and an oversized one), 7 Rust
integration tests, 11 presign tests, 4 local-runtime driver tests, 31 Chromium
media/protocol flows including the new restart flow with a blocked rebuild,
and the full Pyodide suite (15 passed, 5 legacy skips) pass with the rebuilt
native extension and Pyodide wheel. Clippy, Rust formatting and Python
lint/format pass. Still open: local HTTP freshness measurement across
browsers, transfer-memory accounting, and the frontend-side cache
invalidation audit on identity change (decoded caches are keyed by connection
generation, DOM media by URL and server revalidation).

A fifteenth increment completes the extension inventory.
[`frontend/patches/INVENTORY.md`](../../frontend/patches/INVENTORY.md) maps
each of the 58 TOML patches of the legacy bundle to the source patch and files
that port it, and to the session-frontend test that exercises it;
`tests/test_session_extension_inventory.py` checks that every TOML file has a
row, that each named file is touched by the named patch, that the ports in
protocol patch 0003 (`App.tsx`, `WidgetStateManager.ts`) stay out of the
component folders (B-3), and that every `extension` entry of the series ports
at least one TOML file. `tests/test_session_differential_browser.py` runs the
same app on the legacy bundle and on the session frontend, on the server
transport, in a French browser: every input widget kind, a value assigned by
a callback over a later local edit, a required form field refused then
accepted, a fragment rerunning alone, a toast, a sparsified table, cell
tooltips, browser storage, focus, translated built-in texts and the branded
main menu. The observable state (texts, widget values, labels, alerts,
toasts, focus, storage, hidden labels) is compared step by step and must be
identical; each extension's effect is asserted on the session side as well.
This covers C-3 by DOM state for that corpus, not by screenshot and not for
`compat/` as a whole.

Validation for the fifteenth increment: the inventory check and the
differential flow pass on the current legacy and session bundles.

A sixteenth increment exercises recovery across actual processes and stores.
`tests/test_session_checkpoints_processes.py` runs an owner process and
claimant processes against one store, with the lease shortened in both to a
few seconds: a SIGKILLed owner leaves no release checkpoint, claimants are
refused as busy until its lease lapses, then exactly one of four concurrent
processes claims with the next fence and the last complete checkpoint, and a
release hands the session over at once while the releaser's later publication
is refused as expired. The three scenarios run on the file store always, and
on Redis and MinIO when Docker has their images, so the Redis Lua
compare-and-exchange and the S3 conditional writes are now exercised for
checkpoint heads. A storage-stall test shows that a data write outliving the
local lease publishes no head and leaves the previous checkpoint current.

Uploads are process-local: on restore, a file the restoring process does not
hold is dropped from its uploader's value before the rebuild run, so the page
and the Python runtime agree that it is gone instead of a chip whose bytes
nothing can read. Eviction in the same process keeps its files, as before.
Upload bodies are not checkpointed; this is the documented lifetime.

Validation for the sixteenth increment: 9 cross-process flows (3 stores), 22
checkpoint unit tests and the Rust checkpoint test with an upload value pass;
Clippy and formatting pass.

A seventeenth increment completes administrative limits, telemetry and the
user documentation. Every protocol limit is now a `blitnoi.protocol.*` option
set at startup: the sixteen wire limits `Welcome` advertises (`creditBytes`,
`frameBytes`, `snapshotBytes`, `ackDelayMs`, `pendingCommands`,
`pendingCommandBytes`, `maxNodes`, `maxPathDepth`, `stateBytes`, `logBytes`,
`logAgeMs`, `outcomeAgeMs`, `effectAgeMs`, `effectBytes`, `pendingEffects`,
`inlineBytes`) and the process budgets (`contentBytes`, `contentEntries`,
`memoryBytes`, `chunkRetainedBytes`, `chunkWorkers`, `updateBatchSize`,
`updateBatchDelayMs`, `updateKeepDelayMs`, `ackTimeoutSecs`). The server
validates bounds and
consistency (frame within credit, inline within frame, log within state, state
memory above content, chunk retention within content) and
refuses a second, different configuration in the same process; scripts cannot
change them. The defaults are the provisional measured values, except
`stateBytes`, raised on the server from 32 MiB to 256 MiB: a session's state
counts the bodies of its referenced payloads, and the first payload
measurement showed a 33.6 MB table, which the legacy transport renders, failing
with `resource_exhausted` under the old default. The browser still only lowers
credit, frame and snapshot. The local Pyodide transport keeps the crate's
defaults, its content being inline.

`/_stcore/metrics` gains the protocol's families: the budgets and their use
(`blitnoi_protocol_sessions`, `accounted_bytes` and `accounted_limit_bytes`,
`content_bytes`, `content_limit_bytes`, `content_entries`,
`credit_limit_bytes`, `media_snapshot_bytes`, `media_snapshot_limit_bytes`,
`media_spool_pending_deletions`) and counters by label:
`blitnoi_protocol_refusals_total{reason}`,
`blitnoi_protocol_dataframe_requests_total{outcome}`,
`blitnoi_protocol_checkpoints_total{outcome}`,
`blitnoi_protocol_restores_total{outcome}` and
`blitnoi_protocol_connections_total{event}`. Refusals at the accounted-memory
and content budgets are counted where the resolver and the socket report them;
an exhaustive count of every reservation site is not claimed.

[`docs/session-protocol.md`](../session-protocol.md) is the user guide:
enabling, what the protocol gives, cache policies, media, uploads and lazy
data lifetimes, every limit with its default and its outcome, the metrics,
deployment (one writer, clock margin, HTTP/2 at the proxy, caches, memory
sizing), rollout and rollback under R-4, and testing. It is linked from the
documentation index, the README, the extensions table, durable sessions and
observability.

Validation for the seventeenth increment: 289 Rust unit tests (limits
validation and the one-configuration rule included), 7 integration tests, 12
Python configuration tests (TOML, environment and flag precedence, whole
numbers, three server refusals at startup, the metrics families on a live
protocol server) and the protocol browser flows pass; Clippy and formatting
pass.

An eighteenth increment records the first measurements with every functional
increment in place. The payload comparison
adds pages whose table changes on every click (1 MB, 8.4 MB and 33.6 MB of
Arrow bytes) to the harness, and measures both transports on them and on the
button, text and slider pages: 480 paired interactions over two passes plus
the 33.6 MB case apart, all with identical observable state. With an 8 MB table
replaced on each click, the result reaches the DOM in 33 ms against 87–89 ms
(p99 39–42 ms against 113–114 ms); the 33.6 MB figure of 94.5 ms against 289
ms recorded here was invalid: the browser's 32 MiB single-payload cap refused
the table and the harness only checked the result text (corrected in the
twenty-second increment, which re-measures the case). The
button and sliders are within host variation; the 200 texts within 2 ms; the
1,000 texts remain 20–25% slower on the session frontend (90–93 ms against
73–75 ms), a browser-side cost reported, not accepted. The 33.6 MB case first
failed under the 32 MiB `stateBytes` default, which the seventeenth increment
raised to 256 MiB on the server. Tail figures come from 20 samples per run and
stay exploratory; throttled CPU, delayed and lossy networks, a loaded server
and the table's own completion time remain to be measured before R-9, R-10,
R-12, R-14 and R-15 can be resolved.

A nineteenth increment fixes the eight behavioral findings of
[the conformance audit](session_protocol_audit.md). A journaled effect whose
target is gone is cancelled by the browser instead of failing the transport,
so a reconnection no longer repeats it forever. A run whose output exceeds a
state budget is stopped at its next command, its finish ingested as an
interruption, and its command ends `cancelled` with `resource_exhausted`; the
session keeps serving. The page carries the served frontend build in a
`<meta name="blitnoi-session-build">`, the browser echoes it in `Hello`, and an
unsupported version or another build receives a typed, final `ProtocolError`
before the socket closes, on which the page reloads once (protocol patch
0010). Reducer mismatches request resynchronization on the same connection,
three times at most, before a protocol error; payload retries have jitter.
Commands the server accepted are not resent, commands unaccepted beyond the
outcome retention are dropped with an `expired` rejection, and a refused
command shows "Action not sent". A sequence gap is that command's rejection
with the expected sequence. Reruns owed to a session whose browser is away are
merged and delivered once when it is back.

Validation for the nineteenth increment: 290 Rust unit tests (the exhausted
run included) and 9 socket integration tests (typed refusals; a gap followed by
the expected command), 13 transport tests from the patched tree (build
identity, bounded resynchronization, resend and expiry, a refusal before
`Welcome`), and 50 Chromium flows (5 legacy skips) across the protocol,
differential, media, dataframe, limits and Pyodide suites, including a page
whose build identity the server does not serve being refused and reloading
once. The session frontend was rebuilt from a fresh pinned tree with the
ten-patch series. The owed-rerun delivery has no dedicated test; the app
package's type check reports only the pre-existing unbuilt
`@streamlit/component-v2-lib` import.

A twentieth increment gives payloads the field granularity of S-26 and the
Arrow recognition of S-8. An element's large Arrow buffers (`st.dataframe` and
`st.table` data, Vega-Lite data and named datasets) above `inlineBytes` leave
the element and become `PayloadReference`s with a field path of protobuf field
numbers from the `Element` root, a repeated field followed by its index
(`[41, 4, i, 2, 1]` for a dataset); the rest of the element travels inline, so
its metadata, configuration and lazy-source identity reach the browser at once.
If even that remainder exceeds `inlineBytes`, the element travels whole, as
before. The content store recognizes a buffer it already holds by a fast
fingerprint and an exact byte comparison, so a rerun that produces the same
rows in a new allocation keeps the node without encoding or hashing the buffer
again; a changed buffer costs one hash. Snapshots pin field blobs, checkpoints
carry them and restore serves them; exports stay inline. The browser decodes
the inline remainder at once, shows the previous element (or a skeleton)
until every field has arrived, then installs the buffers into the decoded
element (protocol patch 0011). The pre-existing static-connection test
expectation, broken since patch 0003 added a parameter, is corrected.

Validation for the twentieth increment: 2 new tree unit tests (field
references, equal buffers kept, changed buffers replaced, checkpoint round
trip, inline and whole fallbacks) with the 37 delta tests, 290 server unit
tests and 9 integration tests; 237 connection and 207 lib TypeScript tests
from the patched tree; a Chromium flow where a 30,000-row table travels by
content apart from a page of under 200 kB on the WebSocket, a rerun with equal
rows fetches nothing, and changed rows fetch one buffer; plus the protocol,
differential, media, dataframe and Pyodide suites with the rebuilt frontend.

A twenty-first increment closes three design gaps. Among queued lazy
dataframe selections, the one whose grid is in the viewport is taken first,
and visibility reaches the fetch and presentation queues (S-30). A payload
whose fetch failed is fetched again, without a reload, when its element comes
into view after a 30-second cooldown, within the content store's own cooldown
(S-29); the element says so. A resumption replays the log only when the
covering entries weigh less than the state itself, else it takes a snapshot
(S-22). The paired harness now records main-thread blocking: long tasks (over
50 ms) attributed to each interaction and to the page (protocol patch 0012).

Validation for the twenty-first increment: a tree unit test for the replay
cost, a TypeScript test ordering a visible dataframe's selection before
offscreen ones, the 26 protocol, differential, media and dataframe browser
tests with the rebuilt frontend, 290 server and 39 delta unit tests, and the
paired measurement in the field-payload report:
with field references, the 8.4 MB table changes in 30 ms at the median
against 96 ms under the legacy transport, the 1 MB table in 21 ms against 37
ms, and no interaction on either transport produced a long task up to 8.4
MB; the 33.6 MB table does, on both, and the report records the B-3
statement for `Quiver`. The twenty-second increment's measurement of the
33.6 MB table under the session protocol replaces this increment's, which
the client's single-payload cap had made invalid (see below).

A twenty-second increment delivers the negotiated widget patch of S-20 and
decides R-11. A browser offering the `widget_patch` capability sends a rerun's
widget values as `WidgetPatch{base, state, changes, removals}` against the
replicated widget state at its model's revision, when that is smaller than the
full state; the server reconstructs the complete input from its retained
state when its widgets are unchanged since `base`, and otherwise rejects with
`widget_base_stale`, on which the browser sends the full state under a new
sequence. Event values stay the rerun's own; a missing base (the first
interaction, before any widget state replicated) sends full state. Commands
are admitted at a bounded rate per connection (`commandRatePerSec`, 50 with a
burst of 100): beyond it the socket is read later, nothing is lost. The
browser's single-payload cap gave way to the concurrent budget (one payload
larger than it proceeds alone, up to 256 MiB), which made the 33.6 MB table
render for the first time under the protocol, and the replay log weighs the
payload bodies its entries pin, so a superseded large body is released at
once instead of living for the log's age. A sequence rejected as a gap and
later reached by the browser is admitted without leaking a record. The
harness records sent bytes, table completion, and fails on an unavailable
payload or a missing grid (protocol patch 0013).

Validation for the twenty-second increment: tree unit tests for patch
reconstruction and log retention, a server test for the rate bucket, a
deterministic state-machine test over command admission, execution, outcomes,
acknowledgement and expiry (bounded bytes, monotonic cursors, duplicates and
conflicts, 8 seeds × 400 steps), 3 TypeScript transport tests (patch
contents, full-state cases, stale-base resend), a Chromium flow where two
slider moves on a forty-slider page send a command under 400 bytes with the
script reading every value, 7 browser gate tests (two rapid clicks, a
submitted value unchanged by later typing, chat input, `st.rerun()` halfway,
an idle connection, a 100-click flood at 20 commands per second, rollback to
Streamlit's protocol), and the measurements in
the widget-patch report:
290 bytes sent per slider move against 2,473, equal latency; the 33.6 MB
table's result in 128 ms against 299 ms and the table complete in 1.3 s
against 5.2 s with no long task against 20 of 20; the 8.4 MB table's result
faster but its completion later (382 ms against 229 ms). R-11 is decided:
widget patches stay on, negotiated.

A twenty-third increment covers section 9 further. Browser gates:
a snapshot installed over a pending local edit keeps the edit (the test cuts
the WebSocket through a routed proxy with the replay log expiring at once, so
the reconnection takes a snapshot); a duplicated tab, storage included,
starts its own session and leaves the first tab's alone; after eviction and
restoration the first fragment run and a form's validation work; two signed-in
users in one browser keep their own sessions. The corpus comparison
(`tests/test_session_corpus_browser.py`) renders eight of Streamlit's
documentation examples with the legacy bundle and the session frontend and
compares the page by DOM (title, texts, labels, buttons, inputs, tabs, element
count) and by screenshot (under two percent of pixels differing), and an
export under either protocol setting renders the same (C-2, C-3, C-6).
`compat/run_components.py --session` runs the component apps with the
session frontend too (C-4). Tree unit tests cover an unchanged rerun sending
no `NewSession` metadata (S-11) and a dropped snapshot lease releasing its
pins (S-23). `tests/test_session_patch_series.py` enforces B-3 in the test
suite: no protocol patch names a file under the element or widget components.
The comparison found one divergence, fixed: the session bundle's page title
read "Streamlit" until the app set one; the build script now brands it as the
legacy bundle's is (P-4).

Validation for the twenty-third increment: 11 gate, 9 corpus and export, and
13 protocol browser tests pass with the rebuilt frontend; 43 delta unit tests;
`compat/run_components.py --session` gives the session frontend the same
result as the legacy one on every one of the 19 component apps (17 the same
as Streamlit in that run: `webrtc` is the known difference, and Streamlit's
own `tags` run did not finish in time, which a rerun of that app alone
resolved).

A twenty-fourth increment runs the remaining measurement campaigns and sets
the budgets.
The harness gained delayed-network emulation, extra server flags and cold and
warm load times. R-10: the batching delay swept over 2, 4 and 8 ms changes
nothing measurable at the 64-revision size (the twenty-sixth increment sets
the size and the delay). R-9: under a 4× throttled CPU and a 50 ms
network the light pages stay within host variation of the legacy transport,
the table pages' result arrives earlier (118 against 220 ms throttled, 62
against 834 ms delayed for 8 MB) and the table body completes later (by 86
and 270 ms), the cost of the separate fetch after the update; warm reloads
of table pages come from the HTTP cache. R-12 and R-13: a reconnection storm
of ten drops is welcomed each time, replaying the gap, and takes snapshots
when the log expires at once; the event flood gate covers the client side.
R-15: `bench/check_envelope.py` compares a run with the baseline within 15
percent plus 3 ms on p50 and p95 and the report records the per-page
budgets. Open: R-1's partly shared and personal data profiles and capacity
under concurrency, R-3's stable keys and move measurement, slow-browser
convergence and cross-session isolation (R-12), R-14 (no inline bootstrap,
so no reservation ticket), and the production validation window (R-4), which
cannot run locally.

A twenty-fifth increment closes S-8's remaining items by measurement and the
last two R-12 gates. `cargo bench -p blitnoi-delta --bench rerun_cost` puts an
unchanged rerun at about a microsecond per kept element on the server (1.0
ms for 1,000 texts, 12 ms for 10,000) and a compacting removal under a
millisecond more, so the node copies on `Keep` and the map rebuild on
compaction are left as they are; the 1,000-text page's extra time is in the
browser. Two gate tests: a browser throttled eightfold receiving sixty
successive 300-text runs converges on the last one with the server's accounted
memory under 32 MiB and no refusal; a 100-click flood from one session leaves
another session's click latency within three times its quiet value.

The subsequent server hot-path measurements
replace the retained Keep copies and unconditional map rebuilds described
above: 10,000 unchanged elements take 4.475 ms against 12.118 ms in paired
native runs. Direct journal indexing reduces a tail lookup/composition from
4.884 to 0.091 µs; 5,000 shared-content sessions with expired journals retain
74.16 MiB of RSS growth against 184.79 MiB. These are server microbenchmarks;
they do not establish a browser-latency or concurrent-capacity improvement.

Still open, and why: R-1's partly shared and personal data profiles and
capacity under concurrency (the 5,000-session prototype measures memory and
bytes only); R-3's stable keys and move measurement; HTTP/1.1 against
HTTP/2 (the server speaks HTTP/1.1, a deployment's proxy HTTP/2); the delayed-close
old-socket handoff and snapshot replacement or timeout on a live transfer
(no deterministic way to hold a closing socket from the test); recorded
`compat/` streams through `AppRoot` in the frontend's test suite (C-2); R-14,
not applicable without inline bootstrap; and the production validation window
of R-4, which cannot run locally.

*2026-10-06:* packet loss is measured, with `tc netem` on the client
(`bench/netem.sh`) against a deployed app (`bench/remote_latency.py`): up to
5% both ways, no interaction fails and the median does not move; the p95
grows by a retransmission timeout.

A twenty-sixth increment removes the one regression beyond the envelope and
measures capacity. A CPU profile of the 1,000-text page put the session
frontend's extra 14 ms in React reconciliation: 21 update frames per rerun,
each committed on arrival. The batching defaults become 4,096 revisions and
8 ms (`updateBatchSize`, `updateBatchDelayMs`): 8 frames, and the page at
73.6 ms against the legacy transport's 73.0; a re-baseline of both
transports on the seven pages passes `check_envelope.py` against the earlier
baseline and becomes the reference for the budgets (R-10, R-15).
`cargo bench -p blitnoi-server --bench session_capacity` drives 1 to 200
concurrent protocol sessions over loopback: 0.5 ms per interaction alone,
18,000 interactions per second at saturation, 0.3 ms of CPU per interaction
and about 1.1 MB of resident memory per active session on a 40-element page
(R-1, capacity and hosting cost; the browser's and Python's costs come on
top). Three server unit tests close the audit's remaining untested clauses: a
rerun naming a widget the restored page lacks is rejected with
`widget_target_removed` through the dispatcher; a snapshot transfer pins the
bodies it references past their replacement and releases them on
resynchronization and when the connection ends; a rebuild that ends without
readiness faults with `recovery_failed` and a successful one ends the
rebuild (S-23, S-25).

A twenty-seventh increment follows the first full run of the benchmark
suite with the protocol as a third framework (`bench/run_all.py --session`;
`bench/README.md`, "The suite also runs Blitnoï with its session protocol
on"). Three costs of the server under load are fixed and measured in the
measurements report,
"Under the benchmark suite's load": the socket task composed and encoded
the pending batch on every element before holding it, which a run of two
hundred elements paid twenty thousand times (it now holds a batch that is
not due without composing it; size, frame bytes, effect barriers and run
boundaries still flush at once); a session's accounted memory counted its
referenced bodies fourfold and reserved sixteen times a message's size,
which refused the fifteenth session of a 17 MB table while the content
store held it once (bodies count once, the margin applies to a message's
first megabytes); and the per-connection housekeeping tick ran every second
(every five seconds now). The capacity bench staggers its connections and
measures throughput over the interactions alone. The `report` app's
interaction cost under the protocol goes from 2.8 to 1.6 ms with one user
and from 85 to 54 ms with fifty (the legacy transport: 2.5 and 39); the
`bigdata` app serves 50 of 50 sessions without a refusal; idle CPU with
1,000 sessions is 0.4 percent.

A twenty-eighth increment makes the protocol's fast path fast end to end,
measured in the fast-path report.
On the server, the script's output no longer wakes the connection per
element: a wake cost three replica locks, contended with the script thread
holding the interpreter, and a page of a thousand texts spent half its run
waiting for the lock. The connection holds a batch for the configured delay
from its first change, the run's start included, and flushes it at once at
the run's end (the idle status that follows its finish, which now travels
with the finish), at an effect, at the size or at a frame's worth of bytes
(S-12, revised): a run that ends within the delay is one update from its
start to its idle status, where it was two to five frames. The journal
holds one entry per batch rather than one per element, with the kept
elements as one `Keep` packed into ranges when it is sealed; a thousand
kept texts journal about three kilobytes where they journaled a
thousand entries of two hundred bytes each, and the log of a page of ten
thousand elements no longer evicts itself every run. A position's content
is stored compactly (shared run identities, the blob's hash and bytes,
derived payload references, the path as the map's key; the wire node is
built when sent), a third of its former size: 5,000 sessions of twenty
shared elements retain 38 MiB instead of 74. In the browser, a
batch is one React commit (the run's start, its metadata, the page and its
finish in one synchronous flush), a `Keep` renews a node in place without
rebuilding its projection or running its renderer, and the element and
block renderers read a narrow run context that shows a run in progress only
once it has settled, 300 ms in, before the stale fade could show: a shorter
run re-renders no element at all, and at 300 ms the nodes a long run kept
take its identity in the commit that lets the renderers see it. The layout
observer that prioritizes payloads is created when a page first has some.

A twenty-ninth increment takes the interaction's remaining browser work off
its path, measured in the slots report.
A trigger's rerun was posted as a task (a message port), which Chromium
defers, with every other task queued after a discrete input, until the frame
that follows the input has rendered: the command left the browser 12 ms
after the click. It is flushed in a microtask at the end of the click's
dispatch, and leaves within a millisecond (work posted during a press
settles at the click that ends it, so that a blur and a trigger stay one
rerun); the server's reply is deferred to the same frame regardless, which
is the floor Chromium leaves a click. The journal's open entry now counts
the update's envelope, which its sealed entry carries: the server's
integration tests, which assert that a session never retains more than its
lease, passed again under debug assertions. The
projection no longer rebuilds a changed node's ancestors: each position of a
session block has a slot, the node is replaced in the block's children in
place and the position's renderer alone re-renders (`SessionBlockNode`,
`SlotRenderer`); the app does not set its element tree again, so a result
on a page of ten thousand texts is one renderer's work rather than ten
thousand memo comparisons under a rebuilt root. A block of more than 64
children renders its positions in groups anchored to node keys, so that
React clones the fibers of one group, not of every sibling, on an update.
On the server, a batch of kept elements alone waits `updateKeepDelayMs`
(100 ms) rather than the batch delay (S-12, revised again): a run of ten
thousand kept texts reaches the browser as its start and its result, five
frames in all, where it was a frame every 8 ms, each a commit.

A thirtieth increment paints the reply in the frame after the click and
halves what a session retains, measured in the frame-early
report. Chromium holds back every
task of the page's thread, the WebSocket's own messages included, until the
frame that follows a click has rendered, so the reply was painted a frame
later than it arrived; a worker's thread is not held back. With
`blitnoi.protocol.crossOriginIsolation` (opt-in: the embedder policy keeps
cross-origin iframes without one from loading), every response carries
`Cross-Origin-Opener-Policy: same-origin` and
`Cross-Origin-Embedder-Policy: credentialless`, and the session frontend
holds its socket in a worker that writes each frame into a shared ring as
well as posting it; the page reads the ring in `requestAnimationFrame`,
before the frame is rendered, for two seconds after it last sent or
received anything, and applies each frame once, in order, from whichever
path brings it first (patch 0018, S-35 revised). The benchmark probe gains
a `paint` column (Element Timing on a marker painted with the result), the
only metric that shows the gain: the button, 200-text and 40-slider pages paint their result 17 ms after the click at the median instead of 33, the pages of a thousand texts 16 ms at the minimum instead of 28 (their median stays near 30: their commit and layout overrun the frame's budget half the time), and the page of ten thousand texts is bound by its 24 ms run. Without isolation the page's
own socket is used, as before. On the server, the journal holds a copy of
the stored node instead of a wire node per inserted or replaced position,
the stored node shares one allocation for its run identities and holds
its path inline in the map's key, and a node is measured arithmetically
rather than by building and encoding its wire form: a node of a text page retains about 190 bytes instead of 271 and its journal copy 165 instead of 610, 5,000 sessions of twenty elements with a live journal take 64 MiB instead of 120, and a server holding 300 sessions of a 200-text page measures 155 KiB per session instead of 231. Server
time per rerun is unchanged end to end, the Python side being its bulk;
the tree alone publishes a 10,000-node page in 7.9 ms instead of 11.1 and
reruns it in 3.3 instead of 3.7. Two findings are recorded for later: on
a 10,000-text page, two `ScriptRunContext` provider changes per click (the
run's start and end) make React walk all 220,000 fibers of the page to
find consumers, 12 ms of the click's 45; and Chromium's layout and
pre-paint of the page's column after a one-line change are a further
20 ms. Neither is reached by the protocol's own code paths. Deployed on
a production app (Scalingo, 17 ms of round trip) the same day with the option
on: the page is isolated and the worker socket carries the session, and
the click-to-paint median does not move (70 ms), as the reply arrives
after the frame the deferral waits for; the gain belongs to servers
within a few milliseconds of the browser.

A thirty-first increment keeps idle pages connected and their content
shown, after a production app's sidebar logo stayed "Content unavailable" until a
reload. The session socket sent no ping, unlike the Streamlit path: the
Scalingo router closes a connection silent for 60 seconds, so an idle page
reconnected every minute (the router's log shows sessions of 60.0 s). The
server now pings every `websocket_ping_interval_secs` (30 s) and lets go a
connection whose ping went unanswered by the next one, counted as
`ping_timeout`. In the browser, a payload that failed was tried again only
from the pump, which runs on a layout change or a message, so never on an
idle page; a timer now wakes it when the earliest cooldown ends, a failure
before any request (the content store's own cooldown) is retried the same
way, a hash worker that failed once is replaced instead of failing every
later payload, and the failure's reason goes to the console (patch 0019,
S-29).

The same day, a page open across a restart of the server never came back:
its stored session was gone (no checkpoint), the server refused the
upgrade with 401, and the frontend retried the same identity forever, the
console full of "WebSocket onerror". Two refusals in a row, with the
server answering its health check in between, now make the page give up
the identity and start a new session, as a browser that cannot be resumed
does; commands in flight are reported lost (patch 0020). The new session
sends its page as updates, not a snapshot, so the view is handed an empty
snapshot first: otherwise it placed the new nodes among the old session's
positions ("missing_node" on a production app).

Still on that production app, a first visit lost elements to the Scalingo router,
which refuses part of a burst of requests, with 503 or no answer at all:
the request never reaches the app. The browser keeps the failure of a
module and of its imports (measured: a second `import()`, even under
another URL, fails without a request), so only a reload brings the
element back. Under the session protocol the page now reloads on such a
failure after a click too, since a reload resumes the session
(`RELOAD_ON_CHUNK_ERROR_RESUMABLE`; *2026-11-24:* renamed
`RELOAD_ON_CHUNK_ERROR`, the only such script once the legacy bundle and
its start-only script were removed), and a page loads fewer chunks at
once (patch 0021). The first version of the patch grouped modules by the
entries that load them and merged groups under 60 kB into a neighbor:
89 chunks instead of 305, and the production app's first page loaded 62 files
instead of 143. The merge put chunks in static import cycles, the entry
among them; a chunk of a cycle that runs first reads `undefined` for what
it imports from the others, and the selectbox and multiselect popovers
kept an `undefined` react-aria ButtonContext and failed to open (reported
on 0.18.7). The patch now keeps what the entry imports statically, directly
or not, in the entry chunk, and merges no group: a page starts from two
files, and loads 5 JavaScript files for a selectbox and a multiselect (79
without the patch) or 49 for twenty kinds of elements (142), in fewer bytes
than with the merge. `scripts/build-session-frontend.py` refuses a bundle
whose chunks import each other in a cycle (`chunk_cycles`). The snapshot
exporter finds Vite's preload helper by pattern, as it can move into a
shared chunk under another name.

Implemented and covered by targeted tests:

- Independent protobuf state revisions, command identities, outcome delivery
  cursors, effect receipts and socket generations; bounded byte credit and staged
  snapshots larger than the credit window.
- Authoritative Rust tree, content keeps and physical sharing, bounded history,
  full/fragment cleanup, transient anchors, dense paths, navigation and logo
  cleanup. Replicated script output bypasses legacy encode/decode and queues.
- Global content and protocol memory admission, retained snapshot/body leases,
  bounded command/effect journals, immutable command retries and explicit unknown
  outcomes after runtime loss. Accepted commands are not replayed after recovery.
- TypeScript transactional reducer, worker hashing, scoped payload validation,
  bounded HTTP retries, viewport prioritization and a separate bounded queue for
  decoding/presentation. Obsolete payload work is discarded; replacement content
  retains the prior display while loading, and failures remain local.
- Private, sensitive, explicitly public and private-fresh HTTP cache policies;
  scoped URLs, authorization before conditional responses, HEAD and single-range
  requests. HTTP bodies retain their content-store charge until released.
- Reload-stable possession proof and tab identity with exclusive Web Locks;
  conflicting duplicated tabs create separate sessions. Retained reconnects do
  not rerun the application. Shell-first bootstrap uses authenticated Hello.
- Signed immutable checkpoints containing Python values, page state, journals
  and referenced protocol blobs, published through a conditional mutable head.
  Memory/file stores have competing-owner tests; Redis uses atomic Lua and remote
  object stores require conditional-write capability. Expiry collection uses
  conditional deletion for mutable heads.
- Lease renewal and ownership fencing at dispatch, scheduler exit, publishing
  and HTTP access; idle checkpoint barriers, bounded parallel shutdown writes,
  explicit eviction, runtime reconstruction before callback dispatch, and rejection
  of interactions whose widgets disappeared. Build compatibility uses source
  content identity, rather than only the package version.
- Widget snapshot values, including explicit null assignments and defaults;
  ordered one-shot assignment, focus and form effects. Snapshots omit those
  effects; successful form clearing also updates retained values. Effect receipts
  survive durable recovery without repeating an already handled effect.
- Three Chromium flows pass: form/reconnect/reload/duplicated tab, durable
  eviction and graceful restart followed by the first callback, and form
  validation/focus/clear followed by reload. Fault tests cover ambiguous writes,
  missing/corrupt blobs, competing claimants and expired owners.
- Pinned archive/Node/Yarn and nine recorded source patches, B-3 path validation,
  immutable dependency installation and reproducible source builds. Extension
  source ports include browser storage, translations, form rules, focus,
  dataframe behavior and interaction scheduling. Wheel bundling has been wired.
- Snapshot-based site, ZIP and standalone HTML exports install through the live
  state reducer. Media and large element bodies are packaged for offline use;
  exports contain no live payload references, outcomes or effect queues.
  Browser coverage includes frozen widget values, tabs, interactive charts and
  dataframes, PDF/PNG rendering, and an in-app ZIP opened after its server stops.
  In-app widget values are captured atomically with the last complete run;
  values of omitted widgets are removed from the export projection.
  Legacy-only bundles retain separate export regression coverage.
- A typed transport factory retains the existing reconnect state machine and
  selects either the server WebSocket or the Pyodide worker. Local startup waits
  for the runtime and propagates failures; it does not replace `window.WebSocket`.
  Connection identities prevent delivery to a replaced local connection.
- The worker uses the same Rust reducer, command journal, receipts and staged
  snapshot machinery as the server. Native deltas enter the reducer directly.
  Local content stays inline, bounded by the state/snapshot limits; large pages
  cross multiple credited windows without live HTTP blob references. Command
  retries do not reexecute callbacks, stale generations are rejected, and a new
  worker explicitly reports the loss of its previous runtime. Unsupported local
  commands receive a rejection. Filesystem synchronization is coalesced and
  protocol receipts do not trigger filesystem saves.
- Chromium coverage exercises both packed transports: inputs, callbacks,
  retained reconnect without rerun, a 600 KB page, images, immediate/deferred
  downloads, uploads, multipage navigation, cooperative background work, and
  IndexedDB persistence/reset. A reload creates a new Python runtime; only
  configured persisted files survive. Synchronous Python still runs on one
  worker thread, so stop cannot interrupt an already running synchronous script.
- Lazy dataframe row ranges and single-column sorts resolve through
  `POST /_blitnoi/blob/<scope>/dataframe`. The resolver requires session/viewer,
  ticket, tab, epoch and a current node generation/source binding, even with
  explicitly public blob caching. Authorization and binding are checked again
  after materialization; replaced-source results are discarded. Immutable chunk
  GET/HEAD/range/conditional requests use the existing scoped authorization and
  cache policy, including authorization before a private `304`.
- Selection work is limited to two jobs per session and sixteen per process;
  overload is rejected without an unbounded worker queue. Arrow chunks are
  capped at 8 MiB; a session retains at most 128 references within a 16 MiB
  budget, with a two-minute validity period renewed on resolution. In-flight
  body leases retain their physical content charge. The client deduplicates
  selections, admits at most sixteen jobs/two active resolvers, and cancels
  obsolete bindings/sorts/connections. It shares payload hashing/download and
  presentation budgets with the rest of the page.
- In-memory chunks validate the registered content fingerprint before and after
  reading, including borrowed NumPy buffers. Arrow slices are compacted before
  serialization. Chromium coverage verifies actual HTTP Arrow rows, sorting
  without a rerun and rejection of a replaced revision; Rust tests cover stale
  in-flight work, admission limits and private conditional-response authorization.
  The browser flow also covers list and struct columns. Python regression tests
  cover nested dictionary buffers, parent offsets/validity, mutation during
  initial capture and sorting, and reuse of the same mutable source across runs.

Work in progress or still required:

- S-30 remains open on three points: recovery of unversioned sources, whose
  rows nothing promises, so the rebuilt runtime registers them under new ids
  and the browser reloads them; Polars LazyFrames without an explicit
  revision, which report `dataframe_revision_unavailable` over HTTP; and the
  isolation of borrowed buffers from concurrent writes, which the before/after
  scan detects but cannot prevent. Opaque Python work still cannot be
  interrupted by an HTTP cancellation, so its concurrency/memory reservation
  remains held until it finishes. Sorted copies are source-side memory outside
  the accounted budgets (see the revision scan measurement).
- S-31/S-27 remain open on local HTTP freshness/performance validation
  across browsers, transfer-memory accounting (bodies in flight are charged
  through content/spool leases, allocator overhead and format conversions
  are not), and the frontend invalidation audit on identity change. Server
  and local media identity, scoped authorization, cache policies, spool
  lifetimes, viewer-bound grants, presign policy, durable media bodies and
  local reclamation are implemented.
- Extend the differential corpus to `compat/` and screenshots (C-3), and to
  data editor, charts and custom components, beyond the input widgets,
  metadata, assignment, fragment and effect cases covered.
- Recovery remains measured only for the scenarios above: GCS and Azure
  stores are not supported by the session store, and replica wall clocks must
  stay within the documented 20-second lease margin, which no test enforces.
- Memory accounting audits remain partial: auxiliary indexes, backend
  operations and storage sweeps are outside the accounted budgets, and
  refusals are counted at the resolver and socket sites only.
- Measure decode/React main-thread blocking, the table's own completion
  time, cold/warm and HTTP/1.1/HTTP/2 payloads, throttled CPU, delayed and
  lossy networks and a loaded server; set the p95/p99 budgets and the
  regression envelope from more samples than the 20 per run recorded so far,
  then resolve R-9 through R-15. The 1,000-text regression of the earlier
  increments is removed by the twenty-eighth; the budgets of R-15 are still
  those of the batched baseline and want a re-baseline.
- Complete wheel/release validation, migration/rollout guidance, all project
  checks and performance gates. The 5,000-session prototype
  measures Rust memory and bytes only; it is not end-to-end acceptance evidence.
