# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Durable sessions (docs/specs/speci_issue_6602.md): a session that outlives
its browser, a reload of the page, and a restart of the process.

The server parks a session whose browser went away for
`blitnoi.sessions.disconnectedTtl`. With `blitnoi.sessions.backend = "store"`,
it writes the session, after `evictAfter`, as a checkpoint of the session
protocol (`_session_checkpoints`), and drops it from memory; a browser that
comes back with the session's ID, ticket and tab has it rebuilt before its
first run, in this process, in another replica, or after a restart. This
module holds the store, the signed entries and what of a session's state
travels.

An entry is signed as 5849 signs cache entries, and checked before anything
in it is unpickled. With the defaults, nothing here runs.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import hmac
import logging
import math
import os
import pickle
import random
import struct
import threading
import time
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from blitnoi import _blitnoi, _json, _observability
from blitnoi.errors import StreamlitAPIException

_LOGGER = logging.getLogger(__name__)

# The envelope's format: another version makes older entries unreadable,
# which starts a new session (FR-9).
FORMAT_VERSION = 1
# An entry: its magic, its signature, when it was written and when it
# expires, in seconds since the epoch, its flags, the length of its JSON
# header; then the header, which says whose it is before anything is
# unpickled, and the pickled state.
_HEADER = struct.Struct(">4s32sddBI")
_MAGIC = b"bns" + bytes([FORMAT_VERSION])
_NO_SIGNATURE = bytes(32)
_COMPRESSED = 1
# A state compressed when it is larger than this, in bytes, and when that
# saves a tenth of it: "if it is worth it" (FR-3).
_COMPRESS_ABOVE = 4096
_BACKENDS = ("memory", "store")
_REDIS_SCHEMES = ("redis", "rediss", "unix")
_OBJECT_SCHEMES = ("s3", "file", "memory")
# Where earlier versions wrote a session's state, under the namespace's
# prefix, and the claims an object store kept of them: no longer written,
# their leftovers expire, and an object store's sweep deletes them.
_SESSION = "session"
_CLAIM = "session-claim"
# The kinds whose entries are written again under the same key: a session's
# entry of an earlier version, a checkpoint head.
_REWRITTEN = frozenset({_SESSION, "session-v1-head"})
_CLAIM_TTL = 600.0


def _error(message: str, error_id: str) -> StreamlitAPIException:
    return StreamlitAPIException(message, error_id=error_id)


@dataclasses.dataclass(frozen=True)
class Settings:
    """The checked `blitnoi.sessions.*` options."""

    ttl: float = 120.0
    backend: str = "memory"
    evict_after: float = 0.0
    max_state_bytes: int = 32 * 1024 * 1024
    strict: bool = False
    namespace: str = ""
    # The keys that verify entries, the first signing them; none when
    # entries are not signed.
    keys: tuple[bytes, ...] = ()


# What `configure` set when the server started: the defaults until then,
# which are Streamlit's behavior (C-1).
_settings = Settings()
_store: _Store | None = None
# The main script, whose state the sessions hold, and what identifies the
# version of the app that wrote an entry (FR-9).
_script_path = ""
_fingerprint = ""
_lock = threading.Lock()
# How often the store is swept, in seconds: what expired waits that long at
# most before it is deleted. Each publication of a checkpoint leaves the
# previous one to expire, so a store swept at start only would grow (Q6).
SWEEP_INTERVAL = 600.0
# Stops the sweeps of the store `configure` opened before.
_sweeping: threading.Event | None = None
# The sessions resumed from the store whose first run has not started yet.
_pending: dict[str, _Resumed] = {}
# The new sessions that replace one their browser named, gone since, whose
# first run has not started yet (docs/specs/speci_issue_1628.md, FR-1).
_expired: set[str] = set()
# The keys whose values could not travel, warned about once each (FR-4).
_warned: set[tuple[str, str]] = set()
# How long after an eviction the memory it freed goes back to the system,
# once for a burst of them.
_RELEASE_DELAY = 1.0
_release_timer: threading.Timer | None = None


@dataclasses.dataclass
class _Resumed:
    """A session resumed from the store, before its first run."""

    # The query string it had, which a browser that sends none gets back.
    query_string: str
    # Whether it came from the store: only then do on_resume callbacks run.
    from_store: bool = True


# Configuration (FR-11, FR-12).


