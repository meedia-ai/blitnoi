# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A shared store for `st.cache_data` (docs/specs/speci_issue_5849.md): the
storage manager that `st.App` or the `blitnoi.cache.*` options select,
behind an envelope that namespaces, signs and dates each entry. A failure
of the store never reaches the app: the call is a miss, or its value is not
kept, and after three failures in a row the replica uses a local cache for
`blitnoi.cache.retryInterval` seconds."""

from __future__ import annotations

import collections
import dataclasses
import fnmatch
import hashlib
import hmac
import importlib
import ipaddress
import logging
import math
import os
import re
import struct
import sys
import threading
import time
import urllib.parse
import weakref
from collections.abc import Callable
from pathlib import Path
from typing import Any

from blitnoi import _blitnoi, _observability
from blitnoi._cache_storage import (
    CacheStorage,
    CacheStorageContext,
    CacheStorageKeyNotFoundError,
    CacheStorageManager,
)
from blitnoi.errors import StreamlitAPIException

_LOGGER = logging.getLogger(__name__)

# The entry format: another version makes older entries misses (FR-8).
FORMAT_VERSION = 1
# An entry: its magic, its signature, when it was written in seconds since
# the epoch, then the pickled CachedResult.
_HEADER = struct.Struct(">4s32sd")
_MAGIC = b"bnc" + bytes([FORMAT_VERSION])
_NO_SIGNATURE = bytes(32)
_NAMESPACE = re.compile(r"[A-Za-z0-9._-]{1,64}")
_BACKENDS = ("memory", "redis", "objectstore", "custom")
_MIN_KEY_LENGTH = 32
# The failures in a row after which a replica bypasses the store.
_FAILURES_BEFORE_DEGRADED = 3
# How many reads' generations a storage keeps for the writes that follow.
_REMEMBERED_LIMIT = 10_000
# How long after a failed read the same thread's next read of the key stays
# local, in seconds: the time a miss takes to read again.
_FAILED_READ_WINDOW = 1.0


def _error(message: str, error_id: str) -> StreamlitAPIException:
    return StreamlitAPIException(message, error_id=error_id)


class _Rejected(Exception):
    """An entry whose signature does not match."""


def _is_key_not_found(error: BaseException) -> bool:
    """Whether an exception says that a key is missing, a miss rather than a
    failure, whatever module defines it."""
    return any(
        cls.__name__ == "CacheStorageKeyNotFoundError" for cls in type(error).__mro__
    )


@dataclasses.dataclass(frozen=True)
class Settings:
    """The checked `blitnoi.cache.*` options of a shared store."""

    namespace: str
    # The keys that verify entries, the first signing them; none when
    # entries are not signed.
    keys: tuple[bytes, ...]
    retry_interval: float
    exclude: tuple[str, ...]
    # How logs name the store, never with a secret.
    where: str
    # How long a replica keeps a copy of each entry it reads or writes, in
    # seconds; 0 for none (FR-13).
    local_ttl: float = 0.0


def resolve(
    manager: Any = None, *, script_path: str | None = None
) -> SharedCache | None:
    """The shared store that the `st.App` parameter, or else the options,
    select, checked when the server starts (FR-3, FR-23); None for the local
    cache, whose options are not checked."""
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    backend = _config.get_option("blitnoi.cache.backend")
    if manager is not None:
        if not callable(getattr(manager, "create", None)):
            raise _error(
                "cache_storage_manager must be an object with a create() method, "
                f"not {type(manager).__name__}.",
                "cache-storage-manager-invalid",
            )
        source = f"the cache_storage_manager of st.App ({type(manager).__name__})"
        if backend != "memory":
            source += ", not blitnoi.cache.backend"
    else:
        if backend == "memory":
            return None
        if backend not in _BACKENDS:
            raise _error(
                f'Invalid value for blitnoi.cache.backend: "{backend}". Expected '
                'one of: "memory", "redis", "objectstore", "custom".',
                "cache-backend-invalid",
            )
        if backend == "objectstore":
            manager = _object_store_from_options()
            source = f"the object store at {manager.location}"
        elif backend == "redis":
            manager = _redis_from_options()
            source = f"Redis at {manager.location}"
        else:
            path = str(_config.get_option("blitnoi.cache.storageManager") or "")
            if not path:
                raise _error(
                    'blitnoi.cache.backend is "custom" but '
                    "blitnoi.cache.storageManager is not set.",
                    "cache-storage-manager-missing",
                )
            manager = _load_manager(path, script_path)
            source = f'blitnoi.cache.storageManager "{path}"'
    # The built-in backends carry their namespace, key and location.
    own = getattr(manager, "_shared_settings", None)
    # pylint: disable-next=not-callable
    overrides = own() if callable(own) else {}
    settings = _settings(overrides.pop("where", source), **overrides)
    _LOGGER.info(
        'st.cache_data shares its entries through %s, in namespace "%s".',
        source,
        settings.namespace,
    )
    shared = SharedCache(manager, settings)
    check = getattr(manager, "_check_store", None)
    if callable(check):
        try:
            # pylint: disable-next=not-callable
            check()
        except Exception as error:  # noqa: BLE001 (FR-17: the server starts)
            shared.start_degraded(error)
    return shared


def _redis_from_options() -> RedisCacheStorageManager:
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    url = str(_config.get_option("blitnoi.cache.redisUrl") or "")
    if not url:
        raise _error(
            'blitnoi.cache.backend is "redis" but blitnoi.cache.redisUrl is not set.',
            "cache-redis-url-missing",
        )
    return RedisCacheStorageManager(
        url,
        namespace=str(_config.get_option("blitnoi.cache.namespace") or ""),
        signing_key=str(_config.get_option("blitnoi.cache.signingKey") or "") or None,
        ca_file=str(_config.get_option("blitnoi.cache.redisCaFile") or "") or None,
        timeout=_config.get_option("blitnoi.cache.timeout"),
    )


def _object_store_from_options() -> ObjectStoreCacheStorageManager:
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    url = str(_config.get_option("blitnoi.cache.objectStoreUrl") or "")
    if not url:
        raise _error(
            'blitnoi.cache.backend is "objectstore" but '
            "blitnoi.cache.objectStoreUrl is not set.",
            "cache-object-store-url-missing",
        )
    return ObjectStoreCacheStorageManager(
        url,
        namespace=str(_config.get_option("blitnoi.cache.namespace") or ""),
        signing_key=str(_config.get_option("blitnoi.cache.signingKey") or "") or None,
        timeout=_config.get_option("blitnoi.cache.timeout"),
    )


def _load_manager(path: str, script_path: str | None) -> Any:
    """The manager that `package.module:factory` returns, the script's
    folder being importable, as when the script runs."""
    module_name, _, name = path.partition(":")
    if script_path is not None:
        folder = os.path.dirname(os.path.abspath(script_path))
        if folder not in sys.path:
            sys.path.insert(0, folder)
    try:
        if not module_name or not name:
            raise ValueError('expected "package.module:factory"')  # noqa: TRY301 (the except below handles it with the others)
        manager = getattr(importlib.import_module(module_name), name)()
    except Exception as error:
        raise _error(
            f'Cannot load blitnoi.cache.storageManager "{path}": {error}.',
            "cache-storage-manager-import-failed",
        ) from error
    if not callable(getattr(manager, "create", None)):
        raise _error(
            f'blitnoi.cache.storageManager "{path}" must return an object with a '
            f"create() method, not {type(manager).__name__}.",
            "cache-storage-manager-invalid",
        )
    return manager


def _check_duration(name: str, value: Any) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise _error(
            f"{name} must be a positive number of seconds, not {value!r}.",
            "cache-duration-invalid",
        )
    return float(value)


def _settings(
    where: str, *, namespace: str | None = None, signing_key: str | None = None
) -> Settings:
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    if namespace is None:
        namespace = _config.get_option("blitnoi.cache.namespace")
    if not namespace:
        raise _error(
            "blitnoi.cache.namespace must be set when the cache is shared: it "
            "keeps apart the apps that use the same store.",
            "cache-namespace-missing",
        )
    if not isinstance(namespace, str) or not _NAMESPACE.fullmatch(namespace):
        raise _error(
            'blitnoi.cache.namespace may only contain letters, digits, ".", "_" '
            'and "-", up to 64 characters.',
            "cache-namespace-invalid",
        )
    unsigned = bool(_config.get_option("blitnoi.cache.allowUnsignedEntries"))
    raw = str(
        signing_key
        if signing_key is not None
        else _config.get_option("blitnoi.cache.signingKey") or ""
    )
    keys = tuple(key.strip() for key in raw.split(",") if key.strip())
    if not keys and not unsigned:
        raise _error(
            "blitnoi.cache.signingKey must be set when the cache is shared, so "
            "that Blitnoï only unpickles entries it wrote. Set it to a random "
            "string of at least 32 characters, or set "
            "blitnoi.cache.allowUnsignedEntries to true if only trusted clients "
            "can write to the store.",
            "cache-signing-key-missing",
        )
    if any(len(key) < _MIN_KEY_LENGTH for key in keys):
        raise _error(
            "blitnoi.cache.signingKey must be at least 32 characters long.",
            "cache-signing-key-too-short",
        )
    retry = _check_duration(
        "blitnoi.cache.retryInterval", _config.get_option("blitnoi.cache.retryInterval")
    )
    exclude = tuple(str(p) for p in _config.get_option("blitnoi.cache.exclude") or ())
    local_ttl = _config.get_option("blitnoi.cache.localTtl")
    if (
        isinstance(local_ttl, bool)
        or not isinstance(local_ttl, (int, float))
        or not math.isfinite(local_ttl)
        or local_ttl < 0
    ):
        raise _error(
            "blitnoi.cache.localTtl must be 0 or a positive number of seconds, "
            f"not {local_ttl!r}.",
            "cache-duration-invalid",
        )
    return Settings(
        namespace=namespace,
        keys=() if unsigned else tuple(key.encode() for key in keys),
        retry_interval=float(retry),
        exclude=exclude,
        where=where,
        local_ttl=float(local_ttl),
    )


class SharedCache:
    """A store that the replicas of an app share, and how this replica fares
    with it: after three failures in a row it bypasses the store for the
    retry interval, then one operation probes it, once the clears made
    meanwhile are applied (FR-17)."""

    def __init__(self, manager: Any, settings: Settings) -> None:
        self.manager = manager
        self.settings = settings
        self.storages: weakref.WeakSet[SharedCacheStorage] = weakref.WeakSet()
        self._lock = threading.Lock()
        self._failures = 0
        self._degraded_until: float | None = None
        self._probing = False
        # Set while one operation applies the pending clears, which the
        # others do not wait for: they keep to this replica meanwhile.
        self._replaying = False
        # The clears the store could not take: a key of a storage, a whole
        # storage for no key, and every storage for no storage.
        self._pending: list[tuple[SharedCacheStorage | None, str | None]] = []
        self._warned_about_clears = False
        self._rejected: set[str] = set()
        # The requests to the store, by operation and result (FR-25).
        self._requests: dict[tuple[str, str], int] = {}

    def shares(self, display_name: str) -> bool:
        """Whether a global cache goes to the store: unless excluded."""
        return not any(
            fnmatch.fnmatchcase(display_name, pattern)
            for pattern in self.settings.exclude
        )

    # Metrics.

    def count(self, operation: str, result: str) -> None:
        with self._lock:
            key = (operation, result)
            self._requests[key] = self._requests.get(key, 0) + 1
        # The request's span, with tracing on (Blitnoï extension,
        # docs/specs/speci_issue_9159.md, FR-16).
        _observability.store_ended(operation, result)

    def count_failure(self, operation: str, error: BaseException) -> None:
        self.count(operation, "timeout" if isinstance(error, TimeoutError) else "error")

    def stats(self) -> tuple[list[tuple[str, str, int]], bool]:
        """The requests to the store, as `(operation, result, count)`, and
        whether the store is bypassed, for `/_stcore/metrics`."""
        with self._lock:
            requests = sorted(
                (operation, result, count)
                for (operation, result), count in self._requests.items()
            )
            return requests, self._degraded_until is not None

    # Entries.

    def _signature(
        self, key: bytes, full_key: str, written_at: bytes, pickled: bytes
    ) -> bytes:
        mac = hmac.new(key, b"%d\x00" % FORMAT_VERSION, hashlib.sha256)
        mac.update(full_key.encode())
        mac.update(b"\x00")
        mac.update(written_at)
        mac.update(pickled)
        return mac.digest()

    def seal(self, full_key: str, pickled: bytes) -> bytes:
        """An entry, signed over its format, key, time and bytes (FR-19)."""
        written_at = time.time()
        signature = _NO_SIGNATURE
        if self.settings.keys:
            stamp = struct.pack(">d", written_at)
            signature = self._signature(self.settings.keys[0], full_key, stamp, pickled)
        return _HEADER.pack(_MAGIC, signature, written_at) + pickled

    def open(
        self, full_key: str, envelope: Any, display_name: str
    ) -> tuple[bytes, float] | None:
        """The pickled bytes of an entry and its age in seconds; None for an
        entry of another format. An entry whose signature does not match is
        never unpickled: `_Rejected`."""
        if not isinstance(envelope, (bytes, bytearray, memoryview)):
            return None
        envelope = bytes(envelope)
        if len(envelope) < _HEADER.size or envelope[:4] != _MAGIC:
            _LOGGER.debug("Ignored an entry of another format for %s.", display_name)
            return None
        _, signature, written_at = _HEADER.unpack_from(envelope)
        pickled = envelope[_HEADER.size :]
        if self.settings.keys:
            stamp = envelope[_HEADER.size - 8 : _HEADER.size]
            if not any(
                hmac.compare_digest(
                    self._signature(key, full_key, stamp, pickled), signature
                )
                for key in self.settings.keys
            ):
                self._warn_rejected(display_name)
                raise _Rejected
        return pickled, max(0.0, time.time() - written_at)

    def _warn_rejected(self, display_name: str) -> None:
        with self._lock:
            if display_name in self._rejected:
                return
            self._rejected.add(display_name)
        _LOGGER.warning(
            "Ignored an entry of the shared cache for %s whose signature does "
            "not match. Check that every replica uses the same "
            "blitnoi.cache.signingKey, and who can write to the store.",
            display_name,
        )

    # Failures.

    def start_degraded(self, error: BaseException) -> None:
        """The store cannot be reached when the server starts: the server
        starts all the same, with a local cache (FR-17, §9 Q6)."""
        with self._lock:
            self._failures = _FAILURES_BEFORE_DEGRADED
            self._degraded_until = time.monotonic() + self.settings.retry_interval
        _LOGGER.error(
            "Shared cache at %s is unavailable at startup (%s: %s). Using a local "
            "cache for the next %g s.",
            self.settings.where,
            type(error).__name__,
            error,
            self.settings.retry_interval,
        )

    def failing(self) -> bool:
        """Whether the last operation failed, short of bypassing the store:
        writes then stay local, so that a call waits on one timeout."""
        with self._lock:
            return self._failures > 0 and self._degraded_until is None

    def begin(self) -> bool:
        """Whether an operation may use the store: not while it is bypassed,
        but for the one that probes it once the interval is over. The clears
        the store could not take are applied first, whether or not the
        failures were enough to bypass it: until they are, the store may
        still hold what was cleared."""
        with self._lock:
            if self._degraded_until is not None:
                if self._probing or time.monotonic() < self._degraded_until:
                    return False
                self._probing = True
            elif not self._pending:
                return True
            elif self._replaying:
                return False
            replaying = self._degraded_until is None
            self._replaying = replaying
            pending, self._pending = self._pending, []
        try:
            for storage, key in pending:
                try:
                    if storage is None:
                        self._clear_everything()
                    elif key is None:
                        storage.backend().clear()
                    else:
                        storage.backend().delete(key)
                except Exception as error:
                    if not _is_key_not_found(error):
                        raise
        except Exception as error:  # noqa: BLE001 (FR-17)
            with self._lock:
                self._pending[:0] = pending
                self._replaying = False
            self.failed(error)
            return False
        with self._lock:
            self._replaying = False
            if replaying and not self._pending:
                self._warned_about_clears = False
        return True

    def succeeded(self) -> None:
        with self._lock:
            recovered = self._degraded_until is not None
            self._failures = 0
            self._degraded_until = None
            self._probing = False
            if recovered:
                self._warned_about_clears = False
        if recovered:
            _LOGGER.info("Shared cache at %s is available again.", self.settings.where)

    def failed(self, error: BaseException) -> None:
        with self._lock:
            self._failures += 1
            probing, self._probing = self._probing, False
            if not probing and (
                self._degraded_until is not None
                or self._failures < _FAILURES_BEFORE_DEGRADED
            ):
                return
            self._degraded_until = time.monotonic() + self.settings.retry_interval
        _LOGGER.warning(
            "Shared cache at %s is unavailable (%s: %s). Using a local cache for "
            "the next %g s.",
            self.settings.where,
            type(error).__name__,
            error,
            self.settings.retry_interval,
        )

    def record_clear(self, storage: SharedCacheStorage | None, key: str | None) -> None:
        """A clear the store could not take, applied once it can."""
        with self._lock:
            self._pending.append((storage, key))
            warn, self._warned_about_clears = not self._warned_about_clears, True
        if warn:
            _LOGGER.warning(
                "Shared cache at %s is unavailable: the entries cleared here are "
                "cleared in it once it is available again, and other replicas "
                "may serve them until then.",
                self.settings.where,
            )

    # Clears.

    def _clear_everything(self) -> None:
        clear_all = getattr(self.manager, "clear_all", None)
        if callable(clear_all):
            try:
                clear_all()
            except NotImplementedError:
                pass
            else:
                return
        for storage in list(self.storages):
            storage.backend().clear()

    def clear_all(self) -> None:
        """`st.cache_data.clear()`: the manager's `clear_all()`, or else the
        `clear()` of each storage, as Streamlit does."""
        if self.begin():
            try:
                self._clear_everything()
            except Exception as error:  # noqa: BLE001 (FR-17)
                self.count_failure("clear", error)
                self.failed(error)
                self.record_clear(None, None)
            else:
                self.count("clear", "ok")
                self.succeeded()
        else:
            self.record_clear(None, None)
        for storage in list(self.storages):
            storage.clear_local()

    def clear_namespace(self) -> int | None:
        """`blitnoi cache clear`: every entry of the namespace, through the
        manager's `clear_all()`; how many, when the store tells. Raises when
        the store fails, and NotImplementedError when the manager cannot
        clear a namespace."""
        clear_all = getattr(self.manager, "clear_all", None)
        if not callable(clear_all):
            raise NotImplementedError
        removed = clear_all()
        if isinstance(removed, int) and not isinstance(removed, bool):
            return removed
        return None


class SharedCacheStorage(CacheStorage):
    """The entries of one function in the shared store, sealed, with a local
    cache that takes over while the store fails."""

    def __init__(
        self, shared: SharedCache, context: CacheStorageContext, local: Any
    ) -> None:
        self._shared = shared
        self._context = context
        # The backend sees the namespace and the entry format in the
        # function's key (FR-7), and no ttl for persisted caches (FR-9).
        self._store_context = dataclasses.replace(
            context,
            function_key=(
                f"blitnoi:{shared.settings.namespace}:{FORMAT_VERSION}:"
                f"{context.function_key}"
            ),
            ttl_seconds=None if context.persist == "disk" else context.ttl_seconds,
        )
        self._local = local
        self._lock = threading.Lock()
        self._storage: Any = None
        # The generations each thread read a key under, for the write of the
        # value it computes: a value computed before a clear, on any replica,
        # lands where nobody reads (H4).
        self._generations: dict[tuple[int, str], Any] = {}
        # The reads that failed, by thread and key: the read that follows at
        # once, as a miss reads again under its lock, stays local, so that a
        # call waits on one timeout.
        self._failed_reads: dict[tuple[int, str], tuple[float, BaseException]] = {}
        # Copies of the entries read or written, kept blitnoi.cache.localTtl
        # seconds (FR-13): the pickled bytes, their age when kept, and when;
        # the least recently used first out, within max_entries.
        self._copies: collections.OrderedDict[str, tuple[bytes, float, float]] = (
            collections.OrderedDict()
        )

    def backend(self) -> Any:
        """The backend's storage, made on first use."""
        with self._lock:
            if self._storage is None:
                self._storage = self._shared.manager.create(self._store_context)
            return self._storage

    def _full_key(self, key: str) -> str:
        return f"{self._store_context.function_key}:{key}"

    def _remember(self, key: str, generations: Any) -> None:
        with self._lock:
            if len(self._generations) >= _REMEMBERED_LIMIT:
                self._generations.clear()
            self._generations[threading.get_ident(), key] = generations

    def _read_failed(self, key: str, error: BaseException) -> None:
        with self._lock:
            if len(self._failed_reads) >= _REMEMBERED_LIMIT:
                self._failed_reads.clear()
            self._failed_reads[threading.get_ident(), key] = (time.monotonic(), error)

    def _failed_read(self, key: str) -> BaseException | None:
        """The error of this thread's read of `key` that failed a moment
        ago, which the read that follows counts again."""
        with self._lock:
            failed = self._failed_reads.pop((threading.get_ident(), key), None)
        if failed is None or time.monotonic() - failed[0] > _FAILED_READ_WINDOW:
            return None
        return failed[1]

    def _recall(self, key: str) -> Any:
        with self._lock:
            return self._generations.pop((threading.get_ident(), key), None)

    def _expired(self, age: float) -> bool:
        # Backends need not enforce the ttl: entries carry their write time.
        ttl = self._store_context.ttl_seconds
        return ttl is not None and not math.isinf(ttl) and age >= ttl

    def _open(
        self, key: str, envelope: Any, age: float | None = None
    ) -> tuple[tuple[bytes, float] | None, bool]:
        """The entry's pickled bytes and age, or None; and whether its
        signature did not match."""
        try:
            opened = self._shared.open(
                self._full_key(key), envelope, self._context.function_display_name
            )
        except _Rejected:
            return None, True
        if opened is not None and age is not None:
            # The store's own measure of the age, on no host's clock (H5).
            opened = (opened[0], age)
        if opened is not None and self._expired(opened[1]):
            return None, False
        return opened, False

    def _stale(self, copy: tuple[bytes, float, float], now: float) -> bool:
        """Whether a copy outlived localTtl, or the entry its ttl."""
        _, age, kept = copy
        held = now - kept
        return held >= self._shared.settings.local_ttl or self._expired(age + held)

    def _copy(self, key: str, pickled: bytes, age: float) -> None:
        if self._shared.settings.local_ttl <= 0:
            return
        limit = self._context.max_entries
        now = time.monotonic()
        with self._lock:
            # The least recently used come first: those that expired go,
            # rather than wait for a read of their key that may never come.
            while self._copies:
                oldest = next(iter(self._copies))
                if not self._stale(self._copies[oldest], now):
                    break
                del self._copies[oldest]
            self._copies[key] = (pickled, age, now)
            self._copies.move_to_end(key)
            while limit and len(self._copies) > limit:
                self._copies.popitem(last=False)

    def _copied(self, key: str) -> tuple[bytes, float] | None:
        """This replica's copy of an entry, for at most localTtl seconds."""
        local_ttl = self._shared.settings.local_ttl
        if local_ttl <= 0:
            return None
        with self._lock:
            copy = self._copies.get(key)
            if copy is None:
                return None
            now = time.monotonic()
            if self._stale(copy, now):
                del self._copies[key]
                return None
            self._copies.move_to_end(key)
        pickled, age, kept = copy
        return pickled, age + now - kept

    def _forget_copies(self, key: str | None) -> None:
        with self._lock:
            if key is None:
                self._copies.clear()
            else:
                self._copies.pop(key, None)

    def get_entry(self, key: str, *, remember: bool = False) -> tuple[bytes, float]:
        """The pickled bytes of an entry and its age in seconds, or
        `CacheStorageKeyNotFoundError`. A miss, or a read with `remember`,
        keeps the generations it saw for this thread's write."""
        copied = None if remember else self._copied(key)
        if copied is not None:
            # A hit on this replica's copy does not reach the store.
            return copied
        shared = self._shared
        failed = self._failed_read(key)
        if failed is not None:
            shared.failed(failed)
            return self._local_entry(key)
        if shared.begin():
            _observability.store_began()
            age = None
            try:
                backend = self.backend()
                fetch = getattr(backend, "fetch", None)
                if callable(fetch):
                    # pylint: disable-next=not-callable
                    envelope, age, generations = fetch(key)
                    if envelope is None or remember:
                        self._remember(key, generations)
                    if envelope is None:
                        raise CacheStorageKeyNotFoundError(key)  # noqa: TRY301 (a miss, as the backend's)
                else:
                    envelope = backend.get(key)
            except Exception as error:  # noqa: BLE001 (FR-17)
                if not _is_key_not_found(error):
                    shared.count_failure("get", error)
                    shared.failed(error)
                    self._read_failed(key, error)
                    return self._local_entry(key)
                shared.count("get", "miss")
                shared.succeeded()
                raise CacheStorageKeyNotFoundError(key) from None
            shared.succeeded()
            opened, rejected = self._open(key, envelope, age)
            shared.count("get", "rejected" if rejected else "hit" if opened else "miss")
            if opened is not None:
                # A hit the store answered, for the run metrics
                # (docs/specs/speci_issue_9159.md, FR-5).
                _observability.note_shared_hit()
            if opened is None:
                raise CacheStorageKeyNotFoundError(key)
            self._copy(key, *opened)
            return opened
        return self._local_entry(key)

    def _local_entry(self, key: str) -> tuple[bytes, float]:
        opened, _ = self._open(key, self._local.get(key))
        if opened is None:
            raise CacheStorageKeyNotFoundError(key)
        return opened

    def get(self, key: str) -> bytes:
        return self.get_entry(key)[0]

    def has(self, key: str) -> bool:
        try:
            self.get_entry(key, remember=True)
        except CacheStorageKeyNotFoundError:
            return False
        return True

    def set(self, key: str, value: bytes) -> None:
        shared = self._shared
        envelope = shared.seal(self._full_key(key), value)
        if not shared.failing() and shared.begin():
            _observability.store_began()
            try:
                backend = self.backend()
                if callable(getattr(backend, "fetch", None)):
                    backend.set(key, envelope, self._recall(key))
                else:
                    backend.set(key, envelope)
            except Exception as error:  # noqa: BLE001 (FR-17: the value is returned)
                shared.count_failure("set", error)
                shared.failed(error)
            else:
                shared.count("set", "ok")
                shared.succeeded()
                self._copy(key, value, 0.0)
                return
        self._local.set(key, envelope)

    def delete(self, key: str) -> None:
        self._local.delete(key)
        self._forget_copies(key)
        self._change("delete", lambda storage: storage.delete(key), key)

    def clear(self) -> None:
        self._local.clear()
        self._forget_copies(None)
        self._change("clear", lambda storage: storage.clear(), None)

    def clear_local(self) -> None:
        self._local.clear()
        self._forget_copies(None)

    def _change(
        self, operation: str, change: Callable[[Any], None], key: str | None
    ) -> None:
        shared = self._shared
        if shared.begin():
            _observability.store_began()
            try:
                change(self.backend())
            except Exception as error:  # noqa: BLE001 (FR-17)
                if not _is_key_not_found(error):
                    shared.count_failure(operation, error)
                    shared.failed(error)
                    shared.record_clear(self, key)
                    return
            shared.count(operation, "ok")
            shared.succeeded()
            return
        shared.record_clear(self, key)

    def close(self) -> None:
        close = getattr(self._storage, "close", None)
        if callable(close):
            try:
                # pylint: disable-next=not-callable
                close()
            except Exception as error:  # noqa: BLE001
                _LOGGER.debug("Closing a storage of the shared cache failed: %s", error)

    def memory_stats(self, display_name: str) -> list[tuple[str, str, int]]:
        """The entries this replica holds: its copies (FR-13), and those it
        keeps while the store fails (FR-25)."""
        with self._lock:
            copies = [len(pickled) for pickled, _, _ in self._copies.values()]
        return [
            ("st_cache_data", display_name, size)
            for size in (*copies, *self._local.sizes())
        ]


