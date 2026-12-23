# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Atomic checkpoint publication, bounded reads and stale-owner fencing."""

import concurrent.futures
import threading
import time
import uuid

import pytest

from blitnoi import _session_checkpoints as checkpoints
from blitnoi import _sessions

VIEWER = {"sub": "alice"}
BUILD = "build-v1"
TICKET = "a" * 64
TAB = "tab-a"


@pytest.fixture(params=["memory", "file"])
def store(request, tmp_path, monkeypatch):
    location = (
        f"memory://checkpoint-{uuid.uuid4()}"
        if request.param == "memory"
        else tmp_path.as_uri()
    )
    store = _sessions._ObjectStore(location, "blitnoi.sessions.storeUrl", "checkpoints")
    monkeypatch.setattr(_sessions, "_store", store)
    monkeypatch.setattr(
        _sessions, "_settings", _sessions.Settings(backend="store", keys=(b"key" * 16,))
    )
    monkeypatch.setattr(_sessions, "_fingerprint", "app-a")
    return store


def new_owner():
    return checkpoints.create(str(uuid.uuid4()), VIEWER, TICKET, TAB, BUILD, 120)


def claim(owner, **kwargs):
    return checkpoints.claim(
        owner.session_id,
        kwargs.get("viewer", VIEWER),
        kwargs.get("ticket", TICKET),
        kwargs.get("tab", TAB),
        kwargs.get("build", BUILD),
        120,
    )


def advance(monkeypatch, seconds):
    wall, mono = time.time(), time.monotonic()
    monkeypatch.setattr(time, "time", lambda: wall + seconds)
    monkeypatch.setattr(time, "monotonic", lambda: mono + seconds)


def test_one_owner_wins_across_competing_replicas(store):
    owner = new_owner()
    checkpoints.publish(
        owner, b"complete snapshot + journals + blobs + Python", 120, release=True
    )

    def contender(_):
        try:
            return claim(owner)
        except checkpoints.CheckpointError:
            return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(contender, range(8)))
    winners = [result for result in results if result is not None]
    assert len(winners) == 1
    successor, payload = winners[0]
    assert payload == b"complete snapshot + journals + blobs + Python"
    assert successor.fence == owner.fence + 1
    with pytest.raises(checkpoints.CheckpointError, match="ownership_expired"):
        checkpoints.publish(owner, b"stale", 120)


def test_proof_and_compatibility_checked_before_reading_data(store, monkeypatch):
    owner = new_owner()
    checkpoints.publish(owner, b"private", 120, release=True)
    reads = []
    get = store.get_bounded

    def observe(key, limit):
        reads.append(key)
        return get(key, limit)

    monkeypatch.setattr(store, "get_bounded", observe)
    for invalid in (
        {"viewer": {"sub": "bob"}},
        {"ticket": "wrong"},
        {"tab": "other"},
        {"build": "build-v2"},
    ):
        with pytest.raises(checkpoints.CheckpointError):
            claim(owner, **invalid)
    assert len(reads) == 4
    assert all(key.startswith(checkpoints.HEAD + ":") for key in reads)
    assert claim(owner)[1] == b"private"


def test_crash_before_publication_preserves_previous_complete_checkpoint(
    store, monkeypatch
):
    owner = new_owner()
    checkpoints.publish(owner, b"previous", 120)
    exchange = store.compare_exchange

    def interrupted(*args):
        raise OSError("write interrupted")

    monkeypatch.setattr(store, "compare_exchange", interrupted)
    with pytest.raises(OSError, match="write interrupted"):
        checkpoints.publish(owner, b"unpublished", 120)
    monkeypatch.setattr(store, "compare_exchange", exchange)
    with pytest.raises(checkpoints.CheckpointError, match="ownership_busy"):
        claim(owner)
    advance(monkeypatch, 61)
    assert not owner.active()
    assert claim(owner)[1] == b"previous"


def test_lost_cas_response_fences_the_old_owner_even_when_commit_succeeded(
    store, monkeypatch
):
    owner = new_owner()
    exchange = store.compare_exchange

    def ambiguous(*args):
        assert exchange(*args)
        raise TimeoutError("response lost")

    monkeypatch.setattr(store, "compare_exchange", ambiguous)
    with pytest.raises(TimeoutError):
        checkpoints.publish(owner, b"committed", 120, release=True)
    assert not owner.active()
    monkeypatch.setattr(store, "compare_exchange", exchange)
    assert claim(owner)[1] == b"committed"


def failing(monkeypatch, store, *, lands):
    """The store's writes of heads raise, once they landed or before."""
    exchange = store.compare_exchange

    def unanswered(*args):
        if lands:
            exchange(*args)
        raise TimeoutError("no answer")

    context = monkeypatch.context()
    patch = context.__enter__()  # pylint: disable=unnecessary-dunder-call
    patch.setattr(store, "compare_exchange", unanswered)
    return lambda: context.__exit__(None, None, None)