def configure(script_path: str) -> tuple[float, tuple[bool, float] | None]:
    """Checks the `blitnoi.sessions.*` options when the server starts, and
    opens the store they name; raises StreamlitAPIException for a wrong
    configuration. Returns how long a session waits for its browser, in
    seconds, and what the server does of durable sessions: whether parked
    sessions go to the store, and after how long; None when nothing differs
    from Streamlit."""
    global _settings, _store, _script_path, _fingerprint, _sweeping  # noqa: PLW0603
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    ttl = _ttl()
    backend = _config.get_option("blitnoi.sessions.backend")
    if backend not in _BACKENDS:
        raise _error(
            f'Invalid value for blitnoi.sessions.backend: "{backend}". Expected '
            'one of: "memory", "store".',
            "session-backend-invalid",
        )
    evict_after = _duration("blitnoi.sessions.evictAfter")
    max_state_bytes = _config.get_option("blitnoi.sessions.maxStateBytes")
    if (
        isinstance(max_state_bytes, bool)
        or not isinstance(max_state_bytes, int)
        or max_state_bytes <= 0
    ):
        raise _error(
            "blitnoi.sessions.maxStateBytes must be a positive number of bytes, "
            f"not {max_state_bytes!r}.",
            "session-max-state-bytes-invalid",
        )
    settings = Settings(
        ttl=ttl,
        backend=backend,
        evict_after=evict_after,
        max_state_bytes=max_state_bytes,
        strict=bool(_config.get_option("blitnoi.sessions.strict")),
    )
    store = None
    if backend == "store":
        store, namespace, keys = _open_store()
        settings = dataclasses.replace(settings, namespace=namespace, keys=keys)
        _LOGGER.info(
            'Sessions whose browser went away go to %s, in namespace "%s", after %g s.',
            store.where,
            namespace,
            evict_after,
        )
    with _lock:
        _settings = settings
        _store = store
        _script_path = script_path
        _fingerprint = _app_fingerprint(script_path)
        if _sweeping is not None:
            _sweeping.set()
        _sweeping = threading.Event() if store is not None else None
        stop = _sweeping
    if store is not None and stop is not None:
        store.check()
        # Entries that no process will resume, in a store that does not
        # expire them itself (Q6): at start, then every `SWEEP_INTERVAL`.
        threading.Thread(
            target=_sweep_until,
            args=(store, stop),
            name="blitnoi-session-sweep",
            daemon=True,
        ).start()
    return ttl, (True, evict_after) if backend == "store" else None


def _sweep_until(store: _Store, stop: threading.Event) -> None:
    """Sweeps `store` until `stop` is set. Replicas, started together,
    drift apart by a tenth of the interval at each sweep."""
    while True:
        try:
            store.sweep()
        except Exception:
            _LOGGER.exception("The session store could not be swept")
        if stop.wait(SWEEP_INTERVAL * random.uniform(0.9, 1.1)):  # noqa: S311
            return


def _ttl() -> float:
    """`blitnoi.sessions.disconnectedTtl`, else Streamlit's own
    `server.disconnectedSessionTTL` (FR-1)."""
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    key = "blitnoi.sessions.disconnectedTtl"
    if not _config.is_manually_set(key) and _config.is_manually_set(
        "server.disconnectedSessionTTL"
    ):
        key = "server.disconnectedSessionTTL"
    value = _config.get_option(key)
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise _error(
            f"{key} must be zero or positive.",
            "session-ttl-invalid",
        )
    return float(value)


def _duration(key: str) -> float:
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    value = _config.get_option(key)
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise _error(
            f"{key} must be 0 or a positive number of seconds, not {value!r}.",
            "session-duration-invalid",
        )
    return float(value)


def _option(name: str, cache_name: str) -> tuple[Any, str]:
    """The `blitnoi.sessions` option, else the cache's, and which one gave it."""
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    own = f"blitnoi.sessions.{name}"
    value = _config.get_option(own)
    if value:
        return value, own
    cache = f"blitnoi.cache.{cache_name}"
    return _config.get_option(cache), cache


def _open_store() -> tuple[_Store, str, tuple[bytes, ...]]:
    """The store `blitnoi.sessions.storeUrl` names, else the cache's, with the
    namespace and the signing keys, checked as 5849 FR-23 checks the
    cache's."""
    from blitnoi import _config, _shared_cache  # noqa: PLC0415 (import cycle)

    url = str(_config.get_option("blitnoi.sessions.storeUrl") or "")
    url_option = "blitnoi.sessions.storeUrl"
    if not url:
        cache_backend = _config.get_option("blitnoi.cache.backend")
        if cache_backend == "redis":
            url, url_option = (
                str(_config.get_option("blitnoi.cache.redisUrl") or ""),
                "blitnoi.cache.redisUrl",
            )
        elif cache_backend == "objectstore":
            url, url_option = (
                str(_config.get_option("blitnoi.cache.objectStoreUrl") or ""),
                "blitnoi.cache.objectStoreUrl",
            )
    if not url:
        raise _error(
            'blitnoi.sessions.backend is "store" but blitnoi.sessions.storeUrl is '
            "not set, and the cache has no store to share.",
            "cache-redis-url-missing",
        )
    namespace, namespace_option = _option("namespace", "namespace")
    if not namespace:
        raise _error(
            "blitnoi.sessions.namespace must be set, or blitnoi.cache.namespace, "
            "when sessions go to a store: it keeps apart the apps that use the "
            "same store.",
            "cache-namespace-missing",
        )
    namespace = str(namespace)
    if not _shared_cache._NAMESPACE.fullmatch(namespace):
        raise _error(
            f'{namespace_option} may only contain letters, digits, ".", "_" and '
            '"-", up to 64 characters.',
            "cache-namespace-invalid",
        )
    raw, key_option = _option("signingKey", "signingKey")
    unsigned = bool(_config.get_option("blitnoi.cache.allowUnsignedEntries"))
    keys = tuple(key.strip() for key in str(raw or "").split(",") if key.strip())
    if not keys and not unsigned:
        raise _error(
            "blitnoi.sessions.signingKey must be set, or blitnoi.cache.signingKey, "
            "when sessions go to a store, so that Blitnoï only unpickles states "
            "it wrote. Set it to a random string of at least 32 characters.",
            "cache-signing-key-missing",
        )
    if any(len(key) < _shared_cache._MIN_KEY_LENGTH for key in keys):
        raise _error(
            f"{key_option} must be at least 32 characters long.",
            "cache-signing-key-too-short",
        )
    timeout = _shared_cache._check_duration(
        "blitnoi.cache.timeout", _config.get_option("blitnoi.cache.timeout")
    )
    scheme = url.partition("://")[0].lower() if "://" in url else ""
    if scheme in _REDIS_SCHEMES:
        store: _Store = _RedisStore(url, url_option, namespace, timeout)
    elif scheme in _OBJECT_SCHEMES:
        store = _ObjectStore(url, url_option, namespace)
    else:
        raise _error(
            f"{url_option} must start with redis://, rediss://, unix://, s3://, "
            f'file:// or memory://, not "{scheme}".',
            "cache-redis-url-invalid",
        )
    return store, namespace, () if unsigned else tuple(k.encode() for k in keys)


