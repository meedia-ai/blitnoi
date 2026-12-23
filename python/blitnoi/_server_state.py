# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""State shared by every session of the app, with reruns when it changes:
`bn.ext.server_state`, a Blitnoï extension (docs/specs/speci_issue_10067.md).

A run that reads a key follows it, from its page or from the fragment that
read it, as the session's latest run did. A change reruns the sessions that
follow the key, but the one whose run made it, keeping their widget values,
at most once per `blitnoi.serverstate.minRerunInterval` seconds.

The values live in the process, or with `blitnoi.serverstate.backend =
"redis"` in Redis, signed, where every replica of the namespace hears of
each change on a channel, and reruns its own sessions (FR-10, FR-11)."""

from __future__ import annotations

import contextlib
import logging
import math
import pickle
import sys
import threading
import time
import uuid
from collections.abc import Generator, Iterator, MutableMapping
from pathlib import Path
from typing import Any, cast

from blitnoi import _blitnoi, _json
from blitnoi._state import current
from blitnoi.errors import StreamlitAPIException

_LOGGER = logging.getLogger(__name__)
# What iteration, `len` and `keys()` follow: a key that comes or goes
# changes what they give.
_KEYS = "\0keys"
_MISSING = object()


def _check_key(key: Any) -> str:
    if not isinstance(key, str):
        raise StreamlitAPIException(
            f"server_state keys must be strings, not {type(key).__name__}.",
            error_id="server-state-key-invalid",
        )
    return key


def _equal(old: Any, new: Any) -> bool:
    """Whether a new value equals the old one, which then notifies nobody;
    values that cannot tell, such as DataFrames, are not equal."""
    if old is new:
        return True
    try:
        return bool(old == new)
    except Exception:  # noqa: BLE001
        return False


def _min_interval() -> float:
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    value = _config.get_option("blitnoi.serverstate.minRerunInterval")
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise StreamlitAPIException(
            "blitnoi.serverstate.minRerunInterval must be 0 or a positive number "
            f"of seconds, not {value!r}.",
            error_id="server-state-option-invalid",
        )
    return float(value)


def _in_app_test() -> bool:
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    return bool(_config.get_option("global.appTest"))


class _Subscriptions:
    """Which sessions follow which keys, from their page ("") or from
    fragments, as their latest runs read them (FR-4)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_session: dict[str, set[tuple[str, str]]] = {}

    def finish_run(
        self,
        session_id: str,
        reads: set[tuple[str, str]] | None,
        fragment_ids: list[str] | None,
        *,
        complete: bool,
    ) -> None:
        """What the session follows after a run: what the run read, and, for
        a fragment run or a run that did not finish, what it followed."""
        if not reads and not self._by_session:
            return
        with self._lock:
            followed = self._by_session.get(session_id, set())
            if not complete:
                kept = followed
            elif fragment_ids:
                kept = {read for read in followed if read[1] not in fragment_ids}
            else:
                kept = set()
            followed = kept | (reads or set())
            if followed:
                self._by_session[session_id] = followed
            else:
                self._by_session.pop(session_id, None)

    def forget(self, session_id: str) -> None:
        with self._lock:
            self._by_session.pop(session_id, None)

    def followers(
        self, keys: tuple[str, ...], writer: str | None
    ) -> list[tuple[str, list[str] | None]]:
        """The sessions to rerun for `keys`, but the writer's: each with the
        fragments to rerun alone, or None for its page."""
        with self._lock:
            targets = []
            for session_id, followed in self._by_session.items():
                if session_id == writer:
                    continue
                fragments = {fragment for key, fragment in followed if key in keys}
                if fragments:
                    page = "" in fragments
                    targets.append((session_id, None if page else sorted(fragments)))
            return targets

    def all_followers(self) -> list[tuple[str, list[str] | None]]:
        """Every session that follows a key, for changes that may have been
        missed: each with its fragments, or None for its page."""
        with self._lock:
            targets = []
            for session_id, followed in self._by_session.items():
                fragments = {fragment for _, fragment in followed}
                page = "" in fragments
                targets.append((session_id, None if page else sorted(fragments)))
            return targets

    def clear(self) -> None:
        with self._lock:
            self._by_session.clear()


