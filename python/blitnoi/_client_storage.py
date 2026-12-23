# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Storage in the browser: `bn.ext.local_storage` and `bn.ext.cookies`, a
Blitnoï extension (docs/specs/speci_issue_5105.md).

Each session keeps its view of the browser's two stores: the last snapshot
the browser sent, with the operations its runs issued since applied on top,
so that a value written reads back in the same run (FR-6). A run's
operations go to the browser in one batch once it ends, on the session's
next message (FR-5), which the patched frontend applies in order:

- to `localStorage`, under this app's prefix (FR-3);
- to `document.cookie`, for the cookies a page may set itself;
- through `/_blitnoi/cookies`, whose `Set-Cookie` header sets the cookies a
  page cannot: `HttpOnly` ones, and removals, which must reach both kinds.

The browser reports back its snapshot of the app's keys, and the operations
it could not apply, which the view then leaves out (FR-8).

A batch is numbered, and a snapshot names the last batch the browser had
applied when it took it: the view is that snapshot, with the operations of
later batches applied again.
"""

from __future__ import annotations

import datetime
import hashlib
import json  # a stored value: every digit of an integer, and no NaN (see _encode)
import logging
import math
import sys
import threading
import time
from collections.abc import Iterator, Mapping, MutableMapping
from http import cookies as http_cookies
from pathlib import Path
from typing import Any

from blitnoi import _blitnoi, _json
from blitnoi._state import background_task_context, current
from blitnoi.errors import StreamlitAPIException

_LOGGER = logging.getLogger(__name__)

# Browsers drop a cookie whose name and value go over this many bytes.
MAX_COOKIE_BYTES = 4096
# The cookies the server owns: Streamlit's XSRF and `st.login` cookies, with
# their chunks, Tornado's XSRF cookie, and 6602's session cookie (FR-10).
_RESERVED_PREFIXES = ("_streamlit_",)
_RESERVED_NAMES = frozenset({"_xsrf", "blitnoi_session", "blitnoi_auth_csrf"})
# The characters RFC 6265 allows in a cookie name: a token of RFC 2616.
_SEPARATORS = frozenset('()<>@,;:\\"/[]?={} \t')
_SAME_SITE = {"strict": "Strict", "lax": "Lax", "none": "None"}


def _error(message: str, error_id: str) -> StreamlitAPIException:
    return StreamlitAPIException(message, error_id=error_id)


def _option(name: str) -> Any:
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    return _config.get_option(f"blitnoi.clientstorage.{name}")


def app_id(script_path: str, base_url_path: str) -> str:
    """The app's own ID, which names its keys in local storage (FR-3): the
    same for every server of the app, and different for two apps served
    below different paths of one origin."""
    identity = f"{base_url_path.strip('/')}\0{Path(script_path).name}"
    return hashlib.blake2b(identity.encode(), digest_size=6).hexdigest()


def prefix(script_path: str) -> str:
    """The prefix of the app's keys in local storage, as `blitnoi_ls_<id>_`."""
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    configured = str(_option("appId") or "")
    identity = configured or app_id(
        script_path, str(_config.get_option("server.baseUrlPath") or "")
    )
    return f"blitnoi_ls_{identity}_"


def configure(script_path: str) -> None:
    """Hands the server the app's prefix, and whether browsers send their
    snapshot as they connect (`blitnoi.clientstorage.preload`); at startup."""
    if not _option("enabled"):
        return
    _blitnoi.client_storage_configure(prefix(script_path), bool(_option("preload")))


def _cookies_url() -> str:
    """Where the patched frontend fetches the cookies the server sets."""
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    base = str(_config.get_option("server.baseUrlPath") or "").strip("/")
    return f"/{base}/_blitnoi/cookies" if base else "/_blitnoi/cookies"


def _now_ms() -> int:
    return int(time.time() * 1000)


def _too_deep(value: Any) -> bool:
    """Whether a parsed value nests deeper than Python's recursion limit,
    which the script could not walk. Python 3.14's `json.loads` refuses such
    a value; 3.15's parses it."""
    limit = sys.getrecursionlimit()
    stack = [(value, 1)]
    while stack:
        item, depth = stack.pop()
        if depth > limit:
            return True
        if isinstance(item, dict):
            stack.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            stack.extend((child, depth + 1) for child in item)
    return False