class SharedCacheStorageManager(CacheStorageManager):
    """Makes the storages of the functions whose entries are shared."""

    def __init__(
        self,
        shared: SharedCache,
        local_manager: CacheStorageManager,
        local_storage: Callable[[float | None, int | None], Any],
    ) -> None:
        self.shared = shared
        self._local_manager = local_manager
        self._local_storage = local_storage

    def create(self, context: CacheStorageContext) -> CacheStorage:
        storage = SharedCacheStorage(
            self.shared,
            context,
            self._local_storage(context.ttl_seconds, context.max_entries),
        )
        self.shared.storages.add(storage)
        return storage

    def check_context(self, context: CacheStorageContext) -> None:
        # The warning about the ttl of persisted caches, as today (FR-9),
        # then the backend's own checks, which reach the app.
        self._local_manager.check_context(context)
        check = getattr(self.shared.manager, "check_context", None)
        if callable(check):
            check(context)

    def clear_all(self) -> None:
        # Clear local cache files as well as the shared namespace (FR-15).
        # A local folder that cannot be cleared does not keep the namespace.
        try:
            self._local_manager.clear_all()
        except FileNotFoundError:
            pass
        except OSError:
            self.shared.clear_all()
            raise
        self.shared.clear_all()


# The built-in Redis backend (step 3).