_subscriptions = _Subscriptions()


def _follow(key: str) -> None:
    """A read in a session's run: the session follows the key, from its
    page or from the fragment that read it."""
    context = current()
    if context is None or context.session_id is None or _in_app_test():
        return
    if context.server_state_reads is None:
        context.server_state_reads = set()
    context.server_state_reads.add((key, context.fragment_id or ""))


def finish_run(context: Any, fragment_ids: list[str] | None, *, complete: bool) -> None:
    """Called as a run ends: its session follows what it read."""
    if context.session_id is not None:
        _subscriptions.finish_run(
            context.session_id,
            context.server_state_reads,
            fragment_ids,
            complete=complete,
        )


def forget_session(session_id: str) -> None:
    _subscriptions.forget(session_id)


def follows_any(session_id: str) -> bool:
    """Whether the session follows a key, so that another source of reruns
    holds itself to this feature's interval too (speci_issue_6687.md, FR-7)."""
    with _subscriptions._lock:  # noqa: SLF001 (its own module reads it)
        return bool(_subscriptions._by_session.get(session_id))


def _unavailable(key: str, what: str = "written") -> StreamlitAPIException:
    return StreamlitAPIException(
        f'server_state["{key}"] could not be {what}: the shared store is unavailable.',
        error_id="server-state-unavailable",
    )


def _lock_timeout_error(key: str, timeout: float) -> StreamlitAPIException:
    return StreamlitAPIException(
        f'Could not lock server_state["{key}"] within {timeout:g} s.',
        error_id="server-state-lock-timeout",
    )


class _Memory:
    """The values of the process (FR-2): the objects themselves."""

    def __init__(self) -> None:
        self._values: dict[str, Any] = {}
        self._guard = threading.RLock()
        self._locks: dict[str, threading.RLock] = {}
        self._expiries: dict[str, threading.Timer] = {}

    def get(self, key: str) -> Any:
        with self._guard:
            return self._values[key]

    def contains(self, key: str) -> bool:
        with self._guard:
            return key in self._values

    def keys(self) -> list[str]:
        with self._guard:
            return list(self._values)

    def set(
        self, key: str, value: Any, ttl: float | None, *, rerun: bool, expired: Any
    ) -> Any:
        """Assigns `value`; returns the one it replaced, or `_MISSING`."""
        with self._guard:
            old = self._values.get(key, _MISSING)
            self._values[key] = value
            self._expire_later(key, ttl, expired)
        return old

    def delete(self, key: str, *, rerun: bool) -> None:
        with self._guard:
            del self._values[key]
            self._expire_later(key, None, None)

    def _expire_later(self, key: str, ttl: float | None, expired: Any) -> None:
        expiry = self._expiries.pop(key, None)
        if expiry is not None:
            expiry.cancel()
        if ttl is not None and sys.platform != "emscripten":
            # No threads in the browser (docs/specs/wasm_spike.md): a key
            # with a TTL stays until the page closes.
            timer = threading.Timer(float(ttl), self._expire, (key, expired))
            timer.daemon = True
            self._expiries[key] = timer
            timer.start()

    def _expire(self, key: str, expired: Any) -> None:
        with self._guard:
            # A timer that fired while the key was set again, waiting for
            # the guard, is no longer the key's: the new value stays.
            if self._expiries.get(key) is not threading.current_thread():
                return
            del self._expiries[key]
            self._values.pop(key, None)
        expired(key)

    @contextlib.contextmanager
    def lock(self, key: str, timeout: float | None) -> Generator[None]:
        with self._guard:
            lock = self._locks.setdefault(key, threading.RLock())
        wait = -1 if timeout is None else max(0.0, float(timeout))
        if not lock.acquire(timeout=wait):
            raise _lock_timeout_error(key, timeout or 0.0)
        try:
            yield
        finally:
            lock.release()

    def announce(self, key: str) -> None:
        """Tells the other replicas of a change: none share the process's."""

    def announce_rerun(self, user: str | None) -> None:
        """Tells the other replicas to rerun their sessions: there are none."""

    def close(self) -> None:
        with self._guard:
            for expiry in self._expiries.values():
                expiry.cancel()
            self._expiries.clear()