def _decode(raw: str, *, expired: bool = False) -> tuple[Any, int | None] | None:
    """The value and expiry, in milliseconds, of a key as local storage
    holds it; None for what is not Blitnoï's, or has expired, unless
    `expired`. A value from a browser is data: it is parsed as JSON, and
    nothing else (FR-10)."""
    try:
        stored = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return None
    if not isinstance(stored, dict) or "v" not in stored or _too_deep(stored):
        return None
    expires = stored.get("e")
    if expires is not None:
        if (
            isinstance(expires, bool)
            or not isinstance(expires, (int, float))
            or (isinstance(expires, float) and not math.isfinite(expires))
        ):
            return None
        if expires <= _now_ms() and not expired:
            return None
        expires = int(expires)
    return stored["v"], expires


def _apply(view: dict[str, str], operation: tuple[str, ...]) -> None:
    """Applies an operation on local storage to a view of it."""
    if operation[0] == "set":
        view[operation[1]] = operation[2]
    elif operation[0] == "del":
        view.pop(operation[1], None)
    else:
        view.clear()


class _Stores:
    """A session's view of its browser's local storage and cookies."""

    def __init__(self) -> None:
        # Parallel fragments of one run read and write at once.
        self.lock = threading.RLock()
        # The batches sent so far: the next one is numbered `sent + 1`.
        self.sent = 0
        # The keys of this app in local storage, as the browser holds them
        # (JSON, with their expiry), with this session's operations applied;
        # None until the browser sent a snapshot.
        self.local: dict[str, str] | None = None
        # Maintain the optimistic view even before the first snapshot, and
        # its byte sizes so individual writes need not scan every key.
        self._local_view: dict[str, str] = {}
        self.local_sizes: dict[str, int] = {}
        self.local_bytes = 0
        self.local_seq = -1
        # This session's operations on local storage, by batch, since the
        # snapshot: they apply again on top of a newer one.
        # Only the last operation per key matters when replaying over a
        # snapshot. A clear supersedes all preceding operations. Never drop
        # unacknowledged writes just because a run wrote many distinct keys.
        self.local_ops: dict[str | None, tuple[int, tuple[str, ...]]] = {}
        # The cookies this session wrote, None for removed, with the batch
        # that carries each; over those the browser's request carried.
        self.cookie_writes: dict[str, tuple[int, str | None]] = {}
        self.cookie_write_ids: dict[str, int] = {}
        # The operations this run issued, for its batch.
        self.pending: list[dict[str, Any]] = []
        # Whether a run read local storage without a snapshot, and whether
        # the browser was asked for one: once.
        self.snapshot_wanted = False
        self.snapshot_asked = False
        # Whether this run follows a failure the browser reported: its own
        # failures then rerun nothing, so that a run that writes what the
        # browser refuses reruns once, not forever (FR-6).
        self.quiet = False
        # What the browser reported it can use (FR-8).
        self.local_available = True
        self.cookies_available = True
        # The reasons of failures already logged: one warning each.
        self.warned: set[str] = set()
        # AppTest's simulated browser: the cookies of its request, and the
        # operations of each run, which the test reads back.
        self.test_cookies: dict[str, str] | None = None
        self.test_operations: list[dict[str, Any]] | None = None

    # The session's view.

    def queue_local(self, operation: tuple[str, ...], message: dict[str, Any]) -> None:
        """Applies an operation of this run to the view, and queues it."""
        if self.test_operations is not None:
            recorded: dict[str, Any] = {"store": "local_storage", "op": message["o"]}
            if len(operation) > 1:
                recorded["key"] = operation[1]
            if operation[0] == "set":
                decoded = _decode(operation[2])
                recorded["value"], recorded["expires"] = decoded or (None, None)
            self.test_operations.append(recorded)
        if operation[0] == "clear":
            self.local_ops.clear()
            self.local_sizes.clear()
            self.local_bytes = 0
            key = None
        else:
            key = operation[1]
            self.local_bytes -= self.local_sizes.pop(key, 0)
            if operation[0] == "set":
                size = len(key.encode()) + len(operation[2].encode())
                self.local_sizes[key] = size
                self.local_bytes += size
        self.local_ops[key] = (self.sent + 1, operation)
        _apply(self._local_view, operation)
        self.pending.append(message)

    def local_items(self) -> dict[str, str]:
        """The keys a run reads: the snapshot with the later operations, or,
        before any snapshot, the operations alone."""
        return self._local_view

    # What the browser reports.

    def receive(self, report: Mapping[str, Any]) -> None:
        applied = report.get("seq")
        applied = applied if type(applied) is int and applied >= 0 else 0
        failed = report.get("failed")
        for failure in failed if isinstance(failed, list) else []:
            if isinstance(failure, dict):
                self._failed(failure)
        available = report.get("available")
        if isinstance(available, dict):
            if isinstance(available.get("l"), bool):
                self.local_available = available["l"]
            if isinstance(available.get("c"), bool):
                self.cookies_available = available["c"]
        snapshot = report.get("local")
        if isinstance(snapshot, dict) and self.local_seq <= applied <= self.sent:
            self.local_seq = applied
            self.local = {
                key: raw
                for key, raw in snapshot.items()
                if isinstance(key, str) and isinstance(raw, str)
            }
            self.local_ops = {
                key: (batch, operation)
                for key, (batch, operation) in self.local_ops.items()
                if batch > applied
            }
            for _, operation in self.local_ops.values():
                _apply(self.local, operation)
            self._local_view = self.local
            self.local_sizes = {
                key: len(key.encode("utf-8", errors="surrogatepass"))
                + len(raw.encode("utf-8", errors="surrogatepass"))
                for key, raw in self.local.items()
            }
            self.local_bytes = sum(self.local_sizes.values())
        # Successful writes need only an acknowledgement, not another full
        # snapshot. Keep the optimistic view and release their replay state.
        if (
            report.get("ack") is True
            and self.local is not None
            and self.local_seq <= applied <= self.sent
        ):
            self.local_seq = applied
            self.local_ops = {
                key: (batch, operation)
                for key, (batch, operation) in self.local_ops.items()
                if batch > applied
            }

    def _failed(self, failure: Mapping[str, Any]) -> None:
        store, key = failure.get("s"), failure.get("k")
        reason = str(failure.get("reason") or "unknown")
        if reason not in {"quota", "blocked", "refused"}:
            reason = "unknown"
        batch = failure.get("seq")
        if store == "c" and isinstance(key, str):
            written = self.cookie_writes.get(key)
            if (
                written is not None
                and written[0] == batch
                and (
                    "i" not in failure or failure["i"] == self.cookie_write_ids.get(key)
                )
            ):
                del self.cookie_writes[key]
                self.cookie_write_ids.pop(key, None)
        if reason not in self.warned:
            self.warned.add(reason)
            # Keys are logged, values never (FR-10).
            _LOGGER.warning(
                "The browser could not apply an operation on %s %r (%s); the "
                "session no longer counts on it.",
                "the cookie" if store == "c" else "the local storage key",
                key,
                reason,
            )

    # The run's batch.

    def batch(self, session_id: str, key_prefix: str) -> dict[str, Any] | None:
        """The batch of the run that ends, if it has anything to send."""
        ask = self.local is None and self.snapshot_wanted and not self.snapshot_asked
        if not self.pending and not ask:
            return None
        self.sent += 1
        batch: dict[str, Any] = {
            "seq": self.sent,
            "session": session_id,
            "prefix": key_prefix,
            "ops": self.pending,
        }
        if ask:
            batch["snapshot"] = True
            self.snapshot_asked = True
        if self.quiet:
            batch["quiet"] = True
        self.pending = []
        return batch