def _app_fingerprint(script_path: str) -> str:
    """What changes when the app is redeployed changed: its script's path
    and source, and Blitnoï's version (FR-9)."""
    from blitnoi import __version__  # noqa: PLC0415 (import cycle)

    digest = hashlib.sha256()
    digest.update(os.path.abspath(script_path).encode())
    digest.update(b"\0")
    with contextlib.suppress(OSError):
        digest.update(Path(script_path).read_bytes())
    digest.update(b"\0")
    digest.update(str(__version__).encode())
    return digest.hexdigest()


def settings() -> Settings:
    return _settings


# Stores.


class _Store:
    """Where parked sessions go: values by key, which expire after their
    time to live."""

    where = ""

    def get(self, key: str) -> bytes | None:
        raise NotImplementedError

    def get_bounded(self, key: str, max_bytes: int) -> bytes | None:
        raise NotImplementedError

    def set(self, key: str, value: bytes, ttl: float) -> None:
        raise NotImplementedError

    def delete(self, key: str) -> None:
        raise NotImplementedError

    def compare_exchange(
        self, key: str, expected: bytes | None, value: bytes, ttl: float
    ) -> bool:
        """Replace precisely the observed head; never emulate this with get/set."""
        raise NotImplementedError

    def claim(self, key: str, value: bytes) -> bool:
        """Deletes the entry at `key` if it still is `value`; tells whether
        it did. Of the replicas that read the same entry, one alone gets
        True, and so resumes the session."""
        raise NotImplementedError

    def check(self) -> None:
        """Logs, rather than raises, a store that cannot be reached: the
        server starts all the same, and keeps sessions in memory."""

    def sweep(self) -> None:
        """Deletes the entries that expired, in a store that does not expire
        them itself (Q6)."""


class _RedisStore(_Store):
    """Redis, which expires each key with its time to live, at
    `blitnoi:<namespace>:session:<id>` (FR-3)."""

    def __init__(self, url: str, option: str, namespace: str, timeout: float) -> None:
        from blitnoi import _config  # noqa: PLC0415 (import cycle)

        ca_file = str(_config.get_option("blitnoi.cache.redisCaFile") or "") or None
        ca_pem = None
        if ca_file:
            try:
                ca_pem = Path(ca_file).read_bytes()
            except OSError as error:
                raise _error(
                    f'Cannot read blitnoi.cache.redisCaFile "{ca_file}": '
                    f"{error.strerror or error}.",
                    "cache-redis-ca-file-invalid",
                ) from None
        try:
            self._store = _blitnoi.RedisStateStore(
                url, f"blitnoi:{namespace}", timeout, ca_pem
            )
        except ValueError as error:
            message = error.args[1] if len(error.args) == 2 else str(error)  # noqa: PLR2004
            raise _error(
                f"{option} cannot be used: {message}", "cache-redis-url-invalid"
            ) from None
        self.where = f"Redis at {self._store.location}"

    def get(self, key: str) -> bytes | None:
        return self._store.get(key)

    def get_bounded(self, key: str, max_bytes: int) -> bytes | None:
        return self._store.get_bounded(key, max_bytes)

    def set(self, key: str, value: bytes, ttl: float) -> None:
        self._store.set(key, value, max(1, math.ceil(ttl * 1000)), "")

    def delete(self, key: str) -> None:
        self._store.delete(key, "")

    def compare_exchange(
        self, key: str, expected: bytes | None, value: bytes, ttl: float
    ) -> bool:
        return self._store.compare_exchange(
            key, expected, value, max(1, math.ceil(ttl * 1000))
        )

    def claim(self, key: str, value: bytes) -> bool:
        return self._store.claim(key, value)

    def check(self) -> None:
        try:
            self._store.ping()
        except Exception as error:  # noqa: BLE001 (the server starts)
            _LOGGER.error(  # noqa: TRY400 (the error in one line, no traceback)
                "The session store, %s, is unavailable at startup (%s: %s). "
                "Sessions stay in memory until it answers.",
                self.where,
                type(error).__name__,
                error,
            )


