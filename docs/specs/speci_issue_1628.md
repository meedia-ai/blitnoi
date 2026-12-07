# Functional specification: telling the viewer that their session expired

| | |
|---|---|
| Source request | [streamlit/streamlit#1628](https://github.com/streamlit/streamlit/issues/1628), "Improve experience when end user has an intermittent connection" |
| Related requests | [#4297](https://github.com/streamlit/streamlit/issues/4297) (session state reset on WebSocket close), [#8901](https://github.com/streamlit/streamlit/issues/8901) (reconnect to existing sessions, closed), the forum's "Showing a 'session timed out' message after Streamlit WebSocket disconnect" (2026-04) and "Streamlit session keep alive longer for mobile devices" (2025-12), [6602](speci_issue_6602.md) (durable sessions, delivered) |
| Status | Delivered on 2026-10-01: `bn.ext.sessions.expired`, `blitnoi.sessions.expiredNotice`, `AppTest.expire()` ([Extensions](../extensions/expired-sessions.md)); part of the round of the forum review ([evaluation](new_features.md#12-seventh-round-the-forum-review-of-2026-10-01)). *2026-11-24:* a browser's expired session, unreported under the session protocol since 0.24.0, is reported again through `Hello.expired_session_id` (FR-1) |
| Date | 2026-10-01 |
| Baseline | Streamlit 1.68.0 |
| Written against | Streamlit 1.64.0, and Blitnoï at `00fa7d7` |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |
| Builds on | 6602: the frontend names its session when it reconnects, and the resume cookie names it when a page is reloaded. *Amended on 2026-11-24:* 0.25.0 removed the resume cookie; under the session protocol the frontend names its session on reload too (FR-1) |

---

## 1. Summary

A session waits for its browser for `disconnectedTtl` seconds, 120 by
default. A phone whose browser went to the background, a laptop that slept,
a load balancer that dropped an idle WebSocket, or a server that restarted
without a store: the browser comes back, names its session, and the server
no longer has it. Streamlit, and Blitnoï until now, starts a new session
without a word. The viewer finds the form they were filling empty, and
cannot tell why. The forum asks for the message ("This page has timed out"),
and #1628 for the experience as a whole: 6602 made sessions last, and this
specification tells the viewer about the ones that did not.

- **`bn.ext.sessions.expired`**: true in the first run of a session that
  replaces one its browser named, gone since. The script says what it
  wants, in the words of the app.
- **`blitnoi.sessions.expiredNotice`**: a text the server shows as a toast in
  that run, for apps that do not want to change their script.
- **`AppTest.expire()`**: runs a script as that first run.

Tier 0: the server only, with what the protocol already carries.

## 2. Understanding the need

- **#1628**, opened 2020-06-24 by a Streamlit engineer: "when a websocket
  reconnects, the user is provided with a new session and scripts are
  rerun". Closed once #8901 made the frontend name its session as it
  reconnects. What remains is the case where the session is gone anyway:
  no message tells the viewer.
- **The forum, 2026-04** ("Showing a session timed out message"): an app
  behind a load balancer whose idle timeout drops the WebSocket. The
  answer: "there is currently no supported way to render a custom message".
  **2025-12** ("keep alive longer for mobile devices"): the viewer's phone
  freezes the socket, and the page restarts the session. The poster found
  `disconnectedSessionTTL`, which makes it rarer, not visible.
- Blitnoï already knows, at the WebSocket handshake, which session the
  browser names (`ws.rs`, the third subprotocol entry) and which one a
  resume cookie names (6602, FR-7): the information exists, and is thrown
  away. *2026-11-24:* the cookie is removed; the session protocol's `Hello`
  names the session, on reconnection and on reload.

## 3. Goals and non-goals

- **G1.** The first run of a session that replaces an expired one knows
  it, and only that run.
- **G2.** An app that changes nothing in its script can show a message, by
  configuration.
- **G3.** Nothing changes for an app that uses neither: no message, no
  attribute read, the protocol byte for byte Streamlit's.
- **Non-goals.** Restoring the state, which 6602 does; a dialog of the
  frontend when the server cannot be reached, which is Streamlit's own and
  Blitnoï's brand patches name; an idle timeout that ends sessions on
  purpose; telling a first visit anything.

## 4. Functional requirements

- **FR-1. What expires.** A session is the replacement of an expired one
  when the browser, at the WebSocket handshake:
  - names a session by its ID, and does not get it back: unknown, ended,
    refused by a store (6602, FR-9), belonging to another viewer, or not
    handed over in time by the connection that has it;
  - or, with `resumeOnReload`, presents a resume token that names no
    session, or one it cannot get back.
  A page that names no session is a first visit, and expires nothing. A
  token whose session another tab still has gives the new tab a session
  of its own, as 6602's FR-8 says: nothing was lost, and nothing expires.
  *Amended on 2026-11-24:* 0.25.0 removed `resumeOnReload` and its token
  (6602, FR-7); a reloaded page names its session as a reconnecting one
  does, by the first case.
  *Gap noted on 2026-11-24:* under the session protocol, the default since
  0.24.0 and the only one since 0.25.0, the first case does not reach the
  session that replaces the expired one. A browser that names a session it
  cannot get back is answered 401 at the handshake, and the page connects
  again as a first visit, without the old ID: FR-2 and FR-3 report nothing
  for a browser. `AppTest.expire()` (FR-6) still tests an app's handling.
  *Fixed later on 2026-11-24:* the page that gives up a session it cannot
  resume names it in the next Hello (`expired_session_id`, frontend patch
  0044); the server marks the new session expired, unless the named one is
  still held. FR-2 and FR-3 report it again.
- **FR-2. `bn.ext.sessions.expired`.** True during the first run of such a
  session, its fragments included; false in every other run, in a session
  that resumed, and outside a run. It is an attribute of the module, as
  `resumed` is.
- **FR-3. `blitnoi.sessions.expiredNotice`** (string, default `""`, not
  scriptable). When set, the first run of such a session shows it as a
  toast, `duration="long"`, before the script's first element, in the event
  container where toasts go: the script's own elements keep their places.
  Empty, nothing is shown.
- **FR-4. When the run learns it.** The server tells the runner before the
  browser's first message, which starts the first run: the flag is never
  late.
- **FR-5. The session's ID** is a new one, as Streamlit gives it: the
  expired ID is not reused.
- **FR-6. `AppTest.expire()`.** Marks the test's session as replacing an
  expired one, and runs the script: `expired` is true in that run, and the
  notice shows when the option is set. A real replacement starts blank:
  called on a new `AppTest`, before any other run, it tests the same.

## 5. Compatibility requirements

- **C-1.** Without the attribute read and without the option, nothing a
  script or a browser sees changes.
- **C-2.** The notice is a Streamlit toast: the stock frontend shows it.
- **C-3.** Streamlit has no `st.ext`; a portable script tests
  `hasattr(st, "ext")` (policy, A-7).

## 6. Documentation requirements

- **D-1.** `docs/extensions.md`: a section "Expired sessions", after
  "Durable sessions", with the attribute, the option, `AppTest.expire()`,
  and what counts as an expiry; a row in the table.
- **D-2.** `docs/sessions.md`: a paragraph in "The life of a session".
- **D-3.** The README's "Durable sessions" row mentions it.
- **D-4.** Two examples in `examples/bn-ext`: a form that says it was lost,
  and a draft kept in local storage that an expired session offers back.

## 7. Delivery (non-normative)

- `ws.rs`: the expiry, computed from the session the browser named and
  what `resume_by_token` found (now three outcomes: resumed, held by
  another tab, lost); `ScriptRunner::mark_expired`, called before the
  connection's loop starts.
- `_sessions.py`: `mark_expired`, `take_expired`, `show_expired_notice`;
  `_runner.py` takes the mark at the first full run and shows the notice
  before the script; `RunContext.session_expired`.
- Tests: `tests/test_session_expiry.py`, with `AppTest` and against a
  server, by the session's ID and by the resume cookie (*2026-11-24:* by
  the session's ID only, the cookie being removed).

## 8. Acceptance criteria

1. With `disconnectedTtl = 0`, a browser that reconnects naming its session
   gets a new session whose first run reads `expired == True`, and shows
   the notice when it is set.
2. The second run of that session reads `expired == False`, and shows no
   notice.
3. A first visit reads `expired == False`.
4. A browser that gets its session back, from memory or from a store,
   reads `expired == False`.
5. With `resumeOnReload`, a page presenting a token that names no session
   reads `expired == True`. *2026-11-24:* moot, the option is removed; a
   reloaded page naming a session that is gone falls under criterion 1.
6. Without the option and without the attribute, the messages are those of
   Streamlit.