# Each session's stores, by session ID. Plain dict operations, atomic on
# their own: a session ends from a finalizer, which a lock held here could
# deadlock (see `_runner._sessions_lock`).
_sessions: dict[str, _Stores] = {}
# The browsers AppTest simulates, by session ID: its local storage and the
# cookies of its request, which the session's next run starts from.
_simulated: dict[str, tuple[dict[str, str], dict[str, str]]] = {}


def used(session_id: str | None) -> bool:
    """Whether the session's runs wrote in the browser."""
    stores = _sessions.get(session_id) if session_id else None
    return stores is not None and stores.sent > 0


def forget(session_id: str) -> None:
    """Forgets an ended session."""
    _sessions.pop(session_id, None)
    _simulated.pop(session_id, None)


def _session(what: str) -> tuple[Any, _Stores]:
    """The run in progress, and its session's stores, up to date with what
    the browser reported; refuses a caller outside a session."""
    if not _option("enabled"):
        raise _error(
            "Browser storage is disabled by blitnoi.clientstorage.enabled.",
            "client-storage-disabled",
        )
    context = current()
    if (
        context is None
        or not context.session_id
        or background_task_context.get() is not None
    ):
        raise _error(
            f"{what} belongs to a session; it cannot be used from a route.",
            "client-storage-no-session",
        )
    session_id = context.session_id
    stores = _sessions.get(session_id)
    if stores is None:
        stores = _sessions.setdefault(session_id, _Stores())
    with stores.lock:
        if not context.client_storage_synced:
            context.client_storage_synced = True
            _sync(session_id, stores)
    return context, stores