class _ObjectStore(_Store):
    """A bucket, a directory or a store in memory (B4), each entry an object
    at `<prefix>/blitnoi/<namespace>/session/<id>`, whose expiry the entry
    carries (Q6)."""

    def __init__(self, url: str, option: str, namespace: str) -> None:
        try:
            client = _blitnoi.StorageClient(url)
        except (ValueError, OSError) as error:
            raise _error(
                f"{option} cannot be used: {error}", "cache-object-store-url-invalid"
            ) from None
        self._client = client.join(f"blitnoi/{namespace}/")
        self.where = f"the object store at {client.url}"

    @staticmethod
    def _path(key: str) -> str:
        kind, _, name = key.partition(":")
        return f"{kind}/{name}"

    def get(self, key: str) -> bytes | None:
        try:
            return bytes(self._client.read(self._path(key)))
        except FileNotFoundError:
            return None

    def get_bounded(self, key: str, max_bytes: int) -> bytes | None:
        try:
            # One read, a byte past the budget, and no size asked first: an
            # entry replaced between the two would be cut to the size of the
            # one before, and its signature refused.
            value = bytes(self._client.read_start(self._path(key), max_bytes + 1))
        except FileNotFoundError:
            return None
        if len(value) > max_bytes:
            raise ValueError("state value exceeds read budget")
        return value

    def set(self, key: str, value: bytes, ttl: float) -> None:
        # Ordered with the sweep's conditional delete: a renewed entry is
        # never deleted for the expired one the sweep read.
        self._client.replace_fenced(self._path(key), value)

    def delete(self, key: str) -> None:
        with contextlib.suppress(FileNotFoundError):
            self._client.delete(self._path(key))

    def compare_exchange(
        self, key: str, expected: bytes | None, value: bytes, ttl: float
    ) -> bool:
        return self._client.compare_exchange(self._path(key), expected, value)

    def claim(self, key: str, value: bytes) -> bool:
        # A bucket deletes without telling whether the object was there:
        # the claim is a second object, named after the entry's bytes, which
        # one replica alone creates. Each entry a session is stored as has
        # its own claim, which a later entry of the session does not meet.
        name = hashlib.sha256(value).hexdigest()
        claim_key = f"{_CLAIM}:{name}"
        # The claim lasts as long as the entry, which may outlive it if
        # deleting it fails.
        expires_at = _expiry_of(value)
        ttl = max(_CLAIM_TTL, (expires_at or 0.0) - time.time())
        try:
            self._client.write(
                self._path(claim_key),
                _seal(claim_key, {}, b"", ttl),
                "application/octet-stream",
                if_not_exists=True,
            )
        except FileExistsError:
            return False
        # The entry is this connection's once claimed: deleting it is only
        # cleanup, which the sweep does when it expires. Failing here would
        # leave a claim that no later attempt gets past.
        try:
            self.delete(key)
        except Exception as error:  # noqa: BLE001
            _LOGGER.warning(
                "A claimed session entry could not be deleted from %s (%s: %s); "
                "it expires in the store.",
                self.where,
                type(error).__name__,
                error,
            )
        return True

    def check(self) -> None:
        try:
            self._client.list(f"{_SESSION}/")
        except FileNotFoundError:
            pass
        except Exception as error:  # noqa: BLE001 (the server starts)
            _LOGGER.error(  # noqa: TRY400 (the error in one line, no traceback)
                "The session store, %s, is unavailable at startup (%s: %s). "
                "Sessions stay in memory until it answers.",
                self.where,
                type(error).__name__,
                error,
            )

    def sweep(self) -> None:
        now = time.time()
        swept = 0
        for kind in (_SESSION, _CLAIM, "session-v1-data", "session-v1-head"):
            try:
                paths = self._client.list(f"{kind}/")
            except Exception:  # noqa: BLE001, S112 (nothing to sweep)
                continue
            for path in paths:
                try:
                    # Sweeping needs only the expiry header, not the potentially
                    # large compressed Python/page payload. Entries written
                    # again under the same key must be read completely for
                    # the conditional delete below.
                    size = self._client.stat(path)[0]
                    limit = 8192 if kind.startswith("session-v1-") else size
                    envelope = bytes(self._client.read_range(path, 0, min(size, limit)))
                    if kind == "session-v1-head" and size > limit:
                        continue
                except Exception:  # noqa: BLE001, S112 (gone meanwhile)
                    continue
                expires_at = _expiry_of(envelope)
                if expires_at is None or expires_at <= now:
                    try:
                        if kind in _REWRITTEN:
                            if not self._client.compare_delete(path, envelope):
                                continue
                        else:
                            self._client.delete(path)
                        swept += 1
                    except Exception:  # noqa: BLE001, S112
                        continue
        if swept:
            _LOGGER.info("Deleted %d expired entries from the session store.", swept)


# Entries (FR-3, FR-10).


def _signature(key: bytes, full_key: str, signed: bytes | memoryview) -> bytes:
    mac = hmac.new(key, b"%d\x00" % FORMAT_VERSION, hashlib.sha256)
    mac.update(full_key.encode())
    mac.update(b"\x00")
    mac.update(signed)
    return mac.digest()