class _Redis:
    """The values of a namespace in Redis (FR-10, FR-11): signed pickles,
    which this replica keeps once read until a message on the namespace's
    channel says they changed. During an outage, reads give the last values
    the replica knew, and writes fail, so that replicas never silently
    disagree."""

    def __init__(
        self, store: Any, signer: Any, prefix: str, lock_timeout: float
    ) -> None:
        self._store = store
        self._signer = signer
        self._prefix = prefix
        self._lock_timeout = lock_timeout
        self._replica = uuid.uuid4().hex
        self._values: dict[str, Any] = {}
        # When the values this replica knows expire, on its own clock: Redis
        # says how long it keeps each, so that a value expires here whether
        # or not the replica that set it is still there to say so.
        self._deadlines: dict[str, float] = {}
        self._guard = threading.Lock()
        self._down = False
        self._lost = False
        self._stopped = threading.Event()
        # Set while the replica follows the channel.
        self._subscribed = threading.Event()
        self._held = threading.local()
        self._expiries: dict[str, threading.Timer] = {}
        # A read keeps what Redis gave it only if nothing changed the key
        # since it asked: `_clock` counts the changes this replica knows
        # of, `_changed` when each key last changed while reads are under
        # way (`_reads`), and `_cleared` when every key did.
        self._clock = 0
        self._changed: dict[str, int] = {}
        self._cleared = 0
        self._reads = 0
        self._listener = threading.Thread(
            target=self._listen, name="blitnoi-server-state", daemon=True
        )
        self._listener.start()

    @property
    def where(self) -> str:
        return cast("str", self._store.location)

    def _full_key(self, key: str) -> str:
        return f"{self._prefix}:{key}"

    # Outages.

    def _failed(self, error: BaseException) -> None:
        with self._guard:
            if self._down:
                return
            self._down = True
        _LOGGER.warning(
            "Shared state at %s is unavailable (%s: %s): reads give the last values "
            "this replica knew, and writes fail.",
            self.where,
            type(error).__name__,
            error,
        )

    def _succeeded(self) -> None:
        with self._guard:
            if not self._down:
                return
            self._down = False
        _LOGGER.info("Shared state at %s is available again.", self.where)

    # Values.

    def _read(self, key: str) -> Any:
        # Under a lock, a read-modify-write: the value comes from Redis, as
        # the message of the last holder's change may not have arrived yet.
        locked = bool(getattr(self._held, "locks", None))
        with self._guard:
            late = None
            if key in self._values:
                if self._fresh(key):
                    if not locked:
                        return self._values[key]
                else:
                    # Past its deadline before its timer ran, late on a
                    # loaded machine: the expiry is handled here, as the
                    # timer would have, so that the pages that follow the
                    # key hear of it.
                    late = self._expiries.get(key)
                    if late is None:
                        self._forget(key)
        if late is not None:
            late.cancel()
            _, expired = late.args
            self._expire_for(late, key, expired)
        try:
            value, _ = self._fetch(key)
        except OSError as error:
            self._failed(error)
            with self._guard:
                if key in self._values and self._fresh(key):
                    return self._values[key]
            return _MISSING
        self._succeeded()
        return value

    def _fetch(self, key: str) -> tuple[Any, float | None]:
        """The key's value in Redis, or `_MISSING`, and how long Redis
        keeps it still; this replica keeps it, unless the key changed
        while it asked. Raises `OSError` during an outage."""
        with self._guard:
            self._reads += 1
            asked = self._clock
        try:
            since = time.monotonic()
            found = self._store.get_expiring(key)
            if found is None:
                with self._guard:
                    if not self._changed_since(key, asked):
                        self._forget(key)
                return _MISSING, None
            value, ttl = self._open(key, *found)
            if value is not _MISSING:
                self._remember(key, value, ttl, since, None, asked=asked)
            return value, ttl
        finally:
            with self._guard:
                self._reads -= 1
                if not self._reads:
                    self._changed.clear()

    def _open(
        self, key: str, envelope: bytes, ttl: float | None
    ) -> tuple[Any, float | None]:
        from blitnoi import _shared_cache  # noqa: PLC0415 (import cycle)

        try:
            opened = self._signer.open(
                self._full_key(key), envelope, f"server_state[{key!r}]"
            )
        except _shared_cache._Rejected:
            return _MISSING, None
        if opened is None:
            return _MISSING, None
        try:
            value = pickle.loads(opened[0])  # noqa: S301 (signed, FR-11)
        except Exception as error:  # noqa: BLE001
            _LOGGER.debug(
                "Ignored server_state[%r], which cannot be read: %s", key, error
            )
            return _MISSING, None
        return value, ttl

    def get(self, key: str) -> Any:
        value = self._read(key)
        if value is _MISSING:
            raise KeyError(key)
        return value

    def contains(self, key: str) -> bool:
        return self._read(key) is not _MISSING

    def keys(self) -> list[str]:
        try:
            keys = self._store.keys()
        except OSError as error:
            self._failed(error)
            with self._guard:
                return [key for key in self._values if self._fresh(key)]
        self._succeeded()
        return cast("list[str]", keys)

    def _message(self, key: str, *, keys: bool, rerun: bool) -> str:
        return _json.dumps(
            {
                "origin": self._replica,
                "op": "change",
                "key": key,
                "keys": keys,
                "rerun": rerun,
            }
        )

    def set(
        self, key: str, value: Any, ttl: float | None, *, rerun: bool, expired: Any
    ) -> Any:
        try:
            # Protocol 5, as the cache writes its entries (see `_caching`).
            pickled = pickle.dumps(value, 5)
        except Exception as error:
            raise StreamlitAPIException(
                f'server_state["{key}"] must be picklable when '
                f'blitnoi.serverstate.backend is "redis": {error}.',
                error_id="server-state-unserializable",
            ) from error
        # The value in Redis, not the one this replica knows, which may be
        # older: assigning the value the key holds changes nothing, unless
        # the key would lose its expiry.
        try:
            old, old_ttl = self._fetch(key)
        except OSError as error:
            self._failed(error)
            raise _unavailable(key) from None
        if (
            old is not _MISSING
            and ttl is None
            and old_ttl is None
            and _equal(old, value)
        ):
            self._succeeded()
            return old
        envelope = self._signer.seal(self._full_key(key), pickled)
        ttl_ms = 0 if ttl is None else max(1, math.ceil(float(ttl) * 1000))
        message = self._message(key, keys=old is _MISSING, rerun=rerun)
        since = time.monotonic()
        try:
            self._store.set(key, envelope, ttl_ms, message)
        except OSError as error:
            self._failed(error)
            raise _unavailable(key) from None
        self._succeeded()
        self._remember(key, value, ttl, since, expired)
        return old

    def delete(self, key: str, *, rerun: bool) -> None:
        try:
            existed = self._store.delete(
                key, self._message(key, keys=True, rerun=rerun)
            )
        except OSError as error:
            self._failed(error)
            raise _unavailable(key, "deleted") from None
        self._succeeded()
        with self._guard:
            self._forget(key)
        if not existed:
            raise KeyError(key)

    def _fresh(self, key: str) -> bool:
        """Whether a value this replica knows has not expired. Under the
        guard."""
        deadline = self._deadlines.get(key)
        return deadline is None or time.monotonic() < deadline

    def _touch(self, key: str) -> None:
        """The key changed: a read under way keeps nothing of it. Under the
        guard."""
        self._clock += 1
        if self._reads:
            self._changed[key] = self._clock

    def _changed_since(self, key: str, asked: int) -> bool:
        """Whether the key changed after the `_clock` was `asked`. Under the
        guard."""
        return self._changed.get(key, 0) > asked or self._cleared > asked

    def _forget(self, key: str) -> None:
        """Drops what this replica knows of a key. Under the guard."""
        self._touch(key)
        self._values.pop(key, None)
        self._deadlines.pop(key, None)
        expiry = self._expiries.pop(key, None)
        if expiry is not None:
            expiry.cancel()

    def _remember(
        self,
        key: str,
        value: Any,
        ttl: float | None,
        since: float,
        expired: Any,
        *,
        asked: int | None = None,
    ) -> None:
        """Keeps a value this replica set or read, until Redis deletes it:
        `ttl` seconds after `since`, the instant before the store was
        asked. `expired` is for a value this replica set, which then tells
        the others; for one it read, `None`, and `asked` is the `_clock`
        then: a key that changed since keeps its newer state."""
        with self._guard:
            if asked is not None and self._changed_since(key, asked):
                return
            self._forget(key)
            self._values[key] = value
            if ttl is None:
                return
            self._deadlines[key] = since + float(ttl)
            delay = max(0.0, since + float(ttl) - time.monotonic())
            timer = threading.Timer(delay, self._expire, (key, expired))
            timer.daemon = True
            self._expiries[key] = timer
            timer.start()

    def _expire(self, key: str, expired: Any) -> None:
        """Redis has deleted the key. The replica that set it tells the
        others, for those that follow the keys without its value, and its
        own sessions; any other reruns its own followers, so that its pages
        hear of it even when the replica that set it is gone."""
        self._expire_for(threading.current_thread(), key, expired)

    def _expire_for(self, timer: Any, key: str, expired: Any) -> None:
        """`_expire`, for the key's `timer`, run by it or by a read that
        found the key past its deadline first."""
        with self._guard:
            # A timer that fired while the key was set again, waiting for
            # the guard, is no longer the key's: the new value stays. And
            # the expiry runs once, by the timer or by a read.
            if self._expiries.get(key) is not timer:
                return
            del self._expiries[key]
            self._touch(key)
            self._values.pop(key, None)
            self._deadlines.pop(key, None)
        if expired is not None:
            self._publish(self._message(key, keys=True, rerun=True))
            expired(key)
            return
        targets = _subscriptions.followers((key, _KEYS), None)
        if targets:
            _blitnoi.rerun_sessions(targets, _min_interval())

    def _publish(self, message: str) -> None:
        try:
            self._store.publish(message)
        except OSError as error:
            self._failed(error)

    def announce(self, key: str) -> None:
        self._publish(self._message(key, keys=False, rerun=True))

    def announce_rerun(self, user: str | None) -> None:
        self._publish(
            _json.dumps({"origin": self._replica, "op": "rerun", "user": user})
        )

    # Locks: leases in Redis, renewed while held (FR-7).

    @contextlib.contextmanager
    def lock(self, key: str, timeout: float | None) -> Generator[None]:
        held = self._held.__dict__.setdefault("locks", {})
        if key in held:
            held[key] += 1
            try:
                yield
            finally:
                held[key] -= 1
            return
        token = uuid.uuid4().hex
        lease_ms = max(1, int(self._lock_timeout * 1000))
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        while True:
            try:
                acquired = self._store.acquire(key, token, lease_ms)
            except OSError as error:
                self._failed(error)
                raise _unavailable(key, "locked") from None
            if acquired:
                break
            if deadline is not None and time.monotonic() >= deadline:
                raise _lock_timeout_error(key, timeout or 0.0)
            time.sleep(0.05)
        released = threading.Event()

        def renew() -> None:
            while not released.wait(self._lock_timeout / 3):
                try:
                    kept = self._store.renew(key, token, lease_ms)
                except OSError as error:
                    # An outage: the lease may expire before the next try.
                    self._failed(error)
                    continue
                self._succeeded()
                if not kept and not released.is_set():
                    # The lease expired, after a stall longer than
                    # `lockTimeout`: another replica may hold the lock now.
                    _LOGGER.warning(
                        "The lock %r was lost: its lease expired before this "
                        "replica renewed it, and another replica may hold it. "
                        "Raise blitnoi.serverstate.lockTimeout if this recurs.",
                        key,
                    )
                    return

        renewer = threading.Thread(target=renew, name="blitnoi-lease", daemon=True)
        renewer.start()
        held[key] = 1
        try:
            yield
        finally:
            held.pop(key, None)
            released.set()
            try:
                self._store.release(key, token)
            except OSError as error:
                self._failed(error)

    # The channel.

    def _listen(self) -> None:
        while not self._stopped.is_set():
            try:
                subscription = self._store.subscribe()
            except Exception as error:  # noqa: BLE001 (retried)
                self._failed(error)
                self._lost = True
                self._stopped.wait(1.0)
                continue
            self._subscribed.set()
            if self._lost:
                # Changes may have been missed: the values are read again,
                # and every follower reruns, once.
                with self._guard:
                    self._clock += 1
                    self._cleared = self._clock
                    self._values.clear()
                    self._deadlines.clear()
                self._lost = False
                self._succeeded()
                targets = _subscriptions.all_followers()
                if targets:
                    _blitnoi.rerun_sessions(targets, _min_interval())
            while not self._stopped.is_set():
                try:
                    raw = subscription.next(0.5)
                except Exception as error:  # noqa: BLE001 (the channel was lost)
                    self._subscribed.clear()
                    self._failed(error)
                    self._lost = True
                    break
                # A closed backend reruns nobody, whatever it still hears.
                if raw is not None and not self._stopped.is_set():
                    self._receive(raw)

    def _receive(self, raw: bytes) -> None:
        try:
            message = _json.loads(raw)
        except ValueError:
            return
        if not isinstance(message, dict) or message.get("origin") == self._replica:
            return
        if message.get("op") == "change" and isinstance(message.get("key"), str):
            key = message["key"]
            with self._guard:
                self._forget(key)
            if message.get("rerun", True):
                keys = (key, _KEYS) if message.get("keys") else (key,)
                targets = _subscriptions.followers(keys, None)
                if targets:
                    _blitnoi.rerun_sessions(targets, _min_interval())
        elif message.get("op") == "rerun":
            user = message.get("user")
            _blitnoi.rerun_all_sessions(
                user if isinstance(user, str) else None, None, _min_interval()
            )

    def close(self) -> None:
        self._stopped.set()
        with self._guard:
            for expiry in self._expiries.values():
                expiry.cancel()
            self._expiries.clear()
        if threading.current_thread() is not self._listener:
            # It waits at most half a second for a message.
            self._listener.join(timeout=2)