@pytest.mark.parametrize("landed", [(False,), (True,), (False, True), (True, False)])
def test_an_unanswered_renewal_is_tried_again_until_the_lease_ends(
    store, monkeypatch, landed
):
    owner = new_owner()
    checkpoints.publish(owner, b"page", 120)
    deadline = owner.deadline
    for lands in landed:
        answers = failing(monkeypatch, store, lands=lands)
        with pytest.raises(TimeoutError):
            checkpoints.renew(owner, 120)
        answers()
    assert owner.active()
    assert owner.deadline == deadline, "no answer extends nothing"
    checkpoints.renew(owner, 120)
    assert owner.deadline > deadline
    assert not owner.pending
    checkpoints.publish(owner, b"later page", 120, release=True)
    assert claim(owner)[1] == b"later page"


@pytest.mark.parametrize("lands", [False, True])
def test_an_unanswered_publication_leaves_a_complete_checkpoint(
    store, monkeypatch, lands
):
    owner = new_owner()
    checkpoints.publish(owner, b"previous", 120)
    answers = failing(monkeypatch, store, lands=lands)
    with pytest.raises(TimeoutError):
        checkpoints.publish(owner, b"next", 120)
    answers()
    checkpoints.renew(owner, 120)
    advance(monkeypatch, 61)
    assert claim(owner)[1] == (b"next" if lands else b"previous")


@pytest.mark.parametrize("lands", [False, True])
def test_an_outage_longer_than_the_lease_ends_the_ownership(store, monkeypatch, lands):
    owner = new_owner()
    checkpoints.publish(owner, b"page", 120)
    answers = failing(monkeypatch, store, lands=lands)
    with pytest.raises(TimeoutError):
        checkpoints.renew(owner, 120)
    answers()
    advance(monkeypatch, checkpoints.LOCAL_LEASE_SECONDS + 1)
    with pytest.raises(checkpoints.CheckpointError, match="ownership_expired"):
        checkpoints.renew(owner, 120)


def test_another_owner_ends_an_unanswered_one_at_once(store, monkeypatch):
    owner = new_owner()
    checkpoints.publish(owner, b"page", 120)
    answers = failing(monkeypatch, store, lands=True)
    with pytest.raises(TimeoutError):
        checkpoints.renew(owner, 120)
    answers()
    with monkeypatch.context() as later:
        advance(later, checkpoints.LEASE_SECONDS + 1)
        successor, _ = claim(owner)
    # The first owner's clock is late: its lease has not ended yet.
    assert owner.active()
    with pytest.raises(checkpoints.CheckpointError, match="ownership_lost"):
        checkpoints.renew(owner, 120)
    assert not owner.active()
    assert store.get(checkpoints._key(owner.session_id)) == successor.expected


def test_an_outage_is_logged_once(store, monkeypatch, caplog):
    fences = {}
    for session in (str(uuid.uuid4()), str(uuid.uuid4())):
        fences[session], _ = checkpoints.begin_runtime(session, "", TICKET, TAB, BUILD)
    answers = failing(monkeypatch, store, lands=False)
    for session, fence in fences.items():
        with pytest.raises(TimeoutError):
            checkpoints.renew_runtime(session, fence)
    answers()
    for session, fence in fences.items():
        assert checkpoints.renew_runtime(session, fence) > 0
        checkpoints.forget_runtime(session)
    messages = [record.getMessage() for record in caplog.records]
    assert len([m for m in messages if "does not answer" in m]) == 1
    assert len([m for m in messages if "answers again" in m]) == 1


def test_live_lease_prevents_takeover_and_renewal_writes_only_the_head(
    store, monkeypatch
):
    owner = new_owner()
    checkpoints.publish(owner, b"x" * 100_000, 120)
    with pytest.raises(checkpoints.CheckpointError, match="ownership_busy"):
        claim(owner)
    old_data = owner.head["checkpoint"]
    writes = []
    exchange = store.compare_exchange

    def observe(key, expected, value, ttl):
        writes.append(len(value))
        return exchange(key, expected, value, ttl)

    monkeypatch.setattr(store, "compare_exchange", observe)
    checkpoints.renew(owner, 120)
    assert owner.head["checkpoint"] == old_data
    assert len(writes) == 1
    assert writes[0] < checkpoints.HEAD_LIMIT


def test_missing_or_corrupt_blob_never_claims_a_checkpoint(store):
    owner = new_owner()
    checkpoints.publish(owner, b"data", 120, release=True)
    store.set(owner.head["checkpoint"], b"corrupt", 120)
    with pytest.raises(checkpoints.CheckpointError, match="checkpoint_unavailable"):
        claim(owner)
    assert store.get(checkpoints._key(owner.session_id)) == owner.expected


def test_reads_and_snapshot_size_are_bounded(store, monkeypatch):
    owner = new_owner()
    monkeypatch.setattr(
        _sessions,
        "_settings",
        _sessions.Settings(backend="store", keys=(b"key" * 16,), max_state_bytes=16),
    )
    with pytest.raises(checkpoints.CheckpointError, match="checkpoint_too_large"):
        checkpoints.publish(owner, b"x" * 17, 120)
    key = checkpoints._key(owner.session_id)
    store.set(key, b"x" * (checkpoints.HEAD_LIMIT + 1), 120)
    with pytest.raises(ValueError, match="budget"):
        claim(owner)