def _seal(full_key: str, header: dict[str, Any], payload: bytes, ttl: float) -> bytes:
    """An entry, signed over its format, key, times, flags, header and
    bytes, as 5849 FR-19 signs a cache entry."""
    flags = 0
    if len(payload) > _COMPRESS_ABOVE:
        compressed = zlib.compress(payload, 6)
        if len(compressed) < len(payload) * 0.9:
            payload, flags = compressed, _COMPRESSED
    written_at = time.time()
    meta = _json.dumps(header).encode()
    fields = _HEADER.pack(
        _MAGIC, _NO_SIGNATURE, written_at, written_at + ttl, flags, len(meta)
    )
    signed = fields[36:] + meta + payload
    signature = _NO_SIGNATURE
    if _settings.keys:
        signature = _signature(_settings.keys[0], full_key, signed)
    return _MAGIC + signature + signed


class _Rejected(Exception):
    """An entry whose signature does not match, or that cannot be decoded."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _expiry_of(envelope: bytes) -> float | None:
    if len(envelope) < _HEADER.size or envelope[:4] != _MAGIC:
        return None
    expires_at: float = _HEADER.unpack_from(envelope)[3]
    return expires_at


def _same_viewer(saved: Any, viewer: dict[str, Any]) -> bool:
    """Match managed accounts as Rust's `script::same_viewer` does.

    A managed sign-in may change its name, roles or sign-in token while
    keeping its provider and subject. Other identities must match in full.
    """
    # `_sign_in` is the managed sign-in marker in Python and Rust; a viewer
    # a gateway signed is an account too (Blitnoï extension,
    # docs/specs/gateway_contract.md, FR-4). Plain OIDC or trusted-header
    # identities keep their existing full comparison.
    if _is_account(saved) and _is_account(viewer):
        return (saved["provider"], saved["sub"]) == (
            viewer["provider"],
            viewer["sub"],
        )
    return bool(saved == viewer)


def _is_account(identity: Any) -> bool:
    """Whether an identity is an account, which `provider` and `sub` name,
    as Rust's `script::is_account` says."""
    return (
        isinstance(identity, dict)
        and "provider" in identity
        and "sub" in identity
        and ("_sign_in" in identity or identity["provider"] == "gateway")
    )


def _open(
    full_key: str, envelope: bytes, *, viewer: dict[str, Any] | None = None
) -> tuple[dict[str, Any], bytes] | None:
    """The header and the bytes of an entry, verified; None for one that
    expired. `_Rejected` for one whose signature does not match, which is
    never unpickled (FR-10), or of another format."""
    if len(envelope) < _HEADER.size or envelope[:4] != _MAGIC:
        raise _Rejected("invalid")
    _, signature, written_at, expires_at, flags, meta_length = _HEADER.unpack_from(
        envelope
    )
    signed = memoryview(envelope)[36:]
    if _settings.keys and not any(
        hmac.compare_digest(_signature(key, full_key, signed), signature)
        for key in _settings.keys
    ):
        raise _Rejected("signature")
    if (
        not math.isfinite(written_at)
        or not math.isfinite(expires_at)
        or flags & ~_COMPRESSED
        or meta_length > len(envelope) - _HEADER.size
    ):
        raise _Rejected("invalid")
    if expires_at <= time.time():
        return None
    meta = envelope[_HEADER.size : _HEADER.size + meta_length]
    payload: memoryview | bytes = memoryview(envelope)[_HEADER.size + meta_length :]
    try:
        return _verified(meta, payload, flags, viewer)
    except _Rejected:
        raise
    except Exception:  # noqa: BLE001
        raise _Rejected("invalid") from None


def _verified(
    meta: bytes,
    payload: memoryview | bytes,
    flags: int,
    viewer: dict[str, Any] | None,
) -> tuple[dict[str, Any], bytes]:
    """The header and the state of an entry whose signature matches, read
    within their limits; `_Rejected` for any other."""
    header = _json.loads(meta)
    if not isinstance(header, dict):
        raise _Rejected("invalid")
    # Refuse another viewer/version before spending memory or CPU on
    # the state, even its decompression.
    if viewer is not None:
        if not _same_viewer(header.get("user", {}), viewer):
            raise _Rejected("identity")
        if header.get("app") != _fingerprint:
            raise _Rejected("version")
    if flags & _COMPRESSED:
        # The configured limit also applies to older entries, and to
        # their uncompressed size. Never allocate an unbounded inflate.
        decoder = zlib.decompressobj()
        payload = decoder.decompress(payload, _settings.max_state_bytes + 1)
        if len(payload) > _settings.max_state_bytes:
            raise _Rejected("too_large")
        if not decoder.eof or decoder.unused_data:
            raise _Rejected("invalid")
    elif len(payload) > _settings.max_state_bytes:
        raise _Rejected("too_large")
    return header, bytes(payload)


# What travels (FR-4, FR-5).


