# Expired sessions

A session waits for its browser for `blitnoi.sessions.disconnectedTtl`
seconds. A phone that froze the page, a laptop that slept longer, a load
balancer that dropped an idle connection, or a restart without a store: the
browser comes back, and its session is gone. Streamlit starts a new one
without a word, and the viewer finds an empty form. Blitnoï tells the app
([specification](../specs/speci_issue_1628.md)):

```python
if bn.ext.sessions.expired:
    bn.warning("Your session expired after a long pause: the form starts over.")
```

or, with no change to the script, the server says it in a toast:

```toml
[blitnoi.sessions]
expiredNotice = "Your session expired: the page starts over."
```

- **What expires.** A browser that names its session, as the frontend
  does when it reconnects or reloads, and does not get it back: unknown,
  ended, refused by the store, or another viewer's. A first visit expires
  nothing, and neither does a second tab, which gets a session of its own
  while the first keeps it.
- **When.** `expired` is true during the first run of the new session, its
  fragments included, and false afterwards; the toast shows in that run.
- **Testing.** `AppTest.from_file("app.py").expire()` runs the script as
  that first run.

**How the browser tells.** The server answers 401 to a page that names a
session it cannot give back. The page then starts a new session, and its
`Hello` names the session it gave up (`expired_session_id`); unless that
session is still held, as another tab's, the new one is the replacement of
an expired session. Under 0.24.0 the page did not name it, and no expiry
was reported for a browser.

Durable sessions make expiries rare; this tells about the rest. A draft
kept in the browser's storage (`bn.ext.local_storage`) survives an expiry,
and the first run of the new session can offer it back.
