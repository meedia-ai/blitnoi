# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Fenced publication of immutable session checkpoints (session protocol S-25).

A small authenticated head is the only mutable object. Blob/state bytes are
written before its compare-and-swap, so a crash exposes either complete old
state or complete new state. Renewals rewrite only the head. No get/set-based
emulation of compare-and-swap is permitted.
"""

from __future__ import annotations

import dataclasses
import hashlib
import hmac
import logging
import math
import pickle
import threading
import time
import uuid
from typing import Any

from blitnoi import _json, _sessions

_LOGGER = logging.getLogger(__name__)

HEAD = "session-v1-head"
DATA = "session-v1-data"
LEASE_SECONDS = 60.0
# A process stops using its ownership earlier than another may take it over.
# Deployments must keep replica wall clocks within this 20-second margin.
LOCAL_LEASE_SECONDS = 40.0
HEAD_LIMIT = 8192


class CheckpointError(Exception):
    """A bounded public reason, without credentials or checkpoint contents."""


@dataclasses.dataclass
class Ownership:
    session_id: str
    owner: str
    fence: int
    head: dict[str, Any]
    expected: bytes
    deadline: float
    # The heads whose write got no answer, oldest first: each may be the
    # store's current one, in place of `expected`.
    pending: list[tuple[dict[str, Any], bytes]] = dataclasses.field(
        default_factory=list
    )
    lock: threading.Lock = dataclasses.field(default_factory=threading.Lock)

    def active(self) -> bool:
        return time.monotonic() < self.deadline


def _store() -> _sessions._Store:
    store = _sessions._store
    if store is None:
        raise CheckpointError("store_unavailable")
    # Protocol checkpoints cannot opt out of authentication, even on a store
    # whose legacy cache policy permits unsigned Python values.
    if not _sessions.settings().keys:
        raise CheckpointError("signing_key_required")
    return store


def _key(session_id: str) -> str:
    try:
        value = session_id.removeprefix("s1.")
        if str(uuid.UUID(value)) != value:
            raise ValueError  # noqa: TRY301 (the except below handles it with the others)
    except (ValueError, AttributeError):
        raise CheckpointError("invalid_session") from None
    return f"{HEAD}:{session_id}"


def _digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _opened(
    key: str, envelope: bytes, viewer: dict[str, Any], build: str
) -> tuple[dict[str, Any], bytes]:
    try:
        opened = _sessions._open(key, envelope, viewer=viewer)
    except _sessions._Rejected as error:
        raise CheckpointError(error.reason) from None
    if opened is None:
        raise CheckpointError("expired")
    header, payload = opened
    if (
        header.get("app") != _sessions._fingerprint
        or header.get("build") != build
        or header.get("format") != 1
    ):
        raise CheckpointError("incompatible_checkpoint")
    return header, payload


def _head(
    session_id: str, viewer: dict[str, Any], ticket: str, tab: str, build: str
) -> tuple[dict[str, Any], bytes]:
    key = _key(session_id)
    envelope = _store().get_bounded(key, HEAD_LIMIT)
    if envelope is None:
        raise CheckpointError("missing")
    if len(envelope) > HEAD_LIMIT:
        raise CheckpointError("invalid_checkpoint")
    head, payload = _opened(key, envelope, viewer, build)
    if (
        payload
        or not hmac.compare_digest(str(head.get("proof", "")), _digest(ticket.encode()))
        or head.get("tab") != tab
    ):
        raise CheckpointError("possession_required")
    if not isinstance(head.get("fence"), int) or not 1 <= head["fence"] < 2**64:
        raise CheckpointError("invalid_checkpoint")
    lease = head.get("lease_until")
    if not isinstance(lease, (float, int)) or not math.isfinite(lease):
        raise CheckpointError("invalid_checkpoint")
    return head, bytes(envelope)


def _encode(session_id: str, head: dict[str, Any], ttl: float) -> bytes:
    if not math.isfinite(ttl) or ttl <= 0:
        raise CheckpointError("expired")
    envelope = _sessions._seal(_key(session_id), head, b"", ttl)
    if len(envelope) > HEAD_LIMIT:
        raise CheckpointError("identity_too_large")
    return envelope


def create(
    session_id: str,
    viewer: dict[str, Any],
    ticket: str,
    tab: str,
    build: str,
    ttl: float,
) -> Ownership:
    store = _store()
    if not ticket or len(ticket) > 128 or not tab or len(tab) > 128 or len(build) > 128:
        raise CheckpointError("invalid_identity")
    owner = str(uuid.uuid4())
    head = {
        "format": 1,
        "app": _sessions._fingerprint,
        "user": viewer,
        "build": build,
        "proof": _digest(ticket.encode()),
        "tab": tab,
        "owner": owner,
        "fence": 1,
        "lease_until": time.time() + LEASE_SECONDS,
    }
    started = time.monotonic()
    envelope = _encode(session_id, head, max(ttl, LEASE_SECONDS * 2))
    if not store.compare_exchange(
        _key(session_id), None, envelope, max(ttl, LEASE_SECONDS * 2)
    ):
        raise CheckpointError("ownership_conflict")
    return Ownership(
        session_id, owner, 1, head, envelope, started + LOCAL_LEASE_SECONDS
    )


def _advance(
    ownership: Ownership, change: dict[str, Any], ttl: float, *, release: bool = False
) -> None:
    """Replace the head this owner wrote last by the same one with `change`.

    A store that gives no answer leaves the lease as it was, until its local
    deadline: the write may have landed or not, so the next one is tried over
    each head it may have left, oldest first. A head only ever gives way to a
    later one of the list, so one pass finds it, unless another owner took over.
    A release without an answer ends the ownership: whoever reads the released
    head may have claimed it.
    """
    for head, expected in (
        (ownership.head, ownership.expected),
        *ownership.pending,
    ):
        updated_head = dict(head, **change)
        updated = _encode(ownership.session_id, updated_head, ttl)
        try:
            exchanged = _store().compare_exchange(
                _key(ownership.session_id), expected, updated, ttl
            )
        except CheckpointError:
            ownership.deadline = 0
            raise
        except Exception:
            if release:
                ownership.deadline = 0
            else:
                ownership.pending.append((updated_head, updated))
            raise
        if exchanged:
            ownership.head, ownership.expected = updated_head, updated
            ownership.pending.clear()
            return
    ownership.deadline = 0
    raise CheckpointError("ownership_lost")


def renew(ownership: Ownership, ttl: float) -> None:
    """A late or failed renewal never extends the local execution deadline;
    one the store did not answer may be tried again until then."""
    with ownership.lock:
        if not ownership.active():
            raise CheckpointError("ownership_expired")
        started = time.monotonic()
        _advance(
            ownership,
            {"lease_until": time.time() + LEASE_SECONDS},
            max(ttl, LEASE_SECONDS * 2),
        )
        ownership.deadline = started + LOCAL_LEASE_SECONDS
        if not ownership.active():
            raise CheckpointError("ownership_expired")


def publish(
    ownership: Ownership, payload: bytes, ttl: float, *, release: bool = False
) -> None:
    """Publish one combined page/journals/blobs/Python checkpoint.

    The caller captures it at an idle runtime barrier; release additionally
    requires that local dispatch has been fenced before entering this method.
    """
    if len(payload) > _sessions.settings().max_state_bytes:
        raise CheckpointError("checkpoint_too_large", len(payload))
    with ownership.lock:
        if not ownership.active():
            raise CheckpointError("ownership_expired")
        store = _store()
        key = f"{DATA}:{uuid.uuid4()}"
        data_header = {k: ownership.head[k] for k in ("format", "app", "user", "build")}
        data_header.update(session=ownership.session_id, fence=ownership.fence)
        envelope = _sessions._seal(key, data_header, payload, ttl)
        store.set(key, envelope, ttl)
        # A storage stall may have consumed the lease while writing the data.
        if not ownership.active():
            # Do not delete after an ambiguous CAS/write: orphan data expire.
            raise CheckpointError("ownership_expired")
        change: dict[str, Any] = {
            "checkpoint": key,
            "digest": _digest(envelope),
            "checkpoint_fence": ownership.fence,
        }
        if release:
            change.update(owner="", lease_until=0)
        _advance(ownership, change, ttl, release=release)
        if release:
            ownership.deadline = 0
        # Previous immutable objects are left to TTL/GC. A concurrent reader may
        # already be validating one, and an ambiguous write must not delete one
        # that a committed head references.


def claim(
    session_id: str,
    viewer: dict[str, Any],
    ticket: str,
    tab: str,
    build: str,
    ttl: float,
) -> tuple[Ownership, bytes]:
    """Verify identity, proof, build and complete data before one atomic claim."""
    head, expected = _head(session_id, viewer, ticket, tab, build)
    if head["lease_until"] > time.time():
        raise CheckpointError("ownership_busy")
    key = head.get("checkpoint")
    if not isinstance(key, str) or not key.startswith(f"{DATA}:"):
        raise CheckpointError("checkpoint_unavailable")
    try:
        if str(uuid.UUID(key.split(":", 1)[1])) != key.split(":", 1)[1]:
            raise ValueError  # noqa: TRY301 (the except below handles it with the others)
    except ValueError:
        raise CheckpointError("invalid_checkpoint") from None
    envelope = _store().get_bounded(
        key, _sessions.settings().max_state_bytes + HEAD_LIMIT
    )
    if envelope is None or not hmac.compare_digest(
        _digest(envelope), str(head.get("digest", ""))
    ):
        raise CheckpointError("checkpoint_unavailable")
    header, payload = _opened(key, envelope, viewer, build)
    if header.get("session") != session_id or header.get("fence") != head.get(
        "checkpoint_fence"
    ):
        raise CheckpointError("invalid_checkpoint")
    fence = head["fence"] + 1
    if fence >= 2**64:
        raise CheckpointError("fence_exhausted")
    owner = str(uuid.uuid4())
    started = time.monotonic()
    updated_head = dict(
        head, owner=owner, fence=fence, lease_until=time.time() + LEASE_SECONDS
    )
    ttl = max(ttl, LEASE_SECONDS * 2)
    updated = _encode(session_id, updated_head, ttl)
    if not _store().compare_exchange(_key(session_id), expected, updated, ttl):
        raise CheckpointError("ownership_conflict")
    ownership = Ownership(
        session_id, owner, fence, updated_head, updated, started + LOCAL_LEASE_SECONDS
    )
    if not ownership.active():
        raise CheckpointError("ownership_expired")
    return ownership, payload


_owners: dict[str, Ownership] = {}
_owners_lock = threading.Lock()


class _Outage:
    """Whether the store answers the leases: an outage is logged once, not
    once for each session and try."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._down = False

    def began(self, error: Exception) -> None:
        with self._lock:
            known, self._down = self._down, True
        if not known:
            _LOGGER.warning(
                "The session store does not answer (%s: %s). Connected sessions "
                "go on until their lease ends, within %d seconds, and new "
                "connections wait for the store.",
                type(error).__name__,
                error,
                LOCAL_LEASE_SECONDS,
            )

    def ended(self) -> None:
        with self._lock:
            known, self._down = self._down, False
        if known:
            _LOGGER.warning("The session store answers again.")