@dataclasses.dataclass
class _Policy:
    """What `bn.ext.sessions.include()` or `exclude()` said of an app's keys."""

    mode: str | None = None
    keys: set[str] = dataclasses.field(default_factory=set)

    def travels(self, user_key: str | None) -> bool:
        # Widgets without a key are named by no key of st.session_state:
        # their values travel whatever the policy.
        if user_key is None or self.mode is None:
            return True
        if self.mode == "include":
            return user_key in self.keys
        return user_key not in self.keys


# The policy of each app, by its main script (a test runs several).
_policies: dict[str, _Policy] = {}


def policy(script_path: str) -> _Policy:
    with _lock:
        return _policies.setdefault(os.path.abspath(script_path), _Policy())


def set_policy(script_path: str, mode: str, keys: tuple[str, ...]) -> None:
    """Records `include` or `exclude`; both in one app is an error (FR-12)."""
    for key in keys:
        if not isinstance(key, str):
            raise _error(
                f"bn.ext.sessions.{mode}() takes keys of st.session_state, which "
                f"are strings, not {type(key).__name__}.",
                "session-persist-policy",
            )
    with _lock:
        found = _policies.setdefault(os.path.abspath(script_path), _Policy())
        if found.mode is not None and found.mode != mode:
            raise _error(
                "Use either sessions.include() or sessions.exclude(), not both.",
                "session-persist-policy",
            )
        found.mode = mode
        found.keys.update(keys)


def _warn_once(key: str, error: BaseException, scope: str = "") -> None:
    with _lock:
        if (scope, key) in _warned:
            return
        _warned.add((scope, key))
    _LOGGER.warning(
        'st.session_state["%s"] cannot be persisted and is left behind: %s. '
        'Exclude it with bn.ext.sessions.exclude("%s"), and rebuild it in an '
        "on_resume callback.",
        key,
        error,
        key,
    )


def _copy_of(
    state: Any,
) -> tuple[list[str], dict[str, str], dict[str, str], dict[str, Any]]:
    """The keys of a session's state, its maps and its widgets' metadata.
    A run may change the state meanwhile, as when the server stops: the
    snapshot copies it first, and starts again if it changed under it."""
    attempts = 3
    while True:
        try:
            return (
                list(state._keys()),
                dict(state._key_to_id),
                dict(state._id_to_key),
                dict(state._metadata),
            )
        except RuntimeError:
            attempts -= 1
            if not attempts:
                raise


def snapshot(state: Any, script_path: str, *, strict: bool) -> dict[str, Any]:
    """What of a session's state travels: its values by widget ID and by
    key, each pickled on its own, so that one that cannot be pickled loses
    no other; its keys and query parameters. Raises
    `session-state-unserializable` for a value that cannot be pickled when
    `strict`."""
    from blitnoi._state import (  # noqa: PLC0415 (import cycle)
        _EVENT_VALUE_TYPES,
        ID_PREFIX,
        TRIGGER_VALUE,
    )

    found = policy(script_path)
    keys, key_to_id, id_to_key, metadata = _copy_of(state)
    values: dict[str, bytes] = {}
    for key in keys:
        user_key = id_to_key.get(key) if key.startswith(ID_PREFIX) else key
        widget_id = key if key.startswith(ID_PREFIX) else key_to_id.get(key)
        widget = metadata.get(widget_id) if widget_id else None
        # Clicks and other events last one run: they do not come back.
        if widget is not None and (
            widget.value_type == TRIGGER_VALUE
            or widget.value_type in _EVENT_VALUE_TYPES
        ):
            continue
        if not found.travels(user_key):
            continue
        try:
            value = state._lookup(key)
        except KeyError:
            continue
        try:
            values[key] = pickle.dumps(value, 5)
        except Exception as error:
            shown = user_key or key
            if strict:
                raise _error(
                    f'st.session_state["{shown}"] cannot be persisted: {error}. '
                    f'Exclude it with bn.ext.sessions.exclude("{shown}").',
                    "session-state-unserializable",
                ) from error
            _warn_once(shown, error, os.path.abspath(script_path))
    params = state.query_params
    forms = (state._form_errors, state._form_summaries)
    try:
        pickle.dumps(forms, 5)
    except Exception:  # noqa: BLE001
        forms = (None, None)
    return {
        "values": values,
        "key_to_id": {k: v for k, v in key_to_id.items() if found.travels(k)},
        "id_to_key": {k: v for k, v in id_to_key.items() if found.travels(v)},
        "internal": sorted(state._internal_keys),
        "query_string": _query_string(params),
        "bound": sorted(state._query_param_bound_widget_ids),
        "forms": forms,
        "fragment_ids_last_run": state.fragment_ids_last_run,
    }


def _query_string(params: Any) -> str:
    from urllib import parse  # noqa: PLC0415

    return parse.urlencode(params._query_params, doseq=True)