def _sync(session_id: str, stores: _Stores) -> None:
    """Takes in what the browser reported since the last run, once per run,
    which keeps a run's view steady."""
    simulated = _simulated.pop(session_id, None)
    if simulated is not None:
        local, cookies = simulated
        stores.test_cookies = cookies
        stores.test_operations = []
        stores.receive({"seq": stores.sent, "local": local})
    stores.quiet = False
    for raw in _blitnoi.client_storage_take_reports(session_id):
        try:
            report = _json.loads(raw)
        except ValueError:
            continue
        if isinstance(report, dict):
            stores.receive(report)
            stores.quiet |= bool(report.get("failed")) and report.get("rerun") is True


def finish_run(context: Any) -> None:
    """Sends the operations of the run that ends, in one batch, and asks for
    the browser's snapshot if a run read local storage without one."""
    session_id = getattr(context, "session_id", None)
    if not session_id:
        return
    stores = _sessions.get(session_id)
    if stores is None:
        return
    with stores.lock:
        batch = stores.batch(session_id, prefix(context.main_script_path))
        if batch is None:
            return
    _blitnoi.client_storage_send(
        session_id,
        _json.dumps(batch),
        len(batch["ops"]),
    )


# AppTest's simulated browser.


def simulate_browser(
    session_id: str,
    local: Mapping[str, Any],
    cookies: Mapping[str, str],
    stored: Mapping[str, str],
) -> None:
    """Makes the session's next run start from the browser AppTest
    simulates: its local storage, by key, and the cookies it sends. `stored`
    is local storage as the browser holds it after the last run, whose
    values keep their expiry while the test leaves them as they are."""
    raw = {}
    for key, value in local.items():
        kept = stored.get(key)
        decoded = _decode(kept, expired=True) if kept is not None else None
        raw[str(key)] = (
            kept
            if kept is not None and decoded is not None and decoded[0] == value
            else _encode(str(key), value, None)
        )
    _simulated[session_id] = (
        raw,
        {str(name): str(value) for name, value in cookies.items()},
    )


def simulated_state(
    session_id: str,
) -> tuple[dict[str, str], dict[str, str], list[dict[str, Any]]]:
    """What the browser AppTest simulates holds once the session's run
    ended: its local storage as stored, its cookies, and the operations the
    run issued, which it forgets."""
    stores = _sessions.get(session_id)
    if stores is None:
        return {}, {}, []
    with stores.lock:
        local = {
            key: raw
            for key, raw in stores.local_items().items()
            if _decode(raw) is not None
        }
        cookies = dict(stores.test_cookies or {})
        for name, (_, value) in stores.cookie_writes.items():
            if value is None:
                cookies.pop(name, None)
            else:
                cookies[name] = value
        operations = stores.test_operations or []
        stores.test_operations = []
    return local, cookies, operations


def decoded(stored: Mapping[str, str]) -> dict[str, Any]:
    """Local storage as stored, by key, as the values a script reads."""
    values = {}
    for key, raw in stored.items():
        found = _decode(raw)
        if found is not None:
            values[key] = found[0]
    return values


# Local storage.


def _encode(key: str, value: Any, expires_in: datetime.timedelta | None) -> str:
    """A value as local storage holds it: JSON, with its expiry."""
    try:
        encoded = json.dumps(
            value, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        )
    except (TypeError, ValueError) as error:
        raise _error(
            f'bn.ext.local_storage["{key}"] must be JSON-serializable: {error}.',
            "client-storage-unserializable",
        ) from None
    if expires_in is None:
        return f'{{"v":{encoded}}}'
    expires = _now_ms() + int(expires_in.total_seconds() * 1000)
    return f'{{"v":{encoded},"e":{expires}}}'


