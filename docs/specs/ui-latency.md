# Interaction latency

Implementation of the twelve findings of the interaction latency review.
Optimizations preserve widget values, callback ordering, form submission,
fragment boundaries, one-shot effects and stale-node cleanup. A timing change
must be checked in a browser, not only through `script_finished`.

Frontend patches apply to the pinned Streamlit bundle through the usual
checked patch and digest mechanism. Their private negative debounce delays
mean interaction completion (-1) and a coalesced task (-2); application-facing
debounce durations keep their existing meaning. Pointer gestures retain local
feedback and send their final selection on release. Keyboard actions and
committed edits are sent in the next task, with synchronous updates coalesced.
Unmounting a widget cancels pending work. Forms still hold their values until
submission.

Lazy requests prioritize visible chunks, retain a bounded number of in-flight
requests and drain pending work when a slot becomes available. Content revisions
are scoped to the session and include metadata and every supported Arrow
buffer; mutable buffers are inspected on every run. Unknown source types and
unsupported nested representations conservatively receive a fresh revision.

Benchmarks report input, WebSocket, result DOM and a presentation-frame proxy
separately. The frame proxy is not an exact physical display timestamp.

The session transport coalesces contiguous updates before rendering. Pages with
at least 256 nodes may wait up to 16 ms at the live edge; smaller pages and
backlogged updates drain immediately. A run finish, a control/effect frame or
half of the receive credit releases the wait. Each commit covers at most 64
frames, never crosses a run finish, a second run start, an epoch/generation
change or a revision gap, and is acknowledged only after the render commits.
Slow scripts still display partial results at the bounded deadline.

A batch is one React commit: the run's start, its metadata, the page and its
finish are state changes of the same synchronous flush, so a quick run (one
server update, from its start to its idle status) is one render. A `Keep`
renews a node's run identity in place, as a renewal rather than a change: the
rendered projection of a kept node is reused as it is, and its renderer does
not run. The element and block renderers read a narrow run context (the run
state, the current run ID while the script runs, the fragments) that shows a
run in progress, or a requested rerun, only once the run has settled: 300 ms
after its start under the session protocol, under the 0.5 s the stale fade
waits. A shorter run, which is most of them, re-renders none of the page's
elements, neither at the click nor at the run's start or end. At 300 ms the
projections of the nodes the run kept so far take its identity in the same
commit that lets the renderers see the run, so no kept node shows as stale,
and the keeps that follow are applied as they come; a keep that moves a node
to another fragment or script is a change. The layout observer that
prioritizes payloads is created when a page first has payloads to fetch.

Static text, Markdown, headings, code, JSON, metrics and alerts reuse their
rendered payload when only the immutable node's run ID changes. The outer
renderer still computes fragment staleness and visibility from the current
node; all other props, payload, metadata and context changes propagate. Widgets
and one-shot animations keep the full node identity. Element-container styles
share a cache of at most 256 serialized variants per theme, held by a WeakMap.

A widget's commit (a trigger, a debounced edit, a released gesture) is
flushed in a microtask, at the end of the event that asked for it, not in a
task of its own: Chromium defers the tasks queued after a discrete input
(timers, message ports, and the WebSocket's own messages) until the frame
that follows the input has rendered, so a rerun posted as a task left the
browser a frame late. The reply still waits for that frame; what the
browser does with it no longer does. Work posted while a pointer is down
waits for the gesture and settles at the end of the click that ends it (or
in a task of its own when no click follows): a field's blur on the press and
the button's trigger on the click stay one flush and one rerun, as the task
boundary used to keep them. The legacy transport's delta batching keeps its
task boundary (`postDeferredTask`).

Under the session protocol, a block's children are positions with a slot
each: the projection replaces a changed node in its parent's children array
in place and notifies that position's renderer, which re-renders alone; the
block, its other positions and the page's root are not rebuilt, and the app
does not set its element tree again. A block is rebuilt when its own content
or its set of children changes, when a child's shape changes (a block's
type, a chat input's or a heading's presence: what stock code reads off a
block's children without rendering them) or when it reads its children
itself (tabs); its ancestors are not. A block of more than 64 children
renders its positions in groups of about 64, keyed by the node key of their
first position and split when they reach 128, so that an update to one
position clones the fibers of its group and of the groups rather than of
every sibling; an insertion elsewhere moves no position to another group.
The server holds a batch of kept elements alone, which changes nothing the
browser shows, for `updateKeepDelayMs` (100 ms) instead of the batch delay,
under the 300 ms after which the browser rebuilds the elements a run kept:
a long run of kept elements is a few updates, each one commit, not one
every 8 ms.

Chromium's deferral holds every task of the page's thread, the WebSocket's
own messages included, until the frame that follows a click has rendered; a
reply that arrives within that frame is therefore painted in the one after
it. With `blitnoi.protocol.crossOriginIsolation`, the server's responses
carry `Cross-Origin-Opener-Policy: same-origin` and
`Cross-Origin-Embedder-Policy: credentialless`, the page is cross-origin
isolated, and `createSessionSocket` returns a socket held by a dedicated
worker (`SessionSocket.worker.ts`), whose thread the deferral does not
touch. The worker numbers every frame it receives, writes it into a ring in
a `SharedArrayBuffer` (`SessionSocketRing.ts`, 512 KiB, records of
`[seq, length, bytes]` that wrap with the power-of-two size) and posts it to
the page as well. For two seconds after the page last sent or received
anything, the page reads the ring in `requestAnimationFrame`, which runs
before the frame is rendered; frames are applied once, in order, from
whichever path brings them first, a record the ring had no room for (over
half the ring, or a full ring) is left to the posted message and the ring's
later records wait for it. An idle page polls nothing; a hidden page gets
its frames by message. The transport, the reducer and the renderers are
unchanged: the worker socket has the surface the connection uses. Without
isolation (the option off, a browser without `credentialless`) the browser's
own socket is used as before. Measured with the Element Timing API on a
button page: the result is painted 13 ms after the click instead of 29.
