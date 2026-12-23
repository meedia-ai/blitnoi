# Browser storage

`bn.ext.local_storage` and `bn.ext.cookies` read and write the viewer's
browser ([specification](../specs/speci_issue_5105.md)): the settings, the
filters and an unsent draft that survive a reload with no account and no
database, and a token in a cookie no script of the page can read. The names
are those of Streamlit's own draft specifications, `st.local_storage` and
`st.cookies`, which Blitnoï will follow when they ship.

```python
from datetime import timedelta

import blitnoi as bn

# A remembered theme: JSON values, kept by this browser for this app. The
# stored value seeds the widget's key once; a widget whose `value` changes
# from run to run would be a new widget each time, and drop the next change.
bn.session_state.setdefault("theme", bn.ext.local_storage.get("theme", "light"))
bn.ext.local_storage["theme"] = bn.radio("Theme", ["light", "dark"], key="theme")

# An unsent draft, forgotten after a week.
bn.session_state.setdefault("draft", bn.ext.local_storage.get("draft", ""))
draft = bn.text_area("Message", key="draft")
bn.ext.local_storage.set("draft", draft, expires_in=timedelta(days=7))

# A token in an HttpOnly cookie, which the page's scripts cannot read.
if bn.button("Sign in"):
    bn.ext.cookies.set("session", new_token(), httponly=True, max_age=86400)
```

- **Local storage** is a mapping of JSON values: `ls[key]`, `get`, `in`,
  iteration, `len`, `set(key, value, expires_in=timedelta)`, `del ls[key]`,
  `delete(key)` and `clear()`. A value that is not JSON raises
  `client-storage-unserializable`; tuples come back as lists. Keys are stored
  as `blitnoi_ls_<app id>_<key>`, so that two apps on one origin keep apart
  and `clear()` removes this app's keys alone. The app's ID follows from
  `server.baseUrlPath` and the script's name; `blitnoi.clientstorage.appId`
  sets one, for apps that share storage on purpose.
- **Cookies** are a mapping of strings: reading gives `st.context.cookies` with
  this session's writes over it, and `set(name, value, *, max_age, expires,
  path="/", domain, secure, httponly, samesite)` writes one, as Streamlit's
  draft has it. `json.dumps` makes a string of anything else. `delete(name,
  path=..., domain=...)` removes one, `HttpOnly` or not. The cookies the server
  owns (`_streamlit_*`, `_xsrf`, `blitnoi_auth_csrf`), and `blitnoi_session`,
  which the resume cookie of earlier releases was named and browsers may still
  send, raise `client-storage-cookie-reserved`, and `samesite="none"` without
  `secure` raises `client-storage-cookie-invalid`. `secure` defaults to True,
  which browsers accept on `localhost` and HTTPS only:
  `blitnoi.clientstorage.cookieSecure = false` changes the default for plain
  HTTP.
- **When writes happen.** A run's writes go to the browser in one batch once
  it ends, in the order the script made them. A cookie a page can set goes
  through `document.cookie`; an `HttpOnly` one, and every removal, through a
  `Set-Cookie` header of `/_blitnoi/cookies`, which only the session's page
  can call, for the cookies its run asked for.
- **What a run reads** (D-3). Within a session, a value written reads back
  at once, in the same run and in the next ones, before the browser has
  applied it. Streamlit's drafts make a write readable only after the next
  page load: an app written for that rule works under Blitnoï's, but one that
  counts on reading its writes at once does not work on Streamlit.
- **When values arrive** (D-2). Once any run of the app has used local
  storage, each browser sends this app's keys with its first message, so a
  session's first run has them. Before that, in the life of the server, the
  first run that uses local storage reads nothing: `local_storage.ready` is
  False, the browser sends its keys, and the session reruns once with them.
  `blitnoi.clientstorage.preload = true` has every browser send its keys from
  the start, for an app that must never show a first run without them. Use
  `ready` to show a placeholder rather than a flash of defaults.
- **Failures.** A full quota, a private window, a frame whose third-party
  storage is blocked, or a cookie refused (a `Secure` one over plain HTTP)
  make the browser report the operation it could not apply: the session's
  view drops it, the session reruns once, one warning is logged per reason,
  and nothing raises. `local_storage.available` and `cookies.available` are
  then False when the browser cannot use the store at all.
- **Limits.** A value over `blitnoi.clientstorage.maxValueBytes` (1 MiB), or
  a total over `maxTotalBytes` (4 MiB), raises `client-storage-too-large`
  before anything is sent; a cookie over 4096 bytes raises
  `client-storage-cookie-too-large`. Browsers keep 5 to 10 MB of local
  storage per origin, shared by the apps on it.
- **Sessions and tabs.** Each session has its view of the browser: a value
  another tab writes shows after a reload. Outside a session, as in an
  `st.App` route or a background task, both raise `client-storage-no-session`.
- **What not to store** (D-4). Local storage is readable by any script of the
  origin: never a secret, a token or personal data there. A token belongs in
  an `HttpOnly`, `Secure`, `SameSite` cookie. What the browser holds is the
  viewer's, who can change it: never anything the app must be able to trust.
  Under the ePrivacy directive and the GDPR, storing what the app does not
  strictly need for a service the user asked for requires the user's consent,
  which is the deployment's to collect; `blitnoi.clientstorage.enabled = false`
  turns browser storage off, and every call then raises
  `client-storage-disabled`.
- **In `AppTest`**, `at.local_storage` and `at.cookies` are the browser's
  stores: set them before `run()`, and read what the run left, with
  `at.local_storage.operations`, the operations of the last run, in order.
- **Static snapshots** show the page as it was, and write nothing in the
  browser; the exporter warns once.
- **Metrics:** `blitnoi_client_storage_operations` and
  `blitnoi_client_storage_failures`, by reason, once a script used browser
  storage.

**From `streamlit_javascript` or a cookie manager component** (D-5). They
read the browser with a component that renders, then rerun the script once it
answers: every read costs a render, which is why apps built on them call
`st.stop()` until a value comes. Here the browser's keys come with the
session, and a script reads them as a dict.

| Before | Blitnoï |
|---|---|
| `st_javascript("localStorage.getItem('k')")` | `bn.ext.local_storage.get("k")` |
| `st_javascript("localStorage.setItem('k', v)")` | `bn.ext.local_storage["k"] = v` |
| `CookieManager().get("k")` / `set("k", v, expires_at=...)` / `delete("k")`, of `extra-streamlit-components` | `bn.ext.cookies.get("k")` / `set("k", v, expires=...)` / `delete("k")` |

Values written by those components keep their own keys: Blitnoï reads only
the local storage keys it wrote, and every cookie.

| Option | Default | Meaning |
|---|---|---|
| `blitnoi.clientstorage.enabled` | `true` | `false` makes every call raise `client-storage-disabled` |
| `blitnoi.clientstorage.preload` | `false` | Every browser sends this app's keys as it connects |
| `blitnoi.clientstorage.appId` | `""` | The app's namespace in local storage; its own ID when empty |
| `blitnoi.clientstorage.maxValueBytes` | `1048576` | The largest value, in bytes |
| `blitnoi.clientstorage.maxTotalBytes` | `4194304` | The most the app keeps in local storage, in bytes |
| `blitnoi.clientstorage.cookieSecure` | `true` | The default of `secure` |
| `blitnoi.clientstorage.cookieSameSite` | `"lax"` | The default of `samesite` |