def _warn_about_cleartext(url: str, location: str) -> None:
    """A password sent without TLS to another host (FR-20)."""
    try:
        parts = urllib.parse.urlsplit(url)
        password, host = parts.password, parts.hostname or ""
    except ValueError:
        return
    if parts.scheme != "redis" or not password:
        return
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == "localhost"
    if not loopback:
        _LOGGER.warning(
            "blitnoi.cache.redisUrl sends a password to %s without TLS: use "
            "rediss:// to encrypt it.",
            location,
        )


class RedisCacheStorageManager(CacheStorageManager):
    """Blitnoï extension: the built-in Redis backend of the shared cache
    (docs/specs/speci_issue_5849.md), which `blitnoi.cache.backend = "redis"`
    selects, or which `st.App(cache_storage_manager=...)` takes.

    `url` is `redis://[user:password@]host[:port][/db]`, `rediss://…` for
    TLS, whose certificate is checked against `ca_file` or the system's
    trust store, or `unix:///path[?db=n]`. `namespace` keeps apart the apps
    that use the same server, and `signing_key`, of at least 32 characters,
    signs the entries. Each operation waits at most `timeout` seconds.
    """

    def __init__(
        self,
        url: str,
        namespace: str,
        signing_key: str | None = None,
        ca_file: str | None = None,
        timeout: float = 2.0,
    ) -> None:
        scheme = url.partition("://")[0].lower() if "://" in url else ""
        if scheme not in ("redis", "rediss", "unix"):
            raise _error(
                "blitnoi.cache.redisUrl must start with redis://, rediss:// or "
                f'unix://, not "{scheme}".',
                "cache-redis-url-invalid",
            )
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
        seconds = _check_duration("blitnoi.cache.timeout", timeout)
        try:
            self._store = _blitnoi.RedisCacheStore(
                url, f"blitnoi:{namespace}:{FORMAT_VERSION}", seconds, ca_pem
            )
        except ValueError as error:
            what, message = (
                error.args if len(error.args) == 2 else ("url", str(error))  # noqa: PLR2004
            )
            if what == "ca":
                raise _error(
                    f'Cannot read blitnoi.cache.redisCaFile "{ca_file}": {message}.',
                    "cache-redis-ca-file-invalid",
                ) from None
            raise _error(str(message), "cache-redis-url-invalid") from None
        self._namespace = namespace
        self._signing_key = signing_key
        _warn_about_cleartext(url, self._store.location)

    @property
    def location(self) -> str:
        """The server's host and port, or its socket: never its password."""
        return self._store.location

    def _shared_settings(self) -> dict[str, Any]:
        return {
            "namespace": self._namespace,
            "signing_key": self._signing_key,
            "where": self._store.location,
        }

    def _check_store(self) -> None:
        self._store.ping()

    def create(self, context: CacheStorageContext) -> CacheStorage:
        return _RedisStorage(self._store, context)

    # Streamlit's manager returns None; this one also says how many it cleared.
    def clear_all(self) -> int:  # type: ignore[override]  # ty: ignore[incompatible-method-override]
        """Clears every entry of the namespace; returns how many."""
        return self._store.clear_all()

    def check_context(self, context: CacheStorageContext) -> None:
        """Any cached function can use Redis."""

    def __repr__(self) -> str:
        return (
            f"RedisCacheStorageManager(location={self.location!r}, "
            f"namespace={self._namespace!r})"
        )