def _check_key(key: Any) -> str:
    if not isinstance(key, str) or not key:
        raise _error(
            f"bn.ext.local_storage keys must be non-empty strings, not {key!r}.",
            "client-storage-key-invalid",
        )
    return key


class LocalStorage(MutableMapping[str, Any]):
    """`bn.ext.local_storage`: the browser's local storage, for this app, as
    a mapping of JSON values (Blitnoï extension, docs/specs/speci_issue_5105.md).

    A value written reads back in the same run, and in the session's later
    runs; the browser applies it once the run ends. Values come from the
    browser before a session's first run once any run of the app used local
    storage, or always with `blitnoi.clientstorage.preload`: until they do,
    `ready` is False and the mapping holds only what the session wrote.
    """

    def _view(self) -> _Stores:
        _, stores = _session("bn.ext.local_storage")
        with stores.lock:
            # Ask the browser for its keys at the end of the run, and have
            # later browsers send them with their first message (FR-4).
            if stores.local is None and not stores.snapshot_wanted:
                stores.snapshot_wanted = True
                _blitnoi.client_storage_mark_used()
        return stores

    @property
    def ready(self) -> bool:
        """Whether the browser's keys are in: False in a run that has only
        what the session wrote, as a session's first run can be (FR-4)."""
        stores = self._view()
        return stores.local is not None

    @property
    def available(self) -> bool:
        """False once the browser reported that it cannot use local storage,
        as a private window or a blocked third-party frame (FR-8)."""
        stores = self._view()
        return stores.local_available

    def __getitem__(self, key: str) -> Any:
        stores = self._view()
        with stores.lock:
            raw = stores.local_items().get(_check_key(key))
        decoded = _decode(raw) if raw is not None else None
        if decoded is None:
            raise KeyError(key)
        return decoded[0]

    def __contains__(self, key: object) -> bool:
        try:
            self[key]  # type: ignore[index]  # ty: ignore[invalid-argument-type]
        except KeyError:
            return False
        return True

    def get(self, key: str, default: Any = None) -> Any:  # ty: ignore[incompatible-method-override]
        try:
            return self[key]
        except KeyError:
            return default

    def __setitem__(self, key: str, value: Any) -> None:
        self.set(key, value)

    def set(
        self, key: str, value: Any, *, expires_in: datetime.timedelta | None = None
    ) -> None:
        """Writes `value`, as JSON; with `expires_in`, it reads as absent,
        and the browser drops it, once that long has passed."""
        key = _check_key(key)
        if expires_in is not None and not isinstance(expires_in, datetime.timedelta):
            raise _error(
                "expires_in must be a datetime.timedelta or None, not "
                f"{type(expires_in).__name__}.",
                "client-storage-expiry-invalid",
            )
        raw = _encode(key, value, expires_in)
        stores = self._view()
        size = len(raw.encode())
        max_value = int(_option("maxValueBytes"))
        if size > max_value:
            raise _error(
                f'bn.ext.local_storage["{key}"] is {size} bytes, over '
                f"blitnoi.clientstorage.maxValueBytes ({max_value}).",
                "client-storage-too-large",
            )
        with stores.lock:
            total = (
                size
                + len(key.encode())
                + stores.local_bytes
                - stores.local_sizes.get(key, 0)
            )
            max_total = int(_option("maxTotalBytes"))
            if total > max_total:
                raise _error(
                    f'bn.ext.local_storage["{key}"] would bring the app\'s '
                    f"local storage to {total} bytes, over "
                    f"blitnoi.clientstorage.maxTotalBytes ({max_total}).",
                    "client-storage-too-large",
                )
            stores.queue_local(
                ("set", key, raw), {"s": "l", "o": "set", "k": key, "v": raw}
            )

    def __delitem__(self, key: str) -> None:
        if key not in self:
            raise KeyError(key)
        self.delete(key)

    def delete(self, key: str) -> None:
        """Removes `key`, if the browser has it."""
        key = _check_key(key)
        stores = self._view()
        with stores.lock:
            stores.queue_local(("del", key), {"s": "l", "o": "del", "k": key})

    def clear(self) -> None:
        """Removes every key of this app, and leaves the other apps' alone."""
        stores = self._view()
        with stores.lock:
            stores.queue_local(("clear",), {"s": "l", "o": "clear"})

    def _keys(self) -> list[str]:
        stores = self._view()
        with stores.lock:
            return [
                key
                for key, raw in stores.local_items().items()
                if _decode(raw) is not None
            ]

    def __iter__(self) -> Iterator[str]:
        return iter(self._keys())

    def __len__(self) -> int:
        return len(self._keys())

    def to_dict(self) -> dict[str, Any]:
        stores = self._view()
        with stores.lock:
            return decoded(stores.local_items())

    def __repr__(self) -> str:
        try:
            return f"LocalStorage({self.to_dict()!r})"
        except StreamlitAPIException:
            return "LocalStorage(<no session>)"