class ServerState(MutableMapping[str, Any]):
    """Blitnoï extension: a mapping shared by every session of the app, as
    `st.session_state` is for one (docs/specs/speci_issue_10067.md).

    A run that reads a key follows it; assigning it a new value, or deleting
    it, reruns the sessions that follow it, keeping their widget values, as
    `st.rerun()` does, and only the fragments that read it when no other
    part of the page did. Values are the objects themselves: assign a new
    object rather than change a shared one, or call `notify(key)`::

        state = bn.ext.server_state
        if "board" not in state:
            state["board"] = load_board()
        bn.dataframe(state.board)        # this session follows "board"
        if bn.button("Refresh"):
            state.board = load_board()   # the others showing it rerun
    """

    def __init__(self) -> None:
        object.__setattr__(self, "_backend", _Memory())
        object.__setattr__(self, "_quiet", threading.local())

    def _use(self, backend: Any) -> None:
        """Keeps the values in `backend`, or in the process for None."""
        old = self._backend
        object.__setattr__(
            self, "_backend", backend if backend is not None else _Memory()
        )
        old.close()

    def _is_quiet(self) -> bool:
        return bool(getattr(self._quiet, "depth", 0))

    # Reads, which follow.

    def __getitem__(self, key: str) -> Any:
        key = _check_key(key)
        _follow(key)
        return self._backend.get(key)

    def __contains__(self, key: object) -> bool:
        key = _check_key(key)
        _follow(key)
        return cast("bool", self._backend.contains(key))

    def __iter__(self) -> Iterator[str]:
        _follow(_KEYS)
        keys: Iterator[str] = iter(self._backend.keys())
        return keys

    def __len__(self) -> int:
        _follow(_KEYS)
        return len(self._backend.keys())

    # Changes, which notify.

    def __setitem__(self, key: str, value: Any) -> None:
        self.set(key, value)

    def set(self, key: str, value: Any, ttl: float | None = None) -> None:
        """Assigns `value`, deleted `ttl` seconds later, if given (FR-3)."""
        key = _check_key(key)
        old = self._backend.set(
            key, value, ttl, rerun=not self._is_quiet(), expired=self._expired
        )
        if old is _MISSING:
            self._changed((key, _KEYS))
        elif not _equal(old, value):
            self._changed((key,))

    def __delitem__(self, key: str) -> None:
        key = _check_key(key)
        self._backend.delete(key, rerun=not self._is_quiet())
        self._changed((key, _KEYS))

    def notify(self, key: str) -> None:
        """Reruns the sessions that follow `key`, as a change would: for a
        value changed in place."""
        key = _check_key(key)
        self._backend.announce(key)
        self._changed((key,), force=True)

    @contextlib.contextmanager
    def no_rerun(self) -> Generator[None]:
        """Changes made inside the block, on this thread, notify nobody."""
        self._quiet.depth = getattr(self._quiet, "depth", 0) + 1
        try:
            yield
        finally:
            self._quiet.depth -= 1

    @contextlib.contextmanager
    def lock(self, key: str, timeout: float | None = None) -> Generator[None]:
        """Holds the key's lock, which the same thread may take again, for
        read-modify-write changes (FR-7); waits at most `timeout` seconds.
        With Redis, it is a lease that excludes the other replicas too, for
        at most `blitnoi.serverstate.lockTimeout` seconds without renewal."""
        with self._backend.lock(_check_key(key), timeout):
            yield

    def _expired(self, key: str) -> None:
        self._changed((key, _KEYS))

    def _changed(self, keys: tuple[str, ...], *, force: bool = False) -> None:
        if not force and self._is_quiet():
            return
        context = current()
        writer = context.session_id if context is not None else None
        targets = _subscriptions.followers(keys, writer)
        if targets:
            _blitnoi.rerun_sessions(targets, _min_interval())

    # Attribute access, as `st.session_state` has.

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        try:
            return self[name]
        except KeyError:
            raise AttributeError(f"server_state has no key {name!r}.") from None

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_"):
            object.__setattr__(self, name, value)
        else:
            self[name] = value

    def __delattr__(self, name: str) -> None:
        try:
            del self[name]
        except KeyError:
            raise AttributeError(f"server_state has no key {name!r}.") from None

    def __repr__(self) -> str:
        return f"ServerState(keys={self._backend.keys()!r})"

    def _reset(self) -> None:
        """Forgets every key and follower, and keeps values in the process,
        for tests."""
        self._use(None)
        _subscriptions.clear()