def test_an_entry_replaced_as_it_is_read_is_read_whole(store):
    """Heads of two lengths replace each other, as renewals and claims do:
    each read gives one or the other, never the start of the longer."""
    key = checkpoints._key(str(uuid.uuid4()))
    values = (b"a" * 400, b"b" * 700)
    store.set(key, values[0], 120)
    stop = threading.Event()

    def replace():
        while not stop.is_set():
            for value in values:
                store.set(key, value, 120)

    writer = threading.Thread(target=replace)
    writer.start()
    try:
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            assert store.get_bounded(key, checkpoints.HEAD_LIMIT) in values
    finally:
        stop.set()
        writer.join(10)
    assert store.get_bounded(checkpoints._key(str(uuid.uuid4())), 10) is None


def test_a_paused_process_cannot_renew_after_its_local_deadline(store, monkeypatch):
    owner = new_owner()
    advance(monkeypatch, 41)
    with pytest.raises(checkpoints.CheckpointError, match="ownership_expired"):
        checkpoints.renew(owner, 120)


def test_sweep_removes_expired_data_and_head_but_preserves_live_sessions(
    store, monkeypatch
):
    expired = new_owner()
    checkpoints.publish(expired, b"expired", 120, release=True)
    advance(monkeypatch, 121)
    live = new_owner()
    checkpoints.publish(live, b"live", 120, release=True)
    store.sweep()
    assert store.get(checkpoints._key(expired.session_id)) is None
    assert store.get(expired.head["checkpoint"]) is None
    assert claim(live)[1] == b"live"


def test_the_store_is_swept_again_until_stopped(monkeypatch):
    sweeps = []
    stop = threading.Event()

    # pylint: disable-next=abstract-method
    class Counting(_sessions._Store):
        def sweep(self):
            sweeps.append(time.monotonic())
            if len(sweeps) == 3:
                stop.set()
            if len(sweeps) == 1:
                raise OSError("unreachable")

    monkeypatch.setattr(_sessions, "SWEEP_INTERVAL", 0.01)
    worker = threading.Thread(target=_sessions._sweep_until, args=(Counting(), stop))
    worker.start()
    worker.join(5)
    assert not worker.is_alive()
    assert len(sweeps) == 3


def test_conditional_gc_cannot_delete_a_renewed_head(store):
    owner = new_owner()
    old = owner.expected
    checkpoints.renew(owner, 120)
    path = store._path(checkpoints._key(owner.session_id))
    assert not store._client.compare_delete(path, old)
    assert store.get(checkpoints._key(owner.session_id)) == owner.expected


def test_a_storage_stall_during_the_data_write_publishes_no_head(store, monkeypatch):
    """A write that outlives the local lease must not be followed by a head
    update: the previous complete checkpoint stays current (S-25, R-13)."""
    owner = new_owner()
    checkpoints.publish(owner, b"complete", 120)
    before = store.get_bounded(checkpoints._key(owner.session_id), 1 << 20)
    original = store.set

    def stalled(key, value, ttl):
        original(key, value, ttl)
        # The data object landed, but far too late: the lease is gone.
        advance(monkeypatch, checkpoints.LOCAL_LEASE_SECONDS + 1)

    monkeypatch.setattr(store, "set", stalled)
    with pytest.raises(checkpoints.CheckpointError, match="ownership_expired"):
        checkpoints.publish(owner, b"late", 120)
    assert store.get_bounded(checkpoints._key(owner.session_id), 1 << 20) == before
    assert not owner.active()
    with pytest.raises(checkpoints.CheckpointError, match="ownership_expired"):
        checkpoints.renew(owner, 120)
    # A successor still reads the complete checkpoint, once the lease lapses.
    advance(monkeypatch, checkpoints.LEASE_SECONDS + 1)
    successor, payload = claim(owner)
    assert payload == b"complete"
    assert successor.fence == owner.fence + 1


def test_sweep_keeps_an_entry_rewritten_after_it_read_the_expired_one(
    store, monkeypatch
):
    """A session entry written again between the sweep's read and its delete
    stays in the store: the delete is conditional on the entry it read."""
    key = f"{_sessions._SESSION}:a-session"

    def write(ttl):
        store.set(key, _sessions._seal(key, {"session": "a-session"}, b"", ttl), ttl)

    write(60)
    advance(monkeypatch, 61)
    client = store._client

    class Rewriting:
        def __getattr__(self, name):
            return getattr(client, name)

        def read_range(self, path, start, end):
            envelope = client.read_range(path, start, end)
            if path.startswith(f"{_sessions._SESSION}/"):
                write(60 + 61)
            return envelope

    monkeypatch.setattr(store, "_client", Rewriting())
    store.sweep()
    monkeypatch.setattr(store, "_client", client)
    assert store.get(key) is not None
