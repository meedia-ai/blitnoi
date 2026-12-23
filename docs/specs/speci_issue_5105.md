# Functional specification: storage in the browser — local storage and cookies

| | |
|---|---|
| Source request | [streamlit/streamlit#5105](https://github.com/streamlit/streamlit/issues/5105), "Interact with local storage" |
| Related requests | [#861](https://github.com/streamlit/streamlit/issues/861) (write cookies, 207 👍, closed 2026-04-10), [#14730](https://github.com/streamlit/streamlit/issues/14730) (write cookies during a session), [#13609](https://github.com/streamlit/streamlit/issues/13609) (bind widget values to local storage), [#10041](https://github.com/streamlit/streamlit/issues/10041) (browser session API), [#11012](https://github.com/streamlit/streamlit/issues/11012) (preserve session state), [#7892](https://github.com/streamlit/streamlit/issues/7892) and [#9421](https://github.com/streamlit/streamlit/issues/9421) (custom cookies, closed), Streamlit's draft specs [`2026-03-15-local-storage-api`](https://github.com/streamlit/streamlit/blob/main/specs/2026-03-15-local-storage-api/product-spec.md) and [`2026-03-13-cookie-read-write-api`](https://github.com/streamlit/streamlit/blob/main/specs/2026-03-13-cookie-read-write-api/product-spec.md), the [Solara cookies and headers API](https://solara.dev/documentation/components/lab/cookies_headers) and [widgetti/solara#773](https://github.com/widgetti/solara/issues/773) |
| Status | Delivered on 2026-09-18 ([Extensions](../extensions/browser-storage.md)); §10 records how the delivery reads the open points |
| Date | 2026-09-17 |
| Baseline | Streamlit 1.69.0 |
| Written against | The Streamlit release of that date, and Blitnoï at `3ad3b3c` |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |
| Builds on | B2, the patch set on the pinned bundle (5370); [6602](speci_issue_6602.md), whose resume cookie (its FR-7) follows the same discipline and is reserved here (FR-10). *Amended on 2026-11-24:* Blitnoï builds the frontend from source and removed the resume cookie, whose name stays reserved |

---

## 1. Summary

A Streamlit app can read cookies and headers and can write neither. Users
have asked for the write half since 2019: #861 collected **207 👍** before
being closed in April 2026 with "we now have `st.context.cookies` for
reading cookies, Starlette for writing custom cookies on HTTP requests, and
a cookie manager in streamlit-extras". Local storage has its own thread,
#5105, with 65 👍 and six years of workarounds built on
`streamlit_javascript` — each of them costing a double render, which is why
its comments are full of `st.stop()` tricks.

The same gap is Solara's most-commented open issue (#773, cookie
management), and Solara covers the read half with `solara.lab.cookies` and
`solara.lab.headers`.

Blitnoï adds, as an extension, both halves, under the names Streamlit has
proposed in its own draft specifications (A-4):

```python
import blitnoi as bn

bn.ext.local_storage["theme"] = "dark"  # JSON, per browser
bn.ext.local_storage.set("draft", form, expires_in=timedelta(days=7))

bn.ext.cookies.set("consent", "granted", max_age=31536000, httponly=True)
del bn.ext.cookies["tracking"]
```

with three things Streamlit's drafts leave out, and that are the difference
between an API and a usable one:

- **A value written is readable in the same run.** Both Streamlit drafts
  state that writes "become readable on the next page load/rerun". Blitnoï
  keeps the session's view consistent, and says exactly when the browser
  catches up (FR-6).
- **A cookie can really be `HttpOnly`.** A cookie sent to the browser as an
  instruction for JavaScript cannot be; Blitnoï writes cookies from the
  server, with `Set-Cookie` (FR-5), which is the only way to store a token
  that a cross-site script cannot read.
- **Values are there before the first run**, with
  `blitnoi.clientstorage.preload`, so that an app that restores a draft does
  not render an empty page first (FR-4).

`bind="local-storage"` on widgets (#13609) follows the same route once
Streamlit's binding settles (§9, Q5).

---

## 2. Understanding the need

### 2.1 Demand signals

Counted on 2026-09-17.

- **#5105**, opened 2022-08-07 by sg-s, **65 👍**, 12 comments, labelled
  `feature:st.context`: `st.local_storage.a = 1`, read back after a reload.
  jrieke, 2022-09-21: "this isn't super trivial to implement on some hosting
  solutions due to iframes, so we probably won't address this in the near
  future". Its uses, from the thread: a per-user score in an app with no
  server-side store, view settings, and "save the results of the application
  so that the user can continue where he left off (closed the tab or
  browser)" — with the reason for choosing local storage over cookies:
  "cookies have limits on the size of the stored data".
  The workarounds are all `streamlit_javascript`, and all suffer the same
  double render; sfc-gh-jcarroll published a dict-like wrapper as a gist in
  2024. lukasmasuch, 2026-03-25, pointed at a local-storage manager in
  `streamlit-extras` 1.0.0; on 2026-04-11 he opened a **draft product spec**
  on the main branch.
- **#861**, "Ability to write cookies", tconkling, 2019-12-18, **207 👍**,
  55 comments, **closed completed 2026-04-10** by lukasmasuch with the
  sentence quoted in §1, and the note that writing "programmatically … during
  user sessions" continues in #14730.
- **#14730**, lukasmasuch, 2026-04-11, 12 👍: "Provide `st.cookies` or
  `st.context.cookies` as a writable dict that syncs the cookies with the
  user browser of a given session", with a **draft spec** linked.
- **Streamlit's two draft specs**, on the main branch, give the API this
  specification adopts (§2.4).
- **#13609**, jrieke, 2026-01-16, 8 👍: `bind="local-storage"` on widgets,
  "since we are currently working on binding widget values to query params,
  and could reuse the same functionality".
- **#10041** (21 👍) and **#11012** (16 👍) reach the same place from the
  state side: both list local storage as a way to "keep user state after
  refreshing or reopen browsers".
- **Solara**: `solara.lab.cookies` and `solara.lab.headers` read what the
  browser sent. Writing is **#773, the most-commented open issue of the
  Solara repository** (12 comments), and #774 notes that cookies arrive
  after `on_kernel_start`, too late for the code that wants them. The
  lesson Blitnoï takes from #774 is FR-4: values must be there *before* the
  first run, not after it.

### 2.2 Who needs it

| Persona | Need |
|---|---|
| **App developer** of a tool people return to | The theme, the filters, the sidebar state and an unsent draft survive a reload, with no account and no database. |
| **App developer** doing authentication himself | A token in an `HttpOnly`, `Secure`, `SameSite` cookie, which is the only correct place for one. |
| **Its user** | The page opens with the settings already applied, not with a flash of defaults. |
| **Operator under the ePrivacy directive** | Knowing what is written, when, and being able to turn it off entirely. |
| **Security reviewer** | A value from a browser is data, never code, and never a way into another session. |

### 2.3 Needs derived from the discussion

- **N1. Read and write local storage**, with JSON values and an expiry
  (#5105, Streamlit's draft).
- **N2. Read and write cookies**, with the attributes that make a cookie
  safe (#861, #14730).
- **N3. Values before the first run**, not after a second render (#5105's
  comments, Solara #774).
- **N4. A consistent view within a run**: what was just written reads back.
- **N5. Real `HttpOnly`**, which no frontend-applied cookie can provide.
- **N6. Bounds and honesty**: quotas, what happens when they are exceeded,
  and what a private window does.
- **N7. Nothing changes** for apps that do not use it.

### 2.4 What Streamlit and Blitnoï do today

**Streamlit**:

- `st.context.cookies` and `st.context.headers` read what arrived with the
  request. There is no write, and no local storage at all.
- An `st.App` route can set a cookie on **its own** HTTP response, which is
  what closed #861. It cannot set one during a session, when the only
  channel open is the WebSocket.
- **Draft spec, local storage**: `st.local_storage` as a mapping, with
  `get`, `[]`, `set(key, value, *, expires_in: timedelta | None = None)`,
  `delete`, `clear`, `in` and iteration; values serialized to JSON
  automatically; keys namespaced `st_ls_{app_id}_{key}`; about 1 MB per
  value and 5–10 MB in total; and, explicitly, "writes queue during script
  execution, visible only after browser reload". `st.session_storage`,
  `bind="localstorage"` and encryption helpers are out of its scope.
- **Draft spec, cookies**: `st.cookies` as a mutable mapping, with

  ```python
  def set(name, value, *, max_age=None, expires=None, path="/",
          domain=None, secure=True, httponly=False,
          samesite="lax") -> None
  ```

  string values only, about 4 KB per cookie, names without `=`, `;` or
  whitespace, and: "Cookies are queued during script run and sent in the
  ForwardMsg. They become readable on the **next** page load/rerun."
  `AppTest` support is out of its scope.

  A cookie applied by the frontend from a `ForwardMsg` is written with
  `document.cookie`, which cannot set `HttpOnly`: the parameter is in the
  signature, and the mechanism cannot honor it (N5).

**Blitnoï today**:

- `st.context.cookies` and `st.context.headers` behave as Streamlit's
  (`python/blitnoi/_context.py`); the Rust server holds the request's headers
  for the session.
- The server owns its HTTP endpoints and can add its own outside Streamlit's
  reserved prefixes (`/_stcore/`, `/media/`, `/component/`, `/static/`).
- The patch set on the pinned bundle (B2) is built, with Blitnoï protobuf
  fields numbered from 1000 and a fetch script that applies and checksums
  the patches.

---

## 3. Goals and non-goals

### Goals

- **G1.** `bn.ext.local_storage`, with Streamlit's proposed API (N1).
- **G2.** `bn.ext.cookies`, with Streamlit's proposed API, and `HttpOnly`
  that works (N2, N5).
- **G3.** Values available before the first run (N3).
- **G4.** A view consistent within a session (N4).
- **G5.** Quotas, failures and private windows stated and observable (N6).
- **G6.** Every valid Streamlit script behaves exactly as on Streamlit
  (P-1, P-2).

### Non-goals

- **A consent banner**, or any legal apparatus. Blitnoï gives the switch
  (FR-9) and the documentation (D-4); consent is the deployment's.
- **Encryption of stored values.** An app that stores a secret in local
  storage has already lost; the documentation says so (D-4).
- **`sessionStorage`**, as Streamlit's draft also excludes it (§9, Q3).
- **Server-side session persistence**: that is
  [6602](speci_issue_6602.md). This specification stores in the browser.
- **Reading another origin's storage**, or anything a page cannot do itself.
- **Making an embedded app work where the host forbids storage.** In an
  iframe with third-party storage blocked — jrieke's objection of 2022 —
  reads return nothing and writes are dropped; FR-8 makes that visible
  rather than mysterious.

---

## 4. Functional requirements

### 4.1 Local storage

**FR-1. `bn.ext.local_storage`** is a `MutableMapping` with the members of
Streamlit's draft:

| Member | Meaning |
|---|---|
| `local_storage[key]` | The value, or `KeyError`. |
| `local_storage.get(key, default=None)` | The value or a default. |
| `local_storage[key] = value` | Queues a write. |
| `local_storage.set(key, value, *, expires_in=None)` | A write with a lifetime, `expires_in` a `timedelta`. |
| `del local_storage[key]`, `local_storage.delete(key)` | Queues a removal. |
| `local_storage.clear()` | Removes every key of this app (FR-3). |
| `key in local_storage`, iteration, `len`, `items()` | As a mapping. |

- Values are serialized to JSON, as the draft has them. A value that is not
  JSON-serializable raises `client-storage-unserializable`.
- An expired value reads as absent, and the browser drops it.

**FR-2. Sizes.** A value of more than
`blitnoi.clientstorage.maxValueBytes` (1 MiB by default), or a total above
`maxTotalBytes` (4 MiB), raises `client-storage-too-large` before anything
is sent. The browser's own quota may still refuse a write, which is FR-8.

**FR-3. Namespacing.** Keys are stored under
`blitnoi_ls_<app id>_<key>`, following the draft's `st_ls_{app_id}_{key}`
with Blitnoï's prefix, so that two apps on one origin do not collide and
`clear()` touches only this app's keys. The app id is the one Blitnoï
already derives for an app; `blitnoi.clientstorage.appId` overrides it, for
apps that want to share storage on purpose.

### 4.2 When values arrive

**FR-4. Preloading.** The browser sends its snapshot of this app's keys with
its connection, so the values are in place **before the first run**.

- The snapshot is sent only when the app needs it: the server asks for it
  when `blitnoi.clientstorage.preload` is `true`, or when a previous run of
  this app used `bn.ext.local_storage`, which the server remembers per app.
- **The first run of an app that has never used the feature therefore reads
  nothing**, and the values arrive for the second run. The documentation
  states this plainly, and `preload = true` removes it for apps that care
  (D-2). This is the honest consequence of P-2: a browser that sends its
  storage to an app which never asked would be a behavior change no script
  requested.
- `bn.ext.local_storage.ready` is `False` in a run with no snapshot yet, and
  `True` otherwise, so an app can render a skeleton rather than a default.

**FR-5. How a write reaches the browser.**

| Store | Route |
|---|---|
| Local storage | A Blitnoï protobuf field on the run's message carries the operations; the patched bundle applies them when it applies the run (Tier 3, B2). |
| Cookies **without** `httponly` | The same route. |
| Cookies **with** `httponly` | The patched bundle posts the operation to `/_blitnoi/cookies`, with the session's XSRF token, and the Rust server answers with the `Set-Cookie` headers. Only this route can set `HttpOnly` (N5). |

Operations are applied in the order the script issued them, at the end of
the run that issued them, in one batch.

**FR-6. What a run sees.** Within a session, the mapping is consistent: a
value written in a run reads back in that run and in the following ones,
whether or not the browser has confirmed it.

- The server keeps the session's view: the last snapshot, with the queued
  operations applied.
- When the browser reports that an operation failed (FR-8), the view is
  corrected and the session reruns once, so the page never claims to have
  saved something it did not.
- This is the one place where Blitnoï departs from Streamlit's drafts, which
  make a write readable only on the next load. The difference is stated in
  the documentation (D-3), and it is a strict improvement: an app written
  against Streamlit's rule also works under this one.

### 4.3 Cookies

**FR-7. `bn.ext.cookies`** is a mutable mapping with Streamlit's proposed
signature:

```python
bn.ext.cookies.set(
    name, value, *,
    max_age=None,        # int | timedelta
    expires=None,        # datetime
    path="/",
    domain=None,
    secure=True,
    httponly=False,
    samesite="lax",      # "strict" | "lax" | "none"
)
```

- Values are strings, as the draft has them; about 4 KiB per cookie, and
  names without `=`, `;` or whitespace, each checked before sending, with
  the errors of FR-10.
- Reading returns what `st.context.cookies` returns, plus this session's
  queued writes (FR-6). `st.context.cookies` itself is unchanged: it
  reports what the request carried, as Streamlit specifies.
- An `HttpOnly` cookie cannot be read back by the browser, and Blitnoï reads
  it from the request instead, which is where it belongs.
- `samesite="none"` without `secure=True` raises
  `client-storage-cookie-invalid`, as browsers require.
- Deleting sends an expiry in the past, with the same `path` and `domain`.

### 4.4 Failures

**FR-8.** A browser may refuse a write: a full quota, a private window, a
third-party context with storage blocked, or a user setting.

- The bundle reports each failed operation, with its reason.
- Blitnoï corrects the session's view (FR-6), logs one warning per session
  and per reason, and raises nothing: a storage failure must not break a
  page.
- `bn.ext.local_storage.available` and `bn.ext.cookies.available` are
  `False` when the browser reported that the store is unusable, so an app
  can say so rather than silently forget.

### 4.5 Configuration

**FR-9.** In a `[blitnoi.clientstorage]` table (K-1), set like Streamlit's
options (K-3), not scriptable (K-4).

| Option | Environment variable | Type | Default | Meaning |
|---|---|---|---|---|
| `blitnoi.clientstorage.enabled` | `STREAMLIT_BLITNOI_CLIENTSTORAGE_ENABLED` | `bool` | `true` | `false` makes every call raise `client-storage-disabled`, for a deployment that forbids browser storage. |
| `blitnoi.clientstorage.preload` | `STREAMLIT_BLITNOI_CLIENTSTORAGE_PRELOAD` | `bool` | `false` | Ask for the snapshot at every connection (FR-4). |
| `blitnoi.clientstorage.appId` | `STREAMLIT_BLITNOI_CLIENTSTORAGE_APP_ID` | `str` | `""` | The namespace of FR-3; empty means the app's own id. |
| `blitnoi.clientstorage.maxValueBytes` | `STREAMLIT_BLITNOI_CLIENTSTORAGE_MAX_VALUE_BYTES` | `int` | `1048576` | FR-2. |
| `blitnoi.clientstorage.maxTotalBytes` | `STREAMLIT_BLITNOI_CLIENTSTORAGE_MAX_TOTAL_BYTES` | `int` | `4194304` | FR-2. |
| `blitnoi.clientstorage.cookieSecure` | `STREAMLIT_BLITNOI_CLIENTSTORAGE_COOKIE_SECURE` | `bool` | `true` | The default of `secure` in FR-7. |
| `blitnoi.clientstorage.cookieSameSite` | `STREAMLIT_BLITNOI_CLIENTSTORAGE_COOKIE_SAME_SITE` | `str` | `"lax"` | The default of `samesite`. |

### 4.6 Security

**FR-10.**

- **A value from a browser is data.** It is parsed as JSON, never
  unpickled, never evaluated, and never used to name a file or a key
  outside this app's namespace.
- **The cookie endpoint** `/_blitnoi/cookies` accepts only a request carrying
  the session's XSRF token and its WebSocket-established session, refuses
  cross-origin requests, and can set cookies only for names the running
  script asked for in that run. It never sets Streamlit's or Blitnoï's own
  cookies, which FR-11 reserves.
- **Reserved names.** `_xsrf`, the `st.login` cookies and `blitnoi_session`
  (6602) cannot be written or deleted through `bn.ext.cookies`:
  `client-storage-cookie-reserved`. *2026-11-24:* Blitnoï no longer sets
  `blitnoi_session` (6602, FR-7); the name stays reserved, since browsers
  may still send one an earlier release set.
- **No secrets.** The documentation states that local storage is readable by
  any script on the origin, and that a token belongs in an `HttpOnly`
  cookie (D-4).
- **Logs.** Keys are logged, values never.

### 4.7 Validation and errors

**FR-11.** Invalid use raises `StreamlitAPIException` with a stable
`error_id` (A-9).

| Condition | Message | `error_id` |
|---|---|---|
| A value that is not JSON-serializable | ``bn.ext.local_storage["<key>"] must be JSON-serializable: <error>.`` | `client-storage-unserializable` |
| Over a size limit | ``bn.ext.local_storage["<key>"] is <n> bytes, over blitnoi.clientstorage.maxValueBytes (<m>).`` | `client-storage-too-large` |
| A cookie over 4 KiB | ``The cookie "<name>" is <n> bytes; browsers drop cookies over 4096.`` | `client-storage-cookie-too-large` |
| An invalid cookie name | ``A cookie name cannot contain "=", ";" or whitespace: "<name>".`` | `client-storage-cookie-name` |
| `samesite="none"` without `secure` | ``samesite="none" requires secure=True.`` | `client-storage-cookie-invalid` |
| A reserved cookie | ``The cookie "<name>" is reserved by the server.`` | `client-storage-cookie-reserved` |
| Disabled by configuration | ``Browser storage is disabled by blitnoi.clientstorage.enabled.`` | `client-storage-disabled` |
| Used outside a session (a route, a lifespan) | ``bn.ext.local_storage belongs to a session; it cannot be used from a route.`` | `client-storage-no-session` |

### 4.8 Interaction with existing behavior

**FR-12.**

- **`st.context.cookies` and `st.context.headers`**: unchanged.
- **`st.login`**: unchanged; its cookies are reserved (FR-10).
- **Durable sessions (6602)**: independent. `blitnoi_session` is reserved,
  and an app may store its own identifier beside it. *2026-11-24:* the
  cookie is no longer set; its name stays reserved.
- **Static export (611)**: an exported page has no session; the snapshot
  taken at export time is frozen into it, and writes do nothing. The
  exporter warns once when a page used browser storage.
- **`AppTest`**: `at.local_storage` and `at.cookies` set the snapshot before
  `run()` and record the operations a run issued, so a test asserts on them.
  Streamlit's draft leaves `AppTest` out of scope; Blitnoï does not, because
  a feature that cannot be tested will be used wrongly.
- **Metrics**: `/_stcore/metrics` gains operation and failure counts by
  reason, only once the feature is used.

---

## 5. Compatibility requirements

- **C-1. Inert until used** (P-2). With `preload` off and no script call,
  the browser sends no snapshot, the run's messages carry no Blitnoï field,
  `/_blitnoi/cookies` is never called, and the patched bundle behaves exactly
  as the stock one, as B2 requires.
- **C-2. Ambient only through `preload`** (P-3). `preload = true` makes
  every browser send its snapshot at connection: that is a new message a
  script did not ask for, so it is off by default and the option turns it
  off again.
- **C-3. Portability** (A-7). On Streamlit, `bn.ext` raises
  `AttributeError`; `streamlit-extras`' local storage and cookie managers
  remain the way there, and the documentation maps their names to Blitnoï's
  (D-5).
- **C-4. Frontend: Tier 3.** Two patches: one that applies storage
  operations and reports their outcome, one that sends the snapshot when
  asked. Both read Blitnoï fields numbered from 1000; with no field, the
  chunks behave as the stock ones, verified by `compat/run_e2e.py` against
  the patched bundle.
- **C-5. Convergence** (A-5). The names come from Streamlit's own drafts
  (A-4). When `st.local_storage` or `st.cookies` ships, Blitnoï takes them
  and keeps `bn.ext.*` as aliases for at least one minor release. Where
  Streamlit's semantics differ — the visibility rule of FR-6, `HttpOnly` —
  Streamlit's meaning wins at the upgrade, and the release notes say what
  changed.

---

## 6. Documentation requirements

- **D-1.** A "Browser storage" section of `docs/extensions.md`: the two
  mappings, their limits, and the three patterns — a remembered theme, an
  unsent draft, and a token in an `HttpOnly` cookie.
- **D-2.** When values arrive (FR-4): the first-run rule, `preload`, and
  `ready` for a skeleton rather than a flash of defaults.
- **D-3.** The visibility rule (FR-6), and how it differs from Streamlit's
  drafts.
- **D-4.** What not to store: secrets, personal data, anything that must be
  true. What the law expects, in one paragraph, with the statement that
  consent is the deployment's business and `enabled = false` is the switch.
- **D-5.** Moving from `streamlit-extras` and from `streamlit_javascript`:
  the name mapping, and why the double render disappears.

---

## 7. Delivery (non-normative)

### 7.1 Frontend (Tier 3)

- One patch that, on receiving Blitnoï's operations field, applies each
  operation to `localStorage` or `document.cookie`, or posts it to
  `/_blitnoi/cookies` when it is `HttpOnly`, and returns the outcomes.
- One patch that, when the connection message asks, reads this app's
  namespace and sends it with the first back-message.
- Both under `frontend/patches`, each naming this specification, each
  checked by the fetch script and re-ported at every baseline upgrade.

### 7.2 Server side

- `/_blitnoi/cookies`: an endpoint of the Rust server, session-bound and
  XSRF-checked, that answers with `Set-Cookie` headers and nothing else.
- The session's view of the two stores, corrected by the reported outcomes,
  and a rerun when a correction changes it.

### 7.3 Python

- `bn.ext.local_storage` and `bn.ext.cookies`, two mappings over that view,
  with the validation of FR-2, FR-7 and FR-10 done before anything is
  queued.

### 7.4 Suggested delivery order

1. **Cookies, without `HttpOnly`** (FR-7 through the run's message): the
   smallest useful piece, and the one #861's 207 👍 are about.
2. **Local storage** (FR-1 to FR-3, FR-6), with the snapshot and `preload`
   (FR-4).
3. **`HttpOnly` through `/_blitnoi/cookies`** (FR-5, FR-10).
4. **Failures, `AppTest`, metrics and documentation** (FR-8, FR-12, §6).

---

## 8. Acceptance criteria

- **AC-1. Inert.** Without a call and with `preload` off, the parity tests
  and `compat/run_e2e.py` give today's results against the patched bundle,
  and the browser sends and receives nothing new.
- **AC-2. Round trip.** A value written in one session is read by a session
  opened after a reload, in the same browser, in its **first** run when
  `preload` is on.
- **AC-3. First run.** With `preload` off, the first run of a fresh app
  reads nothing and `ready` is `False`; the second run reads the value.
- **AC-4. Same run.** A value written at the top of a run reads back at the
  bottom of that run.
- **AC-5. Namespacing.** Two apps on one origin do not see each other's
  keys, and `clear()` leaves the other app's keys alone.
- **AC-6. Expiry.** A value set with `expires_in=timedelta(seconds=1)` reads
  as absent two seconds later, and is gone from the browser.
- **AC-7. Cookies.** A cookie set with `httponly=True`, `secure=True`,
  `samesite="strict"` arrives with exactly those attributes, is invisible to
  `document.cookie`, and is readable by the app on the next request.
- **AC-8. Reserved.** Writing `_xsrf`, an `st.login` cookie or
  `blitnoi_session` raises `client-storage-cookie-reserved`, and no header is
  sent.
- **AC-9. Quota.** With the browser's quota full, the write fails, one
  warning is logged, `available` is `False`, the page does not break, and
  the session's view no longer claims the value.
- **AC-10. Private window.** In a context where storage is blocked, reads
  return nothing, writes are dropped, and the app still renders.
- **AC-11. Endpoint.** `/_blitnoi/cookies` refuses a request without the
  XSRF token, from another origin, or for a name the run did not ask for.
- **AC-12. Export.** An exported page (611) that used browser storage warns
  once at export and does not write in the browser.
- **AC-13. Errors.** Each row of FR-11 gives its message and `error_id`.

---

## 9. Open questions

- **Q1. The first-run rule** (FR-4). `preload` off by default keeps P-2
  exact, at the cost of a surprising first run.
  - **Recommendation:** keep it off, and remember per app that the feature
    was used, so the surprise lasts one run in the life of an app rather
    than one run per session. Revisit if apps set `preload` universally, in
    which case the default is wrong.
- **Q2. Visibility within a run** (FR-6) departs from both Streamlit
  drafts.
  - **Recommendation:** keep the consistent view, report it in #14730 and
    #5105 while the drafts are open, and be ready to converge (C-5). An app
    written for Streamlit's rule works under Blitnoï's; the reverse is the
    risk, and D-3 names it.
- **Q3. `sessionStorage`.** Streamlit's draft excludes it; #10041's author
  wanted per-tab state.
  - **Recommendation:** not now. If per-tab state is the real want, 6602's
    resume token is a better answer than a third store. *2026-11-24:* the
    token is removed; the session protocol keeps each tab's session
    identity in `sessionStorage`, which makes the session itself per tab.
- **Q4. Automatic JSON for cookies.** The draft says strings only; local
  storage gets JSON automatically.
  - **Recommendation:** follow the draft exactly — strings for cookies —
    and document `json.dumps`. Two stores that differ are less confusing
    than a name that means different things in Blitnoï and in Streamlit.
- **Q5. `bind="local-storage"`** (#13609) on widgets, over Blitnoï's `bind`.
  Today `bind` accepts `"query-params"` and nothing else, and rejects any
  other value with `StreamlitValueError` (`python/blitnoi/_widgets.py:1710`).
  A new accepted value of an existing parameter is a case **the policy does
  not cover**: A-1 governs new parameters, not new values, and a value
  Streamlit later gives another meaning would be as awkward as a name it
  later takes (A-4's reasoning).
  - **Recommendation:** a later increment, after Streamlit's query-parameter
    binding settles, using #13609's exact string so that convergence is free
    — and an amendment to A-1 first, stating that a new accepted value of an
    existing parameter follows the same rules as a new parameter.
- **Q6. The endpoint's name.** `/_blitnoi/cookies` is outside Streamlit's
  reserved prefixes, and is the first path Blitnoï adds of its own.
  - **Recommendation:** reserve `/_blitnoi/` as a prefix now, in the policy,
    before a second feature needs one.

---

## 10. Delivery notes

What the delivery of 2026-09-18 settled where this specification left room.

- **The app's ID** (FR-3). Blitnoï had no ID of an app to reuse: it is the
  first 12 hexadecimal digits of the BLAKE2b hash of `server.baseUrlPath`
  and the main script's file name. Every server of an app shares it, and two
  apps served below different paths of one origin do not.
- **How the snapshot is asked for** (FR-4). Once a run used local storage,
  or with `preload`, `/_stcore/host-config` carries
  `blitnoiClientStorage: {"prefix": ...}`, which the frontend fetches before
  it connects: the patched bundle then appends its snapshot, as Blitnoï's
  field 1003 of `BackMsg`, to its first message, the rerun that starts the
  session. A run without a snapshot asks for one in its batch; the browser
  answers with a `BackMsg` that has no type and asks for a rerun, which the
  server runs as `st.rerun()` does, keeping widget values.
- **Ordering** (FR-6). Batches are numbered per session, and a report names
  the last batch the browser had applied: the view is the report's snapshot
  with the operations of later batches applied again. A failure report
  carries a fresh snapshot, so a refused write simply falls out of the view.
  Successful local writes send `ack: true` without a snapshot or rerun;
  consecutive acknowledgements are coalesced on the server. Python keeps
  only the latest unacknowledged operation per key, with a clear superseding
  prior operations, and ignores snapshots older than its acknowledged state.
  Byte accounting is incremental, including before the first snapshot.
  Cookie operations wait for each HTTP response before continuing, with a
  15-second abort timeout. Failures identify their operation within a batch,
  so a later write to the same cookie is not undone by an earlier failure.
  Reports held during a disconnection retain failures and the sequence of
  their latest snapshot.
- **Routes** (FR-5). A removal goes through `/_blitnoi/cookies` as `HttpOnly`
  cookies do, since a page cannot overwrite an `HttpOnly` cookie. The
  endpoint takes `<session id> <token>`, where the token is a one-time,
  60-second grant of exactly one `Set-Cookie` value made by the run; it
  checks `Origin` against `Host` or `X-Forwarded-Host`, and the XSRF token
  when XSRF protection is on (AC-11).
  Grants are indexed by session, with at most 256 pending grants per session;
  issuing or removing one never scans other sessions' grants.
- **Failures** (FR-8). The patched bundle reports `quota`, `blocked` and
  `refused`; a cookie set through `document.cookie` that does not read back
  (a `Secure` cookie over plain HTTP) is `refused`.
- **Errors** (FR-11). Two identifiers were added for cases the table did not
  list: `client-storage-key-invalid`, for a key that is not a non-empty
  string, and `client-storage-expiry-invalid`, for an `expires_in` that is
  not a `timedelta`. An invalid `samesite`, or a `path` or `domain` holding
  `;`, raises `client-storage-cookie-invalid`.
- **`AppTest`** (FR-12). `at.local_storage` and `at.cookies` are dicts of the
  simulated browser, which preloads: set before `run()`, they hold what the
  run left, with `operations`, the operations of the last run.
- **Q6.** `/_blitnoi/` is the prefix of Blitnoï's own endpoints, and
  `/_blitnoi/cookies` the first.

---

## Appendix A. Evidence

- streamlit/streamlit, counted on 2026-09-17:
  - #5105, sg-s, 2022-08-07, open, 65 👍, 12 comments, labels
    `type:possible-component`, `area:utilities`, `feature:st.context`;
    jrieke 2022-09-21 and 2026-01-16, kaisa-kucherenko 2022-10-13,
    sfc-gh-jcarroll 2024-06-25 (the gist), lukasmasuch 2026-03-25
    (`streamlit-extras` 1.0.0) and 2026-04-11 (the draft spec);
  - #861, tconkling, 2019-12-18, **closed completed 2026-04-10**, 207 👍,
    55 comments; lukasmasuch's closing comment, quoted in §1;
  - #14730, lukasmasuch, 2026-04-11, open, 12 👍, with the draft spec link;
  - #13609, jrieke, 2026-01-16, open, 8 👍; #10041, open, 21 👍; #11012,
    open, 16 👍; #7892 (36 👍) and #9421 (8 👍), closed.
  - `specs/2026-03-15-local-storage-api/product-spec.md` at `902dfec3`:
    the mapping, `set(key, value, *, expires_in)`, `st_ls_{app_id}_{key}`,
    ~1 MB per value and 5–10 MB in total, "writes queue during script
    execution, visible only after browser reload", and the excluded
    `st.session_storage`, `bind="localstorage"` and encryption.
  - `specs/2026-03-13-cookie-read-write-api/product-spec.md` at `bfef842e`:
    `st.cookies`, the `set()` signature of §2.4, string values, ~4 KB,
    the forbidden characters, "queued during script run and sent in the
    ForwardMsg … readable on the next page load/rerun", and `AppTest`
    out of scope.
- widgetti/solara, counted on 2026-09-17: **#773, "Cookie management via
  solara", the most-commented open issue of the repository** (12 comments);
  #774, "Cookies are set after `on_kernel_start` is triggered, which is not
  ideal"; `solara.lab.cookies` and `solara.lab.headers`.
- Blitnoï at `3ad3b3c`: `python/blitnoi/_context.py`; the reserved route
  prefixes in `python/blitnoi/_app.py:47`; `crates/blitnoi-server/src/xsrf.rs`;
  `frontend/patches` and `scripts/fetch-streamlit-frontend.py` (B2).

## Appendix B. Glossary

- **Snapshot:** this app's keys as the browser holds them, sent with the
  connection when the app asks (FR-4).
- **Operation:** a write, a removal or a clear, queued by a run and applied
  by the browser at the end of it (FR-5).
- **The session's view:** the last snapshot with the queued operations
  applied, which is what a script reads (FR-6).
- **Reserved cookie:** a name the server owns and a script cannot write
  (FR-10).
