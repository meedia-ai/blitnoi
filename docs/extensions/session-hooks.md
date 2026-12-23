# Session hooks

A session's first run and its end have a hook each
([specification](../specs/speci_issue_7688.md)): what a viewer's arrival opens,
their departure closes. A third runs before the callbacks of every
interaction.

```python
import blitnoi as bn


@bn.ext.sessions.on_start
def arrive() -> None:  # once, in the session's first run
    bn.session_state.conn = connect()
    audit("opened", bn.user.email)


@bn.ext.sessions.on_end
def leave() -> None:  # once, when the session leaves
    bn.session_state.conn.close()
    audit("closed", bn.user.email, bn.ext.sessions.ending)
```

- **`on_start`** runs once per session, in its first run, as that run
  reaches the call: put it at the top of the script, before an `on_resume`
  that follows it. A session resumed from the store starts too. It runs in
  the run's context: `st.session_state`, `st.context`, `st.query_params`
  and the output commands work as in the script, and an exception shows as
  an error of the script.
- **`on_end`** runs once when the session leaves the process: its browser
  gone past `blitnoi.sessions.disconnectedTtl`, an eviction to the store, an
  ended sign-in, or the server's shutdown. It runs on a thread of its own,
  with `st.session_state` readable and writable, `st.context` and `st.user`
  readable, and every output command a no-op. What it writes is discarded,
  except before an eviction, where it travels with the session. An
  exception is logged with the session's ID and the session ends all the
  same; the end waits for the functions up to ten seconds.
- **`bn.ext.sessions.ending`** is `"closed"`, `"evicted"` or `"shutdown"`
  inside an `on_end` function, and `None` elsewhere.
- **`guard`** runs before the callbacks of every run that brings widget
  values, that is at every interaction, fragments included
  ([specification](../specs/session_guard.md)). A callback runs before the script, and
  so before any check at its top: an app that checks its viewers itself
  puts the check there. `bn.ext.sessions.end()` in the guard ends the
  session, and neither the callbacks nor the script run; `st.stop()` stops
  the run the same way, the session going on; an exception shows as an
  error of the script, and no callback runs. `st.rerun()` there raises
  `session-guard-rerun`. Register it at the top of the script, whatever
  the viewer: the first run that reaches it registers it for the app.

  ```python
  @bn.ext.sessions.guard
  def still_allowed() -> None:
      if not account_active(bn.session_state.get("username")):
          bn.ext.sessions.end()  # no callback runs
  ```

  With `blitnoi.ext.auth`, nothing is needed: `users.disable` and
  `users.revoke_sign_ins` close the account's open sessions at once in
  their process, and within `blitnoi.auth.recheckInterval` in the others.
- **Stopping the server.** `SIGTERM` and `Ctrl-C` end the sessions in
  order, waiting for the scripts that are running, `on_end` included; with
  a store, the sessions are written to it first.
- **A tab that closes.** `blitnoi.sessions.disconnectedTtl = 0` ends a
  session as soon as its browser goes; the default waits 120 seconds for
  it to come back.
- **Exit when idle.** `blitnoi.server.exitWhenIdle`, in seconds, stops the
  server once it has had no session, parked ones included, for that long,
  counted from its start or from its last session's end, as on `SIGTERM`.
  Unset, or `0`, the server runs until interrupted. It is what a desktop
  bundle sets, so that closing the app's tab ends the app.