# Cookies.


def _check_cookie_name(name: Any) -> str:
    if (
        not isinstance(name, str)
        or not name
        or any(c in _SEPARATORS or ord(c) < 33 or ord(c) > 126 for c in name)
    ):
        raise _error(
            f'A cookie name cannot contain "=", ";" or whitespace: "{name}".',
            "client-storage-cookie-name",
        )
    if name in _RESERVED_NAMES or name.startswith(_RESERVED_PREFIXES):
        raise _error(
            f'The cookie "{name}" is reserved by the server.',
            "client-storage-cookie-reserved",
        )
    return name


def _http_date(when: datetime.datetime) -> str:
    if when.tzinfo is None:
        when = when.astimezone()
    return when.astimezone(datetime.UTC).strftime("%a, %d %b %Y %H:%M:%S GMT")


def _set_cookie(  # noqa: PLR0913
    name: str,
    coded: str,
    *,
    max_age: int | None,
    expires: datetime.datetime | None,
    path: str | None,
    domain: str | None,
    secure: bool,
    httponly: bool,
    samesite: str,
) -> str:
    """A `Set-Cookie` value, which `document.cookie` also takes but for
    `HttpOnly`."""
    parts = [f"{name}={coded}"]
    if path:
        parts.append(f"Path={path}")
    if domain:
        parts.append(f"Domain={domain}")
    if max_age is not None:
        parts.append(f"Max-Age={max_age}")
    if expires is not None:
        parts.append(f"Expires={_http_date(expires)}")
    if secure:
        parts.append("Secure")
    if httponly:
        parts.append("HttpOnly")
    parts.append(f"SameSite={samesite}")
    return "; ".join(parts)


def _check_attribute(name: str, value: str | None) -> str | None:
    if value is not None and (
        not isinstance(value, str) or any(c in value for c in ";\r\n")
    ):
        raise _error(
            f'A cookie\'s {name} cannot contain ";" or a line break: {value!r}.',
            "client-storage-cookie-invalid",
        )
    return value