_outage = _Outage()


def _owned(session_id: str, fence: int) -> Ownership:
    with _owners_lock:
        owner = _owners.get(session_id)
    if owner is None or owner.fence != fence or not owner.active():
        raise CheckpointError("ownership_expired")
    return owner


def _remaining(owner: Ownership) -> float:
    return max(0.0, owner.deadline - time.monotonic())


def begin_runtime(
    session_id: str, user_info: str, ticket: str, tab: str, build: str
) -> tuple[int, float]:
    viewer = _json.loads(user_info) if user_info else {}
    try:
        owner = create(session_id, viewer, ticket, tab, build, _sessions.settings().ttl)
    except CheckpointError:
        raise
    except Exception as error:
        _outage.began(error)
        raise
    _outage.ended()
    with _owners_lock:
        _owners[session_id] = owner
    return owner.fence, _remaining(owner)


def renew_runtime(session_id: str, fence: int) -> float:
    owner = _owned(session_id, fence)
    try:
        renew(owner, _sessions.settings().ttl)
    except CheckpointError:
        raise
    except Exception as error:
        _outage.began(error)
        raise
    _outage.ended()
    return _remaining(owner)


def save_runtime(
    session_id: str, fence: int, protocol: bytes, release: bool, ttl: float
) -> int:
    """Called only while Rust has paused dispatch at an idle runtime barrier."""
    owner = _owned(session_id, fence)
    if release:
        _sessions.run_end_callbacks(session_id, "evicted")
    try:
        state, pages = _sessions._state_of(session_id)
        if state is None:
            raise CheckpointError("runtime_missing")  # noqa: TRY301 (the except below cleans up)
        saved = _sessions.snapshot(
            state, _sessions._script_path, strict=_sessions.settings().strict
        )
        page = pages.current_page_script_hash if pages is not None else ""
        payload = pickle.dumps(
            {"format": 1, "protocol": protocol, "python": saved, "page": page}, 5
        )
        publish(owner, payload, ttl, release=release)
    except CheckpointError as error:
        if release and error.args[0] == "checkpoint_too_large":
            # The session ends rather than going to the store
            # (docs/specs/speci_issue_6602.md, Q3): its on_end functions ran.
            _LOGGER.warning(
                "Session %s ended rather than going to the store: its state takes "
                "%d bytes, more than blitnoi.sessions.maxStateBytes (%d).",
                session_id,
                error.args[1],
                _sessions.settings().max_state_bytes,
            )
            _sessions.release_memory_soon()
        elif release:
            # The session goes on: its on_end functions run again at its end.
            _sessions.forget_ended(session_id)
        raise
    except BaseException:
        if release:
            # The session goes on: its on_end functions run again at its end.
            _sessions.forget_ended(session_id)
        raise
    if release:
        # The process lets the session go: what it held goes back to the
        # system (docs/specs/speci_issue_6602.md, AC-3).
        _sessions.release_memory_soon()
    return len(payload)