class _RedisStorage(CacheStorage):
    """One function's entries in Redis: under its generations, expiring with
    Redis's own ttl, and trimmed to `max_entries` by last use."""

    def __init__(self, store: Any, context: CacheStorageContext) -> None:
        self._store = store
        self._function = context.function_key
        ttl = context.ttl_seconds
        self._ttl_ms = (
            0 if ttl is None or math.isinf(ttl) else max(1, math.ceil(ttl * 1000))
        )
        self._max_entries = context.max_entries or 0

    def fetch(self, key: str) -> tuple[bytes | None, float | None, Any]:
        """The entry, its age in seconds as Redis measures it, and the
        generations it was read under."""
        value, left, generations = self._store.fetch(self._function, key)
        age = None
        if value is not None and self._ttl_ms and left >= 0:
            age = max(0, self._ttl_ms - left) / 1000
        return value, age, generations

    def get(self, key: str) -> bytes:
        value, _, _ = self.fetch(key)
        if value is None:
            raise CacheStorageKeyNotFoundError(key)
        return value

    def set(self, key: str, value: bytes, generations: Any = None) -> None:
        self._store.store(
            self._function, key, value, self._ttl_ms, self._max_entries, generations
        )

    def delete(self, key: str) -> None:
        self._store.delete(self._function, key)

    def clear(self) -> None:
        self._store.clear(self._function)