server_state = ServerState()


def _authentication_configured() -> bool:
    from blitnoi import _auth, _config  # noqa: PLC0415 (import cycle)

    return bool(_auth.get_secrets_auth_section()) or bool(
        _config.get_option("server.trustedUserHeaders")
    )


def request_rerun(*, user: str | None = None, key: str | None = None) -> None:
    """Blitnoï extension: reruns the sessions of the app, from any thread,
    route or lifespan (docs/specs/speci_issue_10067.md, FR-8): every
    session, those whose `st.user` has the email `user`, or those that
    follow `key`, as `server_state.notify(key)` does. The reruns keep widget
    values; called in a script's run, it does not rerun the calling session,
    which `st.rerun()` does."""
    if user is not None and key is not None:
        raise StreamlitAPIException(
            "request_rerun takes user or key, not both.",
            error_id="server-state-request-invalid",
        )
    context = current()
    caller = context.session_id if context is not None else None
    if key is not None:
        key = _check_key(key)
        server_state._backend.announce(key)
        targets = _subscriptions.followers((key,), caller)
        if targets:
            _blitnoi.rerun_sessions(targets, _min_interval())
        return
    if user is not None and not _authentication_configured():
        raise StreamlitAPIException(
            "request_rerun(user=...) needs st.login or trusted user headers.",
            error_id="server-state-user-unknown",
        )
    server_state._backend.announce_rerun(user)
    _blitnoi.rerun_all_sessions(user, caller, _min_interval())