def restore(state: Any, saved: dict[str, Any]) -> list[str]:
    """Puts what travelled back into `state`, made anew; returns the keys
    whose values could not be unpickled, which are left behind."""
    from blitnoi._state import ID_PREFIX  # noqa: PLC0415 (import cycle)

    state.__init__()
    lost = []
    for key, pickled in saved.get("values", {}).items():
        try:
            state._old_state[key] = pickle.loads(pickled)  # noqa: S301 (signed)
        except Exception:  # noqa: BLE001
            lost.append(key)
    state._key_to_id.update(saved.get("key_to_id", {}))
    state._id_to_key.update(saved.get("id_to_key", {}))
    state._internal_keys.update(
        key for key in saved.get("internal", ()) if key in state._old_state
    )
    state._query_param_bound_widget_ids.update(saved.get("bound", ()))
    errors, summaries = saved.get("forms", (None, None))
    state._form_errors, state._form_summaries = errors, summaries
    state.fragment_ids_last_run = saved.get("fragment_ids_last_run")
    query_string = saved.get("query_string", "")
    if query_string:
        state.query_params.populate_from_query_string(query_string)
    # A new page shows the widgets with their values only if the server
    # sends them again (FR-7).
    state._resumed_widget_ids = {
        key for key in state._old_state if key.startswith(ID_PREFIX)
    }
    return lost


# What a checkpoint installs (FR-6, FR-7).


def _state_of(session_id: str) -> tuple[Any, Any]:
    from blitnoi import _runner  # noqa: PLC0415 (import cycle)

    with _runner._sessions_lock:
        return _runner._sessions.get(session_id), _runner._pages.get(session_id)


def install_saved(session_id: str, saved: dict[str, Any], page: str) -> str:
    """Install authenticated permitted state, with an on_resume recovery run owed."""
    from blitnoi import _app, _navigation, _runner  # noqa: PLC0415 (import cycle)
    from blitnoi._state import SessionState  # noqa: PLC0415 (import cycle)

    state = SessionState()
    try:
        lost = restore(state, saved)
    except Exception:  # noqa: BLE001 (an incompatible snapshot starts a new session)
        _LOGGER.info("Session %s was not resumed: its state is invalid.", session_id)
        raise _Rejected("invalid") from None
    for key in lost:
        _warn_once(key, ValueError("its value could not be read back"))
    script_hash = hashlib.blake2b(_script_path.encode(), digest_size=16).hexdigest()
    pages = _navigation.PagesState(
        _script_path,
        script_hash,
        disable_pages_directory=_app.entrypoint_of(_script_path) is not None,
    )
    pages.current_page_script_hash = page
    with _runner._sessions_lock:
        _runner._sessions[session_id] = state
        _runner._pages[session_id] = pages
    with _lock:
        _pending[session_id] = _Resumed(query_string=saved.get("query_string", ""))
    return "" if page == script_hash else page


def _malloc_trim() -> Callable[[int], int] | None:
    """glibc's `malloc_trim`, where the process has it."""
    import ctypes  # noqa: PLC0415
    import platform  # noqa: PLC0415

    if platform.system() != "Linux" or platform.libc_ver()[0] != "glibc":
        return None
    try:
        return ctypes.CDLL(None).malloc_trim
    except (OSError, AttributeError):
        return None


def release_memory_soon() -> None:
    """Gives the system back what evicted sessions freed, once a burst of
    evictions is over: glibc keeps the memory Python frees for the process,
    and the point of evicting is that it leaves (AC-3)."""
    global _release_timer  # noqa: PLW0603
    with _lock:
        if _release_timer is not None:
            return
        _release_timer = threading.Timer(_RELEASE_DELAY, _release_memory)
        _release_timer.daemon = True
        _release_timer.start()


def _release_memory() -> None:
    global _release_timer  # noqa: PLW0603
    with _lock:
        _release_timer = None
    from blitnoi import _post_run_gc  # noqa: PLC0415

    # A session's state can hold cycles, which only a collection frees, of
    # the whole heap where the runs' collections froze it.
    _post_run_gc.collect_whole_if_frozen()
    trim = _malloc_trim()
    if trim is not None:
        trim(0)


# What a run sees (FR-5, FR-6).


def begin_run(session_id: str) -> _Resumed | None:
    """The resume of a session whose first run starts now, if it is one."""
    if not _pending:
        return None
    with _lock:
        return _pending.pop(session_id, None)


def mark_pending(session_id: str, query_string: str = "") -> None:
    """Makes the session's next run the first after a resume, as
    `AppTest.resume()` does."""
    with _lock:
        _pending[session_id] = _Resumed(query_string=query_string)


def mark_expired(session_id: str) -> None:
    """The session replaces one its browser named, which is gone: its
    first run is the first after an expiry (docs/specs/speci_issue_1628.md,
    FR-1)."""
    with _lock:
        _expired.add(session_id)


def take_expired(session_id: str) -> bool:
    """Whether the run that starts now is the first of a session that
    replaces an expired one; it is the only one to say so."""
    if not _expired:
        return False
    with _lock:
        if session_id not in _expired:
            return False
        _expired.discard(session_id)
        return True


def show_expired_notice() -> None:
    """Shows `blitnoi.sessions.expiredNotice` as a toast, at the start of
    the first run of a session that replaces an expired one; nothing when
    the option is empty, its default (docs/specs/speci_issue_1628.md,
    FR-3)."""
    from blitnoi import _config  # noqa: PLC0415 (import cycle)
    from blitnoi._delta_generator import event_dg  # noqa: PLC0415 (import cycle)

    notice = _config.get_option("blitnoi.sessions.expiredNotice")
    if notice:
        event_dg.toast(notice, duration="long")


