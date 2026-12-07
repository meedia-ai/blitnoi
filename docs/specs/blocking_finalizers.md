# A session closed by the garbage collector blocks the thread that collected it

| | |
|---|---|
| Scope | `AppTest` sessions closed from a `weakref` finalizer, and what `end_session` needs |
| Status | **Fixed on 2026-09-17**: the collector hands a test session over instead of closing it (§7). The five runs it held up are back in the suite, which is green at its usual length |
| Date | 2026-09-17 |
| Found by | The two examples of [background tasks](speci_issue_6687.md), §6, which are held back until this is fixed |
| Baseline | Streamlit 1.68.0 (Python API, protobufs and frontend bundle as pinned in `frontend/SOURCE`) |

---

## 1. What happens

`tests/test_i18n.py::test_the_picker_switches_the_next_run` takes **85.03
seconds** and then fails with `AppTest script run timed out after 3(s)`. The
number is the same at every run, to a hundredth of a second, across five
runs of the whole suite. It is not slowness: it is a wait, and the
arithmetic says which one — `LOCAL_CLOSE_TIMEOUT` is 5 seconds
(`crates/blitnoi-server/src/session.rs`), and 85 = 17 × 5.

## 2. The cycle

Stacks taken every five seconds during the wait
(`faulthandler.dump_traceback_later`) show the same picture throughout: two
to five script threads inside `_lazy_dataframe.clear_session_refs`, each in
a `weakref` finalizer, and fifteen to thirty-nine session-teardown threads
waiting to enter the same function.

1. A script thread takes `DataframeSourceManager._lock`
   (`clear_session_refs`, called by `run_script` at the start of a run, and
   by `end_session`).
2. Inside that lock, any allocation may start a collection, and a collection
   runs the finalizers of what it collects. A suite accumulates `AppTest`
   objects, so a batch of them is collected at once.
3. Each `AppTest` finalizer is `session.close` (`testing/v1/app_test.py`),
   which reaches `LocalSession::close` and **waits up to five seconds** for
   the session's messages to drain.
4. Draining needs that session's teardown, which runs `end_session` on
   another thread, which wants the lock the script thread is holding — and
   the script thread is inside the finalizer, waiting.
5. So every close burns its five seconds. Seventeen collected sessions make
   eighty-five, and the run that was trying to start times out meanwhile.

## 3. Why the obvious fix is not one

Dropping the references outside the lock — collecting what
`clear_session_refs` and `remove_orphaned_sources` remove, releasing the
lock, then dropping — is good hygiene and was tried. It changes nothing
here: the collection that runs the finalizers can start at **any**
allocation inside the lock, not only where a reference is dropped. No
discipline about dropping can make a Python lock safe to hold across
arbitrary allocation.

## 4. What a fix has to settle

The defect is that **a finalizer blocks**. A `weakref` finalizer runs on
whatever thread the collector happens to interrupt, holding whatever locks
that thread holds, so it may not wait for another thread.

- **Make the close from a finalizer not wait.** `AppTest` would hand the
  session to something that closes it outside the collector, and
  `LocalSession::close` would keep its wait for the callers that can afford
  it. What then guarantees, for a test that asserts on teardown, that the
  close has happened?
- **Or take that lock out of the teardown path**, so that `end_session`
  cannot be held up by a script thread: per-session structures that a
  session's teardown owns alone, rather than one manager lock.
- **Or both**, since either alone leaves the other half of the cycle.

## 5. How to reproduce

The whole suite, with the two background-task examples of
[6687](speci_issue_6687.md) run rather than skipped — take the `held_up`
marks off them in `tests/test_examples_bn_ext.py`:

```bash
uv run python -m pytest tests/ -q --ignore=tests/test_redis_cache.py --durations=6
```

`test_the_picker_switches_the_next_run` fails, at 85 seconds. Smaller
selections do not reproduce it: the batch of collected sessions is what
matters, and it takes a whole suite to build one. Stacks come from a plugin
that arms `faulthandler.dump_traceback_later(5, repeat=True)`.

## 6. What it costs today

Nothing that ships: with those five runs skipped, no `AppTest` in the suite
accumulates enough sessions to hit it. It is a latent defect of the test harness, not of
a served app — a served session is closed by the server, not by a collector.
It bounds what the test suite may do, which is how it was found.
