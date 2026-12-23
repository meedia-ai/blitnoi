# Overload

A server that cannot keep up serves everybody slowly: as users arrive, every
interaction waits longer in the queue of runs. With
`blitnoi.overload.maxWait`, it turns new browsers away instead, and the
sessions under way keep answering.

```toml
[blitnoi.overload]
maxWait = 1.0      # seconds a run may wait for its turn
maxSessions = 500  # sessions the server holds at once
```

- A browser asking for a new session gets HTTP 503 with `Retry-After` while
  the app is behind. The frontend, as Streamlit's does, shows the app
  connecting and tries again every 4 seconds at most, and gets in as soon as
  the server has room.
- The sessions under way are untouched, and a browser that comes back to the
  session it had is always let in.
- `/_stcore/health` still answers 200: a busy server has not failed, and a
  liveness probe must not restart it.
- The app is behind when a run has waited for its turn longer than
  `maxWait`, which needs a limit on the runs (`BLITNOI_MAX_CONCURRENT_RUNS`,
  set by default), or when it holds `maxSessions` sessions, browser
  connected or not.
- With a limit set, `/_stcore/metrics` adds `blitnoi_overloaded`, whether the
  app turns sessions away, and `blitnoi_refused_sessions`, how many it has
  turned away: an autoscaler can watch either.
- Both options are 0 by default, which turns nobody away, as Streamlit turns
  nobody away. See [Overload](../specs/overload.md).

| Option | Environment variable | Default |
|---|---|---|
| `blitnoi.overload.maxWait` | `STREAMLIT_BLITNOI_OVERLOAD_MAX_WAIT` | `0.0` |
| `blitnoi.overload.maxSessions` | `STREAMLIT_BLITNOI_OVERLOAD_MAX_SESSIONS` | `0` |