# The built-in object storage backend (step 5).


class ObjectStoreCacheStorageManager(CacheStorageManager):
    """Blitnoï extension: the built-in object storage backend of the shared
    cache (docs/specs/speci_issue_5849.md), which `blitnoi.cache.backend =
    "objectstore"` selects, or which `st.App(cache_storage_manager=...)`
    takes.

    `url` is `s3://bucket[/prefix]`, with `endpoint` for a store compatible
    with S3 and `region`; each entry is an object under
    `<prefix>/blitnoi/<namespace>/`. Credentials come from the provider's
    environment (`AWS_ACCESS_KEY_ID`, profiles, roles), never from the URL.
    `namespace` keeps apart the apps that use the same bucket, and
    `signing_key`, of at least 32 characters, signs the entries. Each
    operation waits at most `timeout` seconds.
    """

    def __init__(
        self,
        url: str,
        namespace: str,
        signing_key: str | None = None,
        timeout: float = 2.0,
    ) -> None:
        scheme = url.partition("://")[0].lower() if "://" in url else ""
        if scheme not in ("s3", "gs", "azblob"):
            raise _error(
                "blitnoi.cache.objectStoreUrl must start with s3://, gs:// or "
                "azblob://, and take only the parameters endpoint, region and "
                f'account, not "{url}".',
                "cache-object-store-url-invalid",
            )
        seconds = _check_duration("blitnoi.cache.timeout", timeout)
        try:
            self._store = _blitnoi.ObjectCacheStore(
                url, f"blitnoi/{namespace}/{FORMAT_VERSION}/", seconds
            )
        except ValueError as error:
            message = error.args[1] if len(error.args) == 2 else str(error)  # noqa: PLR2004
            raise _error(
                f"blitnoi.cache.objectStoreUrl cannot be used: {message}",
                "cache-object-store-url-invalid",
            ) from None
        self._namespace = namespace
        self._signing_key = signing_key

    @property
    def location(self) -> str:
        """The bucket and prefix, as a URL with no credentials."""
        return self._store.location

    def _shared_settings(self) -> dict[str, Any]:
        return {
            "namespace": self._namespace,
            "signing_key": self._signing_key,
            "where": self._store.location,
        }

    def _check_store(self) -> None:
        self._store.ping()

    def create(self, context: CacheStorageContext) -> CacheStorage:
        return _ObjectStorage(self._store, context)

    # Streamlit's manager returns None; this one also says how many it cleared.
    def clear_all(self) -> int:  # type: ignore[override]  # ty: ignore[incompatible-method-override]
        """Clears every entry of the namespace; returns how many."""
        return self._store.clear_all()

    def check_context(self, context: CacheStorageContext) -> None:
        """Any cached function can use a bucket."""

    def __repr__(self) -> str:
        return (
            f"ObjectStoreCacheStorageManager(location={self.location!r}, "
            f"namespace={self._namespace!r})"
        )


