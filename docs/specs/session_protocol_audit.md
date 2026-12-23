# Session protocol: conformance audit of 2026-10-05

Read-only audit of the implementation (commit `0d11e44` of the
pre-publication history) against [the specification](session_protocol.md), rule by rule,
after the eighteen increments of [the checklist](session_protocol_implementation.md).
Five readers covered sections 5 to 6.8 and section 9; the severe findings were
confirmed by a second reading. Nothing was run. Verdicts: conformant,
implemented but untested, partial (the missing clause is named), missing.
Paths are repository-relative; `0003:N` is line N of
`frontend/patches/0003-protocol-session-state.patch`.

## Findings that change behavior (fix before rollout)

The nineteenth increment of [the checklist](session_protocol_implementation.md)
addressed findings 1 to 8 below; each entry keeps the evidence of the state
audited and says what changed.

1. **A stale essential effect makes a session unrecoverable** (S-15, S-25).
   When a journaled effect reaches a browser whose target node is gone or has
   another generation, `SessionView.effect` throws `effect_target_removed`
   (0003:1963, 1982); the frame handler propagates the rejection to
   `callbacks.failed` (0003:1052), a fatal transport error. The effect is never
   acknowledged, so the server resends it at every reconnection. The spec asks
   for an explicit cancellation that advances the handled cursor.
2. **Budget exhaustion faults the replica forever and tells the browser to
   retry** (S-14). `publish_message` stores the error in `state.fault`
   (`crates/blitnoi-server/src/session_replica.rs:369`), nothing clears it, and
   the terminal frame is `retryable: true` for `ResourceExhausted`
   (`session_ws.rs:778`): a reconnect loop against a faulted session. The spec
   asks for a `resource_exhausted` command outcome and a run ended at a
   cooperative cancellation point.
3. **No build identity in `Hello`, no typed rejection** (S-21, R-4). The client
   never sends `appBuild` (no occurrence in patch 0003) and the server only
   checks it when present (`session_ws.rs:111`); a rejected `Hello` parks the
   session and closes the socket with no frame (`session_ws.rs:669-675`), so
   the stock reconnect loop retries six times and shows a generic error. The
   spec requires a typed incompatibility/reload response.
4. **No resynchronization, no bounded retry** (S-3, S-22). On `wrong_base`,
   `wrong_epoch` or a corrupt snapshot the client sets `needsSnapshot` and
   fails fatally (0003:1049-1061, 1691); `Resynchronize` is handled by the
   server but never sent. Payload retries have backoff without jitter.
5. **Accepted commands are resubmitted** (S-24). Every retained command is
   resent on `Welcome` (0003:1215) without pruning `seq <= acceptedSeq`; the
   server deduplicates by sequence and fingerprint, so nothing executes twice,
   but the spec says accepted pending commands are not submitted again.
6. **A full browser queue has no visible feedback** (S-18). `send()` throws
   `resource_exhausted` (0003:1094) and no caller catches it; the queue has no
   age limit; there is no tab-local journal (permitted) and no policy stating
   so.
7. **Sequence errors are connection-fatal** (S-17). `SequenceGap`,
   `ConflictingCommand` and `UnknownClient` end the connection
   (`session_ws.rs:740-742`) instead of yielding per-command outcomes; an
   expired-then-retried sequence is `UnknownClient`, not `outcome_unknown`.
8. **Owed background reruns are dropped while disconnected** (S-16), not
   coalesced until resume (`session.rs:3033-3036`); untested in replica mode.
   *Fixed:* the view cancels an effect whose target is gone or replaced, with a console warning, and the cursor advances; `unsupported_effect` and `invalid_form_effect` stay fatal, as the spec requires for unsupported required operations.
   *Fixed:* a state budget exceeded by a run's output refuses the rest of that run, which stops the script at its next command; its finish is ingested as an interruption, the command ends `cancelled`/`resource_exhausted`, the session is not faulted (`blitnoi_protocol_refusals_total{reason="state"}`).
   *Fixed:* the server writes the served build's identity into the page, the browser echoes it in `Hello`, a mismatch or an unsupported version receives a typed non-retryable `ProtocolError` before the socket closes, and the page reloads once.
   *Fixed:* reducer mismatches send `Resynchronize` on the same connection up to three times, updates composed before the request are ignored until the snapshot, and payload backoff has jitter.
   *Fixed:* commands with `seq <= acceptedSeq` are not resent; their outcomes come on the outcome lane.
   *Fixed:* "Action not sent" is shown; a command unaccepted for longer than the outcome retention is dropped with an `expired` rejection at reconnection. There is still no tab-local journal, by policy.
   *Fixed for gaps:* a sequence gap is a `sequence_gap` rejection of that command, carrying the expected sequence; a reused identity with different content stays a protocol error, as the spec says.
   *Fixed:* reruns owed to a session whose browser is away are merged and delivered once when it is back; implemented without a dedicated test.

## Findings that cost performance or depart from the design