# The Redis backend's configuration (FR-9), resolved when the server starts.


def _option(name: str, fallback: str) -> tuple[Any, str]:
    """A `blitnoi.serverstate.*` option, or else the cache's, with the name of
    the one that gave it."""
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    value = _config.get_option(f"blitnoi.serverstate.{name}")
    if value:
        return value, f"blitnoi.serverstate.{name}"
    return _config.get_option(f"blitnoi.cache.{fallback}"), f"blitnoi.cache.{fallback}"


def _redis_backend() -> _Redis:
    """The Redis backend the options select, checked (FR-9, 5849 FR-23)."""
    from blitnoi import _config, _shared_cache  # noqa: PLC0415 (import cycle)

    url, url_option = _option("redisUrl", "redisUrl")
    if not url:
        raise StreamlitAPIException(
            'blitnoi.serverstate.backend is "redis" but neither '
            "blitnoi.serverstate.redisUrl nor blitnoi.cache.redisUrl is set.",
            error_id="cache-redis-url-missing",
        )
    url = str(url)
    scheme = url.partition("://")[0].lower() if "://" in url else ""
    if scheme not in ("redis", "rediss", "unix"):
        raise StreamlitAPIException(
            f"{url_option} must start with redis://, rediss:// or unix://, "
            f'not "{scheme}".',
            error_id="cache-redis-url-invalid",
        )
    namespace, namespace_option = _option("namespace", "namespace")
    if not namespace:
        raise StreamlitAPIException(
            "blitnoi.serverstate.namespace must be set, or blitnoi.cache.namespace, "
            "when the state is shared: it keeps apart the apps that use the "
            "same Redis.",
            error_id="cache-namespace-missing",
        )
    if not _shared_cache._NAMESPACE.fullmatch(str(namespace)):
        raise StreamlitAPIException(
            f'{namespace_option} may only contain letters, digits, ".", "_" and '
            '"-", up to 64 characters.',
            error_id="cache-namespace-invalid",
        )
    raw, key_option = _option("signingKey", "signingKey")
    unsigned = bool(_config.get_option("blitnoi.cache.allowUnsignedEntries"))
    keys = tuple(key.strip() for key in str(raw or "").split(",") if key.strip())
    if not keys and not unsigned:
        raise StreamlitAPIException(
            "blitnoi.serverstate.signingKey must be set, or blitnoi.cache.signingKey, "
            "when the state is shared, so that Blitnoï only unpickles values it "
            "wrote.",
            error_id="cache-signing-key-missing",
        )
    if any(len(key) < _shared_cache._MIN_KEY_LENGTH for key in keys):
        raise StreamlitAPIException(
            f"{key_option} must be at least 32 characters long.",
            error_id="cache-signing-key-too-short",
        )
    lock_timeout = _shared_cache._check_duration(
        "blitnoi.serverstate.lockTimeout",
        _config.get_option("blitnoi.serverstate.lockTimeout"),
    )
    timeout = _shared_cache._check_duration(
        "blitnoi.cache.timeout", _config.get_option("blitnoi.cache.timeout")
    )
    ca_file = str(_config.get_option("blitnoi.cache.redisCaFile") or "") or None
    ca_pem = None
    if ca_file:
        try:
            ca_pem = Path(ca_file).read_bytes()
        except OSError as error:
            raise StreamlitAPIException(
                f'Cannot read blitnoi.cache.redisCaFile "{ca_file}": '
                f"{error.strerror or error}.",
                error_id="cache-redis-ca-file-invalid",
            ) from None
    prefix = f"blitnoi:{namespace}:state"
    try:
        store = _blitnoi.RedisStateStore(url, prefix, timeout, ca_pem)
    except ValueError as error:
        message = error.args[1] if len(error.args) == 2 else str(error)  # noqa: PLR2004
        raise StreamlitAPIException(
            f"{url_option} cannot be used: {message}",
            error_id="cache-redis-url-invalid",
        ) from None
    settings = _shared_cache.Settings(
        namespace=str(namespace),
        keys=() if unsigned else tuple(key.encode() for key in keys),
        retry_interval=30.0,
        exclude=(),
        where=store.location,
    )
    return _Redis(
        store, _shared_cache.SharedCache(None, settings), prefix, lock_timeout
    )


def configure() -> None:
    """Selects where `bn.ext.server_state` keeps its values, once, when the
    server starts (FR-9). Raises StreamlitAPIException for a wrong
    configuration; a Redis that cannot be reached is waited for."""
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    backend = _config.get_option("blitnoi.serverstate.backend")
    if backend == "memory":
        if not isinstance(server_state._backend, _Memory):
            server_state._use(None)
        return
    if backend != "redis":
        raise StreamlitAPIException(
            f'Invalid value for blitnoi.serverstate.backend: "{backend}". Expected '
            'one of: "memory", "redis".',
            error_id="server-state-backend-invalid",
        )
    redis = _redis_backend()
    _LOGGER.info("bn.ext.server_state keeps its values in Redis at %s.", redis.where)
    server_state._use(redis)