def forget_session(session_id: str) -> None:
    from blitnoi import _session_checkpoints  # noqa: PLC0415 (import cycle)

    _session_checkpoints.forget_runtime(session_id)
    if _pending or _expired:
        with _lock:
            _pending.pop(session_id, None)
            _expired.discard(session_id)


def _callback_name(callback: Callable[[], Any]) -> str:
    return f"{getattr(callback, '__module__', '')}.{getattr(callback, '__qualname__', repr(callback))}"


def run_callbacks(
    context: Any, callback: Callable[[], Any], ran: set[str] | None = None
) -> None:
    """Runs an `on_resume` callback in the first run after a resume, once;
    with `ran`, another set, an `on_start` one in a session's first run
    (docs/specs/speci_issue_7688.md, FR-1)."""
    if ran is None:
        ran = context.resume_callbacks_ran
    name = _callback_name(callback)
    if name in ran:
        return
    ran.add(name)
    callback()


# The end of a session (docs/specs/speci_issue_7688.md, FR-3 to FR-5): the
# `on_end` functions of each app, by its main script, in the order they were
# registered, and the sessions whose end has run them, so that it runs once.
_on_end: dict[str, list[Callable[[], Any]]] = {}
_ended: set[str] = set()
# How long a session's end waits for its `on_end` functions (FR-5).
END_CALLBACK_TIMEOUT = 10.0


def _register(
    registry: dict[str, list[Callable[[], Any]]],
    script_path: str,
    callback: Callable[[], Any],
) -> None:
    with _lock:
        callbacks = registry.setdefault(os.path.abspath(script_path), [])
        name = _callback_name(callback)
        if all(_callback_name(found) != name for found in callbacks):
            callbacks.append(callback)


def register_on_end(script_path: str, callback: Callable[[], Any]) -> None:
    """Records an `on_end` function of the app, once by name (FR-3)."""
    _register(_on_end, script_path, callback)


def end_callbacks(script_path: str) -> list[Callable[[], Any]]:
    with _lock:
        return list(_on_end.get(os.path.abspath(script_path), ()))


# The guards of each app, by its main script, in the order they were
# registered, which run before the callbacks of every run
# (docs/specs/session_guard.md, FR-1).
_guards: dict[str, list[Callable[[], Any]]] = {}


def register_guard(script_path: str, callback: Callable[[], Any]) -> None:
    """Records a guard of the app, once by name (FR-1)."""
    _register(_guards, script_path, callback)


def guards(script_path: str) -> list[Callable[[], Any]]:
    if not _guards:
        return []
    with _lock:
        return list(_guards.get(os.path.abspath(script_path), ()))


def run_end_callbacks(session_id: str, reason: str) -> None:
    """Runs the app's `on_end` functions for a session that leaves the
    process, once: with `st.session_state` readable and writable, and every
    output command a no-op; each exception is logged; the end waits up to
    `END_CALLBACK_TIMEOUT` seconds (FR-3, FR-5)."""
    from blitnoi import _runner  # noqa: PLC0415 (import cycle)
    from blitnoi._state import RunContext, SessionState, set_current  # noqa: PLC0415

    with _lock:
        if session_id in _ended:
            return
        _ended.add(session_id)
    recorded = _runner.session_context(session_id)
    if recorded is None:
        return
    # The session's end in the audit log (Blitnoï extension,
    # docs/specs/gateway_contract.md, FR-19).
    from blitnoi import _audit  # noqa: PLC0415

    _audit.session_ended(session_id, recorded.user_info, reason)
    callbacks = end_callbacks(recorded.path)
    if not callbacks:
        return
    state, pages = _state_of(session_id)
    context = RunContext(
        state if state is not None else SessionState(),
        recorded.script_hash,
        session_id=session_id,
        main_script_hash=recorded.script_hash,
        main_script_path=recorded.path,
        pages=pages,
        client_headers=recorded.client_headers,
        remote_ip=recorded.remote_ip,
        context_info=recorded.context_info,
        user_info=dict(recorded.user_info),
        session_ending=reason,
    )

    def work() -> None:
        set_current(context)
        try:
            # With tracing on, the functions' span (Blitnoï extension,
            # docs/specs/speci_issue_9159.md, FR-17).
            with _observability.session_end_span(session_id, reason):
                for callback in callbacks:
                    try:
                        callback()
                    except Exception:
                        _LOGGER.exception(
                            "The on_end function %s of session %s raised.",
                            _callback_name(callback),
                            session_id,
                        )
        finally:
            set_current(None)

    # On a thread of its own, so that the end can stop waiting (FR-5).
    thread = threading.Thread(target=work, name="blitnoi-session-end", daemon=True)
    thread.start()
    thread.join(END_CALLBACK_TIMEOUT)
    if thread.is_alive():
        _LOGGER.warning(
            "The on_end functions of session %s took more than %g seconds; "
            "the session ends without waiting for them.",
            session_id,
            END_CALLBACK_TIMEOUT,
        )


def forget_ended(session_id: str) -> None:
    with _lock:
        _ended.discard(session_id)