9. **Every element is re-encoded and re-hashed on every run** (S-8). The
   replicated path interns `encode_to_vec()` of each element
   (`crates/blitnoi-delta/src/tree.rs:1053`) and bypasses the Arrow identity
   cache (`script.rs:901-912`, `ARROW_HASHES` unused); an unchanged 30 MB table
   costs its encoding and a BLAKE3 pass per rerun. Kept nodes are still cloned
   (`tree.rs:950`, `:1252`), the node map rebuilt on compaction
   (`tree.rs:1183-1207`), and the browser creates a node per kept key per run
   (0008:29-55) with one `flushSync` per update (0003:2174). The prototype
   measured RSS and bytes, not hashing, encoding, allocations or tree visits.
10. **References are whole elements** (S-26). `PayloadReference.field_path`
    is always empty (`tree.rs:1087`): the unit is the encoded Element, not the
    Arrow bytes, dataset or spec the spec names; a metadata change re-sends
    the body as a new blob. The `inlineBytes` threshold is not benchmarked.
11. **Decode is on the main thread and unmeasured** (S-29). Protobuf decode
    runs inside the presentation task (`SessionRenderTree.ts` via
    `SessionView.ts:247`), Quiver parses in React render; only hashing is in a
    worker. No measurement of main-thread blocking or table completion, and
    no B-3 blocker statement about `Quiver`. The spec makes that statement a
    delivery requirement.
    *Partly fixed (twenty-first increment):* main-thread blocking is now
    measured (long tasks over 50 ms during a table change) and the B-3
    statement is recorded with the measurement; decode stays on the main
    thread, one element per presentation task.
12. **No visible-first priority among lazy selections** (S-30): FIFO queue,
    `visible` hard-coded (`SessionDataframes.ts:154, 199-218`).
    *Fixed (twenty-first increment):* the queue takes the selection of a
    visible dataframe first; visibility reaches the fetch and presentation
    queues. A failed payload is fetched again when its element comes into
    view after a cooldown, without a reload.
13. **Replay is never compared with a snapshot's cost** (S-22):
    `session_ws.rs:356-379` replays whenever the log covers the gap.
    *Fixed (twenty-first increment):* `Hello` compares the covering log
    entries' bytes with the state's logical bytes and sends a snapshot when
    the replay would be larger.
14. **`WidgetPatch` not prototyped** (R-11, S-20); no rate limit on commands;
    widget-count and nesting bounds only through bytes.
    *Fixed (twenty-second increment):* negotiated widget patches with
    server-side reconstruction and a stale-base fallback to full state; a
    per-connection command rate (`commandRatePerSec`); the R-11 decision is
    recorded in the checklist with the measurement.
15. **An operation the spec does not list**: `Relocate{key, path}`
    (`Session.proto:156`, `tree.rs:1183-1207`) moves keys on path compaction;
    S-8's list has no move and R-3 defers moves to measurement. Keys are in
    insertion order, not strictly document order after later insertions above.
16. **Scope is the session epoch**, not an application/tenant plus
    authorization-context scope (S-27, `session_payload.rs:191`): secure, but
    no cross-session reuse within a private scope is possible; undocumented.
17. **Export is one replay path, not one format** (S-33): the recorded page
    is still a `ForwardMsgList` converted at export time, carried by
    Streamlit's static mode.
   *Partly fixed (twentieth increment):* large Arrow buffers leave the element, and a buffer the store already holds is recognized by fingerprint and byte comparison, so an unchanged table costs neither its encoding nor a hash. Node copies on Keep and the whole-map rebuild on compaction remain.
   *Measured (twenty-fifth increment):* an unchanged rerun costs the server about a microsecond per kept element (1.0 ms for 1,000 texts, 12 ms for 10,000) and a compacting removal under a millisecond more (`cargo bench -p blitnoi-delta --bench rerun_cost`); the copies and the rebuild stay, the 1,000-text regression being browser-side.
   *Fixed (twenty-seventh increment):* the cost the tree bench could not see was the socket task's, composing the pending batch on every element before holding it; held without composing now. The benchmark suite's load test found it (`report` app, 2.8 ms against 0.9 per run), and the session's memory accounting counting referenced bodies fourfold, fixed with it.
   *Fixed (twentieth increment):* Arrow buffers of dataframes, tables and Vega-Lite charts are field references; other large fields (chart specifications, component arguments) still travel inside their element or as a whole-element reference.

## Conformant, with the untested clause named

- S-1, S-2, S-4, S-6 (RAM only; spill is a "may"), S-7, S-9 (broader: toasts,
  balloons, snow and focus are effects too), S-10, S-13, S-28, S-31, B-1 to
  B-3 (the B-3 guard runs in the build script, not in the test suite).
- S-11: `new_session` deduplication implemented, no test asserts its absence
  from an unchanged rerun. *Fixed (twenty-third increment):* tree unit test.
- S-12: implemented with the 4 ms / 64 provisional values; no 2–8 ms sweep.
  *Fixed (twenty-fourth and twenty-sixth increments):* swept and set to
  4,096 revisions and 8 ms by measurement.
- S-23: pin release at the ack deadline and snapshot-over-pending-edit order
  untested. *Partly fixed (twenty-third increment):* lease drop releases pins
  (unit test); snapshot over a pending edit (browser test). *Twenty-sixth
  increment:* the transfer's pins are released on resynchronization and when
  the connection ends (unit test through `Connection`).