class _ObjectStorage(CacheStorage):
    """One function's entries in a bucket: under its generations, aged by
    the store's own time, and swept to `max_entries`."""

    def __init__(self, store: Any, context: CacheStorageContext) -> None:
        self._store = store
        # The location's path holds the namespace and the format already.
        self._function = context.function_key.rsplit(":", 1)[-1]
        ttl = context.ttl_seconds
        self._ttl_ms = (
            0 if ttl is None or math.isinf(ttl) else max(1, math.ceil(ttl * 1000))
        )
        self._max_entries = context.max_entries or 0

    def fetch(self, key: str) -> tuple[bytes | None, float | None, Any]:
        """The entry, its age in seconds as the store measures it, and the
        generations it was read under."""
        value, age_ms, generations = self._store.fetch(
            self._function, key, self._ttl_ms
        )
        return value, None if age_ms is None else age_ms / 1000, generations

    def get(self, key: str) -> bytes:
        value, _, _ = self.fetch(key)
        if value is None:
            raise CacheStorageKeyNotFoundError(key)
        return value

    def set(self, key: str, value: bytes, generations: Any = None) -> None:
        self._store.store(self._function, key, value, self._max_entries, generations)

    def delete(self, key: str) -> None:
        self._store.delete(self._function, key)

    def clear(self) -> None:
        self._store.clear(self._function)