def restore_runtime(
    session_id: str, user_info: str, ticket: str, tab: str, build: str
) -> tuple[bytes, int, float, str]:
    viewer = _json.loads(user_info) if user_info else {}
    owner, payload = claim(
        session_id, viewer, ticket, tab, build, _sessions.settings().ttl
    )
    try:
        # Authentication, app compatibility and bounded decompression precede
        # unpickling.
        value = pickle.loads(payload)  # noqa: S301 (signed checkpoint)
        if (
            not isinstance(value, dict)
            or value.get("format") != 1
            or not isinstance(value.get("protocol"), bytes)
            or not isinstance(value.get("python"), dict)
            or not isinstance(value.get("page"), str)
        ):
            raise CheckpointError("invalid_checkpoint")  # noqa: TRY301 (the except below cleans up)
        page = _sessions.install_saved(session_id, value["python"], value["page"])
    except Exception:
        owner.deadline = 0
        raise
    with _owners_lock:
        _owners[session_id] = owner
    return value["protocol"], owner.fence, _remaining(owner), page


def forget_runtime(session_id: str) -> None:
    # The immutable checkpoint and its head outlive a stopped process. Removing
    # the local owner only stops renewals; another process still needs CAS.
    with _owners_lock:
        _owners.pop(session_id, None)