class Cookies(MutableMapping[str, str]):
    """`bn.ext.cookies`: the browser's cookies, as a mapping of strings
    (Blitnoï extension, docs/specs/speci_issue_5105.md).

    Reading gives what `st.context.cookies` gives, with this session's
    writes over it. `set()` with `httponly=True` sets a cookie that no
    script in the page can read, the one place for a token.
    """

    def _session(self) -> tuple[Any, _Stores]:
        return _session("bn.ext.cookies")

    def _view(self) -> dict[str, str]:
        context, stores = self._session()
        with stores.lock:
            if stores.test_cookies is not None:
                view = dict(stores.test_cookies)
            else:
                from blitnoi._context import ContextProxy  # noqa: PLC0415

                view = ContextProxy().cookies.to_dict()
            for name, (_, value) in stores.cookie_writes.items():
                if value is None:
                    view.pop(name, None)
                else:
                    view[name] = value
        del context
        return view

    @property
    def available(self) -> bool:
        """False once the browser reported that it refuses cookies (FR-8)."""
        _, stores = self._session()
        return stores.cookies_available

    def __getitem__(self, name: str) -> str:
        return self._view()[name]

    def __iter__(self) -> Iterator[str]:
        return iter(self._view())

    def __len__(self) -> int:
        return len(self._view())

    def __setitem__(self, name: str, value: str) -> None:
        self.set(name, value)

    def set(  # noqa: PLR0913
        self,
        name: str,
        value: str,
        *,
        max_age: int | datetime.timedelta | None = None,
        expires: datetime.datetime | None = None,
        path: str = "/",
        domain: str | None = None,
        secure: bool | None = None,
        httponly: bool = False,
        samesite: str | None = None,
    ) -> None:
        """Sets the cookie `name` to `value`, a string, with the attributes
        given; `secure` and `samesite` default to
        `blitnoi.clientstorage.cookieSecure` and `cookieSameSite`."""
        name = _check_cookie_name(name)
        if not isinstance(value, str):
            raise _error(
                f'The cookie "{name}" takes a string, not {type(value).__name__}; '
                "json.dumps() makes one of other values.",
                "client-storage-cookie-invalid",
            )
        if isinstance(max_age, datetime.timedelta):
            max_age = int(max_age.total_seconds())
        if max_age is not None and (
            isinstance(max_age, bool) or not isinstance(max_age, int)
        ):
            raise _error(
                "max_age must be a number of seconds or a timedelta, not "
                f"{type(max_age).__name__}.",
                "client-storage-cookie-invalid",
            )
        if expires is not None and not isinstance(expires, datetime.datetime):
            raise _error(
                f"expires must be a datetime, not {type(expires).__name__}.",
                "client-storage-cookie-invalid",
            )
        path = _check_attribute("path", path) or "/"
        domain = _check_attribute("domain", domain)
        secure = bool(_option("cookieSecure")) if secure is None else bool(secure)
        same_site_name = str(
            _option("cookieSameSite") if samesite is None else samesite
        ).lower()
        same_site = _SAME_SITE.get(same_site_name)
        if same_site is None:
            raise _error(
                f'samesite must be "strict", "lax" or "none", not {samesite!r}.',
                "client-storage-cookie-invalid",
            )
        if same_site == "None" and not secure:
            raise _error(
                'samesite="none" requires secure=True.',
                "client-storage-cookie-invalid",
            )
        coded = http_cookies._quote(value)  # noqa: SLF001
        size = len(name.encode()) + len(coded.encode())
        if size > MAX_COOKIE_BYTES:
            raise _error(
                f'The cookie "{name}" is {size} bytes; browsers drop cookies '
                f"over {MAX_COOKIE_BYTES}.",
                "client-storage-cookie-too-large",
            )
        header = _set_cookie(
            name,
            coded,
            max_age=max_age,
            expires=expires,
            path=path,
            domain=domain,
            secure=secure,
            httponly=httponly,
            samesite=same_site,
        )
        gone = (
            max_age <= 0
            if max_age is not None
            else expires is not None and expires.astimezone().timestamp() <= time.time()
        )
        self._queue(name, None if gone else value, header, via_server=httponly)

    def delete(self, name: str, *, path: str = "/", domain: str | None = None) -> None:
        """Removes the cookie `name`, set with this `path` and `domain`, whether
        or not it is `HttpOnly`."""
        name = _check_cookie_name(name)
        path = _check_attribute("path", path) or "/"
        domain = _check_attribute("domain", domain)
        header = _set_cookie(
            name,
            '""',
            max_age=0,
            expires=datetime.datetime(1970, 1, 1, tzinfo=datetime.UTC),
            path=path,
            domain=domain,
            secure=False,
            httponly=False,
            samesite="Lax",
        )
        # A page cannot overwrite an `HttpOnly` cookie: the server removes it.
        self._queue(name, None, header, via_server=True)

    def __delitem__(self, name: str) -> None:
        if name not in self._view():
            raise KeyError(name)
        self.delete(name)

    def _queue(
        self, name: str, value: str | None, header: str, *, via_server: bool
    ) -> None:
        context, stores = self._session()
        with stores.lock:
            batch = stores.sent + 1
            if via_server:
                token = _blitnoi.client_storage_grant(context.session_id, header)
                message: dict[str, Any] = {
                    "s": "c",
                    "o": "http",
                    "k": name,
                    "url": _cookies_url(),
                    "t": token,
                }
            else:
                message = {"s": "c", "o": "set", "k": name, "c": header}
            message["i"] = len(stores.pending)  # ty: ignore[invalid-assignment]
            stores.cookie_write_ids[name] = len(stores.pending)
            stores.cookie_writes[name] = (batch, value)
            stores.pending.append(message)
            if stores.test_operations is not None:
                stores.test_operations.append(
                    {
                        "store": "cookies",
                        "op": "set" if value is not None else "del",
                        "key": name,
                        "value": value,
                        "header": header,
                    }
                )

    def to_dict(self) -> dict[str, str]:
        return self._view()

    def __repr__(self) -> str:
        try:
            return f"Cookies({self._view()!r})"
        except StreamlitAPIException:
            return "Cookies(<no session>)"


local_storage = LocalStorage()
cookies = Cookies()