- S-25: `widget_target_removed` dispatch and `recovery_failed` untested.
  *Fixed (twenty-sixth increment):* server unit tests for both.
- S-32: shell-first variant (no inline bootstrap, so the reservation ticket
  and R-14 limits do not apply); the delayed-close old-socket handoff exists
  (5 s takeover) but has no test.
- S-35: interface and both transports; HTTP/1.1 vs HTTP/2 and compressed vs
  uncompressed never compared.

## Test coverage missing against section 9

- C-2: no recorded `compat/` streams fed to `AppRoot` and the new tree; no
  corpus of `st.rerun()` interruptions, compile errors, fragments, spinners,
  double assignments. C-3: DOM state of one page, no screenshots, not across
  `compat/`. C-4: `compat/run_components.py` has no session-frontend mode.
  C-6: no before/after render comparison of exports.
  *Partly fixed (twenty-third increment):* eight documentation examples of
  the corpus render the same on both frontends by DOM and screenshot; the
  components runner has a `--session` mode; exports render the same under
  either protocol setting. Still open: recorded streams through `AppRoot`
  and the tree in the frontend's test suite, and the interruption corpus
  beyond the `st.rerun()` gate test.
- Gates without a test: `st.rerun()` halfway leaving the rest;
  ACK/heartbeat feedback loops; delayed-close socket handoff; late bootstrap
  race (not applicable without inline bootstrap); snapshot install over a
  pending local edit; version/build negotiation outcome and the `rejected`
  counter; rollback (`enabled=false` restart) and mixed browser/server
  versions; freshness-window revocation delay; snapshot replacement, timeout
  and cancellation releasing pins; two rapid clicks, chat input, blur then
  submit in a browser; slow-browser convergence, event flood from a client,
  cross-session latency isolation; first fragment run and form validation
  after readiness; different signed-in users in one browser on the protocol
  path.
  *Partly fixed (nineteenth and twenty-second increments):*
  `tests/test_session_gates_browser.py` covers `st.rerun()` halfway, the idle
  connection (no ACK/heartbeat loop), two rapid clicks, chat input, the
  submitted value unchanged by later typing, the event flood against the
  rate bound, and rollback to Streamlit's protocol; the build negotiation
  outcome and `rejected` counter are covered in the protocol suite.
  *Twenty-third increment:* snapshot over a pending edit, a duplicated tab
  (the live-tab part of the handoff), fragment and form after readiness and
  two users are covered in the gates file; a dropped snapshot lease
  releasing pins and `NewSession` deduplication in tree unit tests; the B-3
  guard runs in `tests/test_session_patch_series.py`. Still without a test:
  the delayed-close old-socket handoff, snapshot replacement and timeout on a
  live transfer, slow-browser convergence and cross-session isolation.
- No property-based or state-machine test in Rust, Python or TypeScript;
  fault injection is hand-written scenarios only.
  *Partly fixed (twenty-second increment):* a deterministic state-machine
  test drives the command log (admission, execution, terminal outcomes,
  acknowledgement, expiry) under random interleavings and asserts bounded
  bytes, monotonic cursors and retry semantics; it found and fixed a record
  leak when a browser reached a sequence rejected as a gap. The tree,
  snapshot publication and ownership transfer have no such test yet.

## Resolutions

R-2, R-6, R-7 met. R-5 met for pinning. R-4 and R-8 partial (one-page DOM
comparison; no rollback or mixed-version test). R-1 partial (no partly shared
profile, widget values, logs, queues, churn, capacity). R-3 open (no stable
keys or move measurement). R-9, R-10, R-12, R-13, R-14, R-15 partial or open,
as the checklist records: one delay value, no CPU throttling, network delay or
loss, HTTP/1.1 vs 2, load, declared p95/p99 budgets or regression envelope.
*Updated (twenty-second to twenty-fourth increments):* R-4 gains the rollback
and build-negotiation gates; R-8 the corpus and screenshot comparison; R-10
is measured (2–8 ms sweep, 4 ms kept); R-9 has throttled CPU, a delayed
network, cold and warm loads and main-thread blocking; R-11 is decided
(patches adopted); R-12 and R-13 have the flood, the storm and the log-bound
tests; R-15 has per-page budgets and an envelope checker. *Twenty-fifth and
twenty-sixth increments:* slow-browser convergence and cross-session
isolation have gate tests; the 1,000-text regression is within the envelope
after the batching defaults were set by profile and measurement; R-1 has
loopback capacity and hosting cost for 1 to 200 sessions. Still open: R-1's
partly shared and personal data profiles and parked-session cost, R-3,
HTTP/1.1 against HTTP/2, R-14 (not applicable without inline bootstrap) and
the production window of R-4. *2026-10-06:* packet loss is measured on a
deployed app, up to 5% both ways.

## Documentation corrections made with this audit

`docs/session-protocol.md` stated that the server rejects a `Hello` from
another build and the browser reloads, and that a full command queue stops
admission with visible feedback. Neither is true today (findings 3 and 6);
the guide now states the actual behavior.
