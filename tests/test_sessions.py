# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Durable sessions (docs/specs/speci_issue_6602.md): what travels to a store
and back, `bn.ext.sessions`, `AppTest.resume()`, the signed entries, the
options and their errors. The server's side is in test_sessions_server.py,
and a reloaded page in a browser in test_sessions_browser.py."""

import json
import logging
import math
import pickle
import threading
import time
import uuid
import zlib

import pytest

from blitnoi import _config, _sessions
from blitnoi._state import SessionState
from blitnoi.errors import StreamlitAPIException
from blitnoi.testing.v1 import AppTest

KEY = "s" * 40


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    """Each test with the default options, Streamlit's behavior."""
    _config._reset()
    monkeypatch.setattr(_sessions, "_settings", _sessions.Settings())
    monkeypatch.setattr(_sessions, "_store", None)
    monkeypatch.setattr(_sessions, "_warned", set())
    yield
    _config._reset()


def option(key: str, value) -> None:
    _config._ensure_loaded()
    _config._set_option(key, value, _config._USER_DEFINED)


APP = """
import blitnoi as bn

bn.ext.sessions.exclude("conn")
had_conn = "conn" in bn.session_state
bn.session_state.setdefault("count", 0)
bn.session_state.setdefault("conn", "live")
if "fn" not in bn.session_state:
    bn.session_state.fn = lambda: None

@bn.ext.sessions.on_resume
def rebuild():
    bn.session_state.conn = "rebuilt"
    bn.session_state.rebuilds = bn.session_state.get("rebuilds", 0) + 1

name = bn.text_input("Name", key="name")
level = bn.slider("Level", 0, 10, 3)
if bn.button("Add"):
    bn.session_state.count += 1
bn.text(f"resumed={bn.ext.sessions.resumed} had_conn={had_conn}")
bn.text(f"count={bn.session_state.count} name={name} level={level}")
"""


def texts(at: AppTest) -> list[str]:
    return [text.value for text in at.text]


# What travels (FR-4, FR-5, FR-6; AC-4, AC-5).


def test_a_resumed_session_keeps_its_values_and_rebuilds_the_rest(caplog):
    at = AppTest.from_string(APP).run()
    at.text_input(key="name").input("Ada").run()
    at.slider[0].set_value(7).run()
    at.button[0].click().run()
    assert texts(at)[1] == "count=1 name=Ada level=7"

    with caplog.at_level(logging.WARNING, logger="blitnoi._sessions"):
        at.resume()
    # The widget values, keyed or not, and the session's own values come
    # back; the excluded key does not, and on_resume rebuilt it.
    assert texts(at) == ["resumed=True had_conn=False", "count=1 name=Ada level=7"]
    assert at.session_state.conn == "rebuilt"
    assert at.session_state.rebuilds == 1
    # The unpicklable value was left behind, with one warning naming it.
    warnings = [r.getMessage() for r in caplog.records if "fn" in r.getMessage()]
    assert len(warnings) == 1
    assert 'st.session_state["fn"] cannot be persisted' in warnings[0]

    # `resumed` is True in exactly one run, and on_resume ran once.
    at.run()
    assert texts(at)[0] == "resumed=False had_conn=True"
    assert at.session_state.rebuilds == 1
    # A click lasts one run: it did not come back with the resume.
    assert texts(at)[1] == "count=1 name=Ada level=7"


def test_the_widgets_of_a_resumed_session_are_sent_their_values():
    at = AppTest.from_string(APP).run()
    at.text_input(key="name").input("Ada").run()
    at.resume()
    # A reloaded page starts empty: the value comes with the element.
    [delta] = [
        message.delta
        for message in at._last_messages
        if message.WhichOneof("type") == "delta"
        and message.delta.new_element.WhichOneof("type") == "text_input"
    ]
    assert delta.new_element.text_input.set_value
    assert delta.new_element.text_input.value == "Ada"
    at.run()
    [delta] = [
        message.delta
        for message in at._last_messages
        if message.WhichOneof("type") == "delta"
        and message.delta.new_element.WhichOneof("type") == "text_input"
    ]
    assert not delta.new_element.text_input.set_value


def test_include_keeps_only_the_keys_it_names():
    at = AppTest.from_string(
        """
import blitnoi as bn

bn.ext.sessions.include("kept")
bn.text(f"{bn.session_state.get('kept')} {bn.session_state.get('dropped')}")
bn.session_state.kept = 1
bn.session_state.dropped = 2
"""
    ).run()
    assert texts(at) == ["None None"]
    at.resume()
    assert texts(at) == ["1 None"]


def test_include_and_exclude_in_one_app_raise():
    at = AppTest.from_string(
        """
import blitnoi as bn

bn.ext.sessions.include("a")
bn.ext.sessions.exclude("b")
"""
    ).run()
    assert at.exception[0].message == (
        "Use either sessions.include() or sessions.exclude(), not both."
    )
    assert at.exception[0].stack_trace  # an error of the script


def test_query_parameters_come_back_with_the_session():
    at = AppTest.from_string(
        """
import blitnoi as bn

if "page" not in bn.query_params:
    bn.query_params["page"] = "2"
bn.text(bn.query_params["page"])
"""
    ).run()
    assert at.query_params == {"page": "2"}
    at.query_params = {}
    at.resume()
    assert texts(at) == ["2"]
    assert at.query_params == {"page": "2"}


def test_an_exception_in_on_resume_is_an_error_of_the_script():
    at = AppTest.from_string(
        """
import blitnoi as bn

@bn.ext.sessions.on_resume
def rebuild():
    raise RuntimeError("no connection")

bn.text("after")
"""
    ).run()
    assert texts(at) == ["after"]
    at.resume()
    assert at.exception[0].message == "no connection"
    assert texts(at) == []


def test_strict_raises_for_a_value_that_cannot_travel():
    option("blitnoi.sessions.strict", True)
    at = AppTest.from_string(
        """
import blitnoi as bn

bn.session_state.fn = lambda: None
"""
    ).run()
    with pytest.raises(StreamlitAPIException) as raised:
        at.resume()
    assert raised.value.error_id == "session-state-unserializable"
    assert str(raised.value).startswith('st.session_state["fn"] cannot be persisted:')
    assert 'bn.ext.sessions.exclude("fn")' in str(raised.value)


def test_evict_needs_a_store_and_writes_nothing_under_app_test(monkeypatch):
    at = AppTest.from_string(
        """
import blitnoi as bn

bn.session_state.fn = lambda: None
if bn.button("Leave"):
    bn.ext.sessions.evict()
    bn.text("left")
"""
    ).run()
    at.button[0].click().run()
    assert at.exception[0].message == (
        'bn.ext.sessions.evict() needs blitnoi.sessions.backend = "store".'
    )
    monkeypatch.setattr(_sessions, "_settings", _sessions.Settings(backend="store"))
    at.button[0].click().run()
    assert texts(at) == ["left"]
    monkeypatch.setattr(
        _sessions, "_settings", _sessions.Settings(backend="store", strict=True)
    )
    at.button[0].click().run()
    assert at.exception[0].message.startswith(
        'st.session_state["fn"] cannot be persisted:'
    )


def test_the_api_needs_a_script_run():
    import blitnoi as bn

    with pytest.raises(StreamlitAPIException) as raised:
        bn.ext.sessions.on_resume(lambda: None)
    assert raised.value.error_id == "session-on-resume-context"
    assert str(raised.value) == (
        "bn.ext.sessions.on_resume() must be called from the app script."
    )
    with pytest.raises(StreamlitAPIException) as raised:
        bn.ext.sessions.exclude("a")
    assert raised.value.error_id == "session-persist-policy"
    assert bn.ext.sessions.resumed is False
    with pytest.raises(AttributeError):
        bn.ext.sessions.nothing  # noqa: B018


# Entries (FR-10; AC-10).


@pytest.fixture
def signed(monkeypatch):
    monkeypatch.setattr(
        _sessions,
        "_settings",
        _sessions.Settings(backend="store", keys=(KEY.encode(),)),
    )


def test_an_entry_is_opened_only_with_its_key_and_signature(signed, monkeypatch):
    entry = _sessions._seal("session:a", {"user": {}}, b"payload" * 2000, 60)
    header, payload = _sessions._open("session:a", entry)
    assert header == {"user": {}}
    assert payload == b"payload" * 2000
    # Compressed, since that is worth it.
    assert len(entry) < 2000
    # Another key of the store, or another byte, and it is refused.
    with pytest.raises(_sessions._Rejected) as rejected:
        _sessions._open("session:b", entry)
    assert rejected.value.reason == "signature"
    with pytest.raises(_sessions._Rejected):
        _sessions._open("session:a", entry[:-1] + b"x")
    with pytest.raises(_sessions._Rejected) as rejected:
        _sessions._open("session:a", b"not an entry")
    assert rejected.value.reason == "invalid"
    # Rotating: signed with the new key, read with either.
    rotated = _sessions.Settings(
        backend="store", keys=(("n" * 40).encode(), KEY.encode())
    )
    monkeypatch.setattr(_sessions, "_settings", rotated)
    assert _sessions._open("session:a", entry) is not None


def test_an_expired_entry_reads_as_missing(signed):
    entry = _sessions._seal("session:a", {}, b"", 0.01)
    time.sleep(0.02)
    assert _sessions._open("session:a", entry) is None


@pytest.mark.parametrize("compressed", [False, True])
def test_read_limits_apply_to_uncompressed_state(signed, monkeypatch, compressed):
    payload = b"x" * 8192
    if not compressed:
        monkeypatch.setattr(_sessions, "_COMPRESS_ABOVE", len(payload))
    entry = _sessions._seal("session:a", {}, payload, 60)
    monkeypatch.setattr(
        _sessions,
        "_settings",
        _sessions.dataclasses.replace(
            _sessions.settings(), max_state_bytes=len(payload)
        ),
    )
    assert _sessions._open("session:a", entry) == ({}, payload)
    monkeypatch.setattr(
        _sessions,
        "_settings",
        _sessions.dataclasses.replace(
            _sessions.settings(), max_state_bytes=len(payload) - 1
        ),
    )
    with pytest.raises(_sessions._Rejected, match="too_large"):
        _sessions._open("session:a", entry)


@pytest.mark.parametrize(
    "changes",
    [
        {"flags": 2},
        {"meta_length": 10000},
        {"written_at": math.nan},
        {"expires_at": math.nan},
        {"expires_at": math.inf},
        {"flags": 1, "payload": zlib.compress(b"state")[:-1]},
        {"flags": 1, "payload": zlib.compress(b"state") + b"extra"},
    ],
)
def test_malformed_envelopes_are_rejected_before_unpickling(signed, changes):
    fields = {
        "written_at": time.time(),
        "expires_at": time.time() + 60,
        "flags": 0,
        "meta_length": 2,
        "payload": b"state",
    }
    fields.update(changes)
    raw = (
        _sessions._HEADER.pack(
            _sessions._MAGIC,
            bytes(32),
            fields["written_at"],
            fields["expires_at"],
            fields["flags"],
            fields["meta_length"],
        )
        + b"{}"
        + fields["payload"]
    )
    signature = _sessions._signature(KEY.encode(), "session:a", raw[36:])
    entry = raw[:4] + signature + raw[36:]
    with pytest.raises(_sessions._Rejected, match="invalid"):
        _sessions._open("session:a", entry)


@pytest.mark.parametrize("reason", ["identity", "version"])
def test_rejected_viewer_or_version_never_decompresses(signed, monkeypatch, reason):
    monkeypatch.setattr(_sessions, "_fingerprint", "v1")
    header = {"user": {"email": "owner"}, "app": "v1"}
    viewer = {"email": "other"} if reason == "identity" else header["user"]
    if reason == "version":
        header["app"] = "v0"
    entry = _sessions._seal("session:a", header, b"x" * 8192, 60)
    monkeypatch.setattr(zlib, "decompressobj", lambda: pytest.fail("decompressed"))
    with pytest.raises(_sessions._Rejected, match=reason):
        _sessions._open("session:a", entry, viewer=viewer)


@pytest.mark.parametrize(
    ("changes", "accepted"),
    [
        ({"name": "Ada Lovelace", "roles": ["analyst"]}, True),
        ({"_sign_in": "new-sign-in", "email": "new@example.org"}, True),
        ({"provider": "ldap"}, False),
        ({"sub": "another-account"}, False),
        ({"_sign_in": None, "sub": "another-account"}, False),
        ({"_sign_in": None, "roles": ["analyst"]}, True),
    ],
)
def test_stored_managed_sessions_match_the_stable_account(
    signed, monkeypatch, changes, accepted
):
    monkeypatch.setattr(_sessions, "_fingerprint", "v1")
    saved = {
        "_sign_in": "previous-sign-in",
        "provider": "password",
        "sub": "account-id",
        "name": "Ada",
        "roles": [],
    }
    header = {"user": saved, "app": "v1"}
    payload = b"x" * 8192
    entry = _sessions._seal("session:a", header, payload, 60)
    viewer = {**saved, **changes}
    if accepted:
        assert _sessions._open("session:a", entry, viewer=viewer) == (header, payload)
    else:
        monkeypatch.setattr(zlib, "decompressobj", lambda: pytest.fail("decompressed"))
        with pytest.raises(_sessions._Rejected, match="identity"):
            _sessions._open("session:a", entry, viewer=viewer)


@pytest.mark.parametrize("missing", ["_sign_in", "provider", "sub"])
@pytest.mark.parametrize("side", ["saved", "viewer", "both"])
def test_partial_or_unmanaged_identities_still_must_match_in_full(
    signed, monkeypatch, missing, side
):
    monkeypatch.setattr(_sessions, "_fingerprint", "v1")
    saved = {"_sign_in": "sign-in", "provider": "password", "sub": "id", "roles": []}
    viewer = {**saved, "roles": ["admin"]}
    if side in {"saved", "both"}:
        del saved[missing]
    if side in {"viewer", "both"}:
        del viewer[missing]
    entry = _sessions._seal("session:a", {"user": saved, "app": "v1"}, b"state", 60)
    with pytest.raises(_sessions._Rejected, match="identity"):
        _sessions._open("session:a", entry, viewer=viewer)


class _MemoryStore(_sessions._Store):
    def __init__(self):
        self.values = {}
        self.lock = threading.Lock()

    def get(self, key):
        return self.values.get(key)

    def get_bounded(self, key, max_bytes):
        value = self.values.get(key)
        if value is not None and len(value) > max_bytes:
            raise ValueError("state value exceeds read budget")
        return value

    def set(self, key, value, ttl):
        self.values[key] = value

    def delete(self, key):
        self.values.pop(key, None)

    def compare_exchange(self, key, expected, value, ttl):
        with self.lock:
            if self.values.get(key) != expected:
                return False
            self.values[key] = value
            return True

    def claim(self, key, value):
        with self.lock:
            if self.values.get(key) != value:
                return False
            del self.values[key]
            return True


def _store_of(kind, name):
    if kind == "memory":
        return _MemoryStore()
    return _sessions._ObjectStore(f"memory://{name}", "blitnoi.sessions.storeUrl", "t")


def test_a_claim_does_not_block_a_later_entry_of_the_session(signed, tmp_path):
    store = _store_of("object", f"claims-{tmp_path.name}")
    first = _sessions._seal("session:a", {}, b"one", 60)
    store.set("session:a", first, 60)
    assert store.claim("session:a", first)
    assert not store.claim("session:a", first)
    # Parked again, the session is a new entry, which a replica can take.
    second = _sessions._seal("session:a", {}, b"two", 60)
    store.set("session:a", second, 60)
    assert store.claim("session:a", second)
    assert store.get("session:a") is None


def test_a_claim_survives_a_failed_delete(signed, tmp_path):
    # Deleting the entry fails once the claim is written: the claim still
    # holds, for this attempt, and no other attempt takes the entry again.
    store = _store_of("object", f"claim-delete-{tmp_path.name}")
    entry = _sessions._seal("session:a", {}, b"one", 3600)
    store.set("session:a", entry, 3600)

    def unavailable(key):
        raise OSError("the store is down")

    store.delete = unavailable
    assert store.claim("session:a", entry)
    del store.delete
    assert not store.claim("session:a", entry)
    # The claim lasts as long as the entry it guards.
    (claim,) = store._client.list(f"{_sessions._CLAIM}/")
    expires_at = _sessions._expiry_of(bytes(store._client.read(claim)))
    assert expires_at > time.time() + 3000


@pytest.mark.parametrize("saved", [{"values": []}, {"forms": [None]}, {"key_to_id": 1}])
def test_invalid_snapshot_does_not_publish_partial_state(signed, monkeypatch, saved):
    from blitnoi import _runner

    session_id = "invalid-snapshot"
    previous = SessionState()
    monkeypatch.setitem(_runner._sessions, session_id, previous)
    with pytest.raises(_sessions._Rejected, match="invalid"):
        _sessions.install_saved(session_id, saved, "")
    assert _runner._sessions[session_id] is previous
    assert _sessions.begin_run(session_id) is None


# Checkpoints of the session protocol, which carry the state (FR-3, FR-6).

TICKET, TAB, BUILD = "ticket", "tab", "build"


def _in_runtime(monkeypatch, tmp_path, store, state) -> str:
    """A new session of the session protocol whose state is `state`, in a
    process whose store is `store`; its ID."""
    from blitnoi import _runner

    script = tmp_path / "app.py"
    script.write_text("", encoding="utf-8")
    monkeypatch.setattr(_sessions, "_store", store)
    monkeypatch.setattr(_sessions, "_script_path", str(script))
    monkeypatch.setattr(_sessions, "_fingerprint", "v1")
    session_id = f"s1.{uuid.uuid4()}"
    monkeypatch.setitem(_runner._sessions, session_id, state)
    monkeypatch.setitem(_runner._pages, session_id, None)
    return session_id


@pytest.mark.parametrize("provider", [None, "password", "ldap"])
def test_evict_and_resume_through_a_checkpoint(signed, monkeypatch, tmp_path, provider):
    from blitnoi import _runner
    from blitnoi import _session_checkpoints as checkpoints

    state = SessionState()
    state._old_state["answer"] = 42
    store = _MemoryStore()
    session_id = _in_runtime(monkeypatch, tmp_path, store, state)
    owner = {"email": "ada@example.com"}
    if provider is not None:
        owner.update(
            {"_sign_in": "old-sign-in", "provider": provider, "sub": "ada", "roles": []}
        )
    viewer = json.dumps(owner)
    fence, _ = checkpoints.begin_runtime(session_id, viewer, TICKET, TAB, BUILD)
    assert checkpoints.save_runtime(session_id, fence, b"page", True, 60) > 0
    checkpoints.forget_runtime(session_id)
    del _runner._sessions[session_id]
    # Another viewer: refused, before anything is unpickled, and kept for
    # the rightful one (FR-9, AC-9).
    with monkeypatch.context() as patch:
        patch.setattr(pickle, "loads", lambda *_: pytest.fail("unpickled"))
        with pytest.raises(checkpoints.CheckpointError, match="identity"):
            checkpoints.restore_runtime(
                session_id, '{"email": "eve@example.com"}', TICKET, TAB, BUILD
            )
    if provider is not None:
        # The account stayed the same, but its current sign-in and roles
        # differ from the identity saved in the signed checkpoint.
        viewer = json.dumps({**owner, "_sign_in": "new-sign-in", "roles": ["analyst"]})
    protocol, _, _, page = checkpoints.restore_runtime(
        session_id, viewer, TICKET, TAB, BUILD
    )
    assert protocol == b"page"
    assert page == ""
    assert _runner._sessions.pop(session_id)["answer"] == 42
    _runner._pages.pop(session_id, None)
    # Claimed: another replica does not resume it too.
    with pytest.raises(checkpoints.CheckpointError, match="ownership_busy"):
        checkpoints.restore_runtime(session_id, viewer, TICKET, TAB, BUILD)
    checkpoints.forget_runtime(session_id)
    assert _sessions.begin_run(session_id) is not None
    assert _sessions.begin_run(session_id) is None


def test_a_state_too_large_ends_the_session(signed, monkeypatch, tmp_path, caplog):
    from blitnoi import _session_checkpoints as checkpoints

    state = SessionState()
    state._old_state["big"] = "x" * 1000
    store = _MemoryStore()
    session_id = _in_runtime(monkeypatch, tmp_path, store, state)
    monkeypatch.setattr(
        _sessions,
        "_settings",
        _sessions.Settings(backend="store", keys=(KEY.encode(),), max_state_bytes=64),
    )
    fence, _ = checkpoints.begin_runtime(session_id, "{}", TICKET, TAB, BUILD)
    with (
        caplog.at_level(logging.WARNING, logger="blitnoi._session_checkpoints"),
        pytest.raises(checkpoints.CheckpointError) as raised,
    ):
        checkpoints.save_runtime(session_id, fence, b"page", True, 60)
    checkpoints.forget_runtime(session_id)
    reason, size = raised.value.args
    assert reason == "checkpoint_too_large"
    assert size > 1000
    assert not [key for key in store.values if key.startswith(checkpoints.DATA)]
    assert "blitnoi.sessions.maxStateBytes (64)" in caplog.text
    # The session ends: its on_end functions ran, once.
    assert session_id in _sessions._ended


def test_a_failed_eviction_leaves_the_session_s_end_to_come(
    signed, monkeypatch, tmp_path
):
    from blitnoi import _session_checkpoints as checkpoints

    class _FailingStore(_MemoryStore):
        def set(self, key, value, ttl):
            raise ConnectionError("redis is away")

    session_id = _in_runtime(monkeypatch, tmp_path, _FailingStore(), SessionState())
    fence, _ = checkpoints.begin_runtime(session_id, "{}", TICKET, TAB, BUILD)
    with pytest.raises(ConnectionError):
        checkpoints.save_runtime(session_id, fence, b"page", True, 60)
    checkpoints.forget_runtime(session_id)
    # The on_end functions ran for an end that did not come: the session
    # goes on, and they run again when it does end, rather than never.
    assert session_id not in _sessions._ended


# Options (FR-11, FR-12; AC-12).


def test_the_defaults_change_nothing(tmp_path):
    script = tmp_path / "app.py"
    script.write_text("", encoding="utf-8")
    assert _sessions.configure(str(script)) == (120.0, None)


def test_the_ttl_follows_streamlit_unless_set(tmp_path):
    script = tmp_path / "app.py"
    script.write_text("", encoding="utf-8")
    option("server.disconnectedSessionTTL", 30)
    assert _sessions.configure(str(script))[0] == 30.0
    option("blitnoi.sessions.disconnectedTtl", 3600.0)
    assert _sessions.configure(str(script))[0] == 3600.0
    option("blitnoi.sessions.disconnectedTtl", 0.0)
    assert _sessions.configure(str(script))[0] == 0.0


@pytest.mark.parametrize(
    ("options", "message", "error_id"),
    [
        (
            {"blitnoi.sessions.disconnectedTtl": -1.0},
            "blitnoi.sessions.disconnectedTtl must be zero or positive.",
            "session-ttl-invalid",
        ),
        (
            {"blitnoi.sessions.backend": "disk"},
            (
                'Invalid value for blitnoi.sessions.backend: "disk". Expected one of: '
                '"memory", "store".'
            ),
            "session-backend-invalid",
        ),
        (
            {"blitnoi.sessions.backend": "store"},
            (
                'blitnoi.sessions.backend is "store" but blitnoi.sessions.storeUrl is not '
                "set, and the cache has no store to share."
            ),
            "cache-redis-url-missing",
        ),
        (
            {
                "blitnoi.sessions.backend": "store",
                "blitnoi.sessions.storeUrl": "memory://t",
            },
            (
                "blitnoi.sessions.namespace must be set, or blitnoi.cache.namespace, when "
                "sessions go to a store: it keeps apart the apps that use the same store."
            ),
            "cache-namespace-missing",
        ),
        (
            {
                "blitnoi.sessions.backend": "store",
                "blitnoi.sessions.storeUrl": "memory://t",
                "blitnoi.sessions.namespace": "app",
            },
            (
                "blitnoi.sessions.signingKey must be set, or blitnoi.cache.signingKey, when "
                "sessions go to a store, so that Blitnoï only unpickles states it wrote. "
                "Set it to a random string of at least 32 characters."
            ),
            "cache-signing-key-missing",
        ),
        (
            {
                "blitnoi.sessions.backend": "store",
                "blitnoi.sessions.storeUrl": "memory://t",
                "blitnoi.sessions.namespace": "app",
                "blitnoi.sessions.signingKey": "short",
            },
            "blitnoi.sessions.signingKey must be at least 32 characters long.",
            "cache-signing-key-too-short",
        ),
        (
            {
                "blitnoi.sessions.backend": "store",
                "blitnoi.sessions.storeUrl": "ftp://host",
                "blitnoi.sessions.namespace": "app",
                "blitnoi.sessions.signingKey": KEY,
            },
            (
                "blitnoi.sessions.storeUrl must start with redis://, rediss://, unix://, "
                's3://, file:// or memory://, not "ftp".'
            ),
            "cache-redis-url-invalid",
        ),
    ],
)
def test_a_wrong_configuration_is_refused(tmp_path, options, message, error_id):
    script = tmp_path / "app.py"
    script.write_text("", encoding="utf-8")
    for key, value in options.items():
        option(key, value)
    with pytest.raises(StreamlitAPIException) as raised:
        _sessions.configure(str(script))
    assert str(raised.value) == message
    assert raised.value.error_id == error_id


def test_the_store_and_its_keys_default_to_the_cache(tmp_path):
    script = tmp_path / "app.py"
    script.write_text("", encoding="utf-8")
    option("blitnoi.sessions.backend", "store")
    option("blitnoi.cache.backend", "objectstore")
    option("blitnoi.cache.objectStoreUrl", "memory://shared")
    option("blitnoi.cache.namespace", "sales")
    option("blitnoi.cache.signingKey", KEY)
    option("blitnoi.sessions.evictAfter", 30.0)
    assert _sessions.configure(str(script)) == (120.0, (True, 30.0))
    assert _sessions.settings().namespace == "sales"
    assert _sessions.settings().keys == (KEY.encode(),)
    assert "memory://shared" in _sessions._store.where


# The start and the end of a session (docs/specs/speci_issue_7688.md, FR-1
# to FR-5; AC-1, AC-3, AC-6).

HOOKS = """
import blitnoi as bn

@bn.ext.sessions.on_start
def arrive():
    bn.session_state.starts = bn.session_state.get("starts", 0) + 1
    bn.session_state.ending_at_start = bn.ext.sessions.ending

@bn.ext.sessions.on_end
def leave():
    with open(bn.session_state.marker, "a") as marker:
        marker.write(f"{bn.ext.sessions.ending} starts={bn.session_state.starts}\\n")
    bn.text("never shown")

@bn.ext.sessions.on_end
def leave_badly():
    raise RuntimeError("boom")

bn.session_state.setdefault("marker", __args[0])
bn.text(f"starts={bn.session_state.starts}")
"""


def hooked(marker) -> AppTest:
    at = AppTest.from_string(HOOKS)
    at.args = (str(marker),)
    return at


def test_on_start_runs_once_per_session(tmp_path):
    marker = tmp_path / "ended"
    at = hooked(marker).run()
    assert at.session_state.starts == 1
    assert at.session_state.ending_at_start is None
    at.run()
    at.run()
    assert at.session_state.starts == 1
    # Another session starts on its own.
    other = hooked(marker).run()
    assert other.session_state.starts == 1
    assert at.session_state.starts == 1


def test_on_end_runs_when_the_test_ends_the_session(tmp_path, caplog):
    import gc  # noqa: PLC0415

    marker = tmp_path / "ended"
    at = hooked(marker).run()
    at.run()
    assert not marker.exists()
    with caplog.at_level(logging.ERROR, logger="blitnoi._sessions"):
        at = None
        gc.collect()
        deadline = time.monotonic() + 15
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
    assert marker.read_text(encoding="utf-8") == "closed starts=1\n"
    # The function that raised was logged with the session's ID, and the
    # other one ran all the same (AC-3).
    assert any(
        "leave_badly" in r.getMessage() and "raised" in r.getMessage()
        for r in caplog.records
    )


def test_the_hooks_need_a_script_run():
    import blitnoi as bn

    with pytest.raises(StreamlitAPIException) as raised:
        bn.ext.sessions.on_start(lambda: None)
    assert raised.value.error_id == "session-on-start-context"
    with pytest.raises(StreamlitAPIException) as raised:
        bn.ext.sessions.on_end(lambda: None)
    assert raised.value.error_id == "session-on-end-context"
    assert bn.ext.sessions.ending is None


def test_a_hook_takes_a_function():
    at = AppTest.from_string(
        "import blitnoi as bn\nbn.ext.sessions.on_start(3)\n"
    ).run()
    assert at.exception
    assert "takes a function" in at.exception[0].value


# A guard before the callbacks (docs/specs/session_guard.md, FR-1 to FR-6;
# AC-1 to AC-6).

GUARDED = """
import blitnoi as bn

@bn.ext.sessions.guard
def still_allowed():
    bn.session_state.log.append("guard")
    mode = bn.session_state.get("mode")
    if mode == "end":
        bn.ext.sessions.end()
    elif mode == "stop":
        bn.stop()
    elif mode == "raise":
        raise RuntimeError("no longer allowed")
    elif mode == "rerun":
        bn.rerun()

bn.session_state.setdefault("log", [])

def act():
    bn.session_state.log.append("click")

bn.button("Act", key="act", on_click=act)

@bn.fragment
def part():
    bn.button("Inside", key="inside", on_click=act)

part()
bn.session_state.log.append("script")
"""


def test_a_guard_runs_before_the_callbacks_and_not_in_the_first_run():
    at = AppTest.from_string(GUARDED).run()
    assert at.session_state.log == ["script"]
    at.button(key="act").click().run()
    assert at.session_state.log == ["script", "guard", "click", "script"]


def test_a_guard_runs_before_a_fragment_s_callbacks():
    at = AppTest.from_string(GUARDED).run()
    at.session_state.log = []
    at.button(key="inside").click().run()
    assert at.session_state.log[:2] == ["guard", "click"]


@pytest.mark.parametrize("mode", ["end", "stop"])
def test_a_guard_that_ends_or_stops_runs_no_callback(mode):
    at = AppTest.from_string(GUARDED).run()
    at.session_state.mode = mode
    at.session_state.log = []
    at.button(key="act").click().run()
    assert at.session_state.log == ["guard"]
    assert not at.exception


def test_a_guard_that_raises_fails_closed():
    at = AppTest.from_string(GUARDED).run()
    at.session_state.mode = "raise"
    at.session_state.log = []
    at.button(key="act").click().run()
    assert at.session_state.log == ["guard"]
    assert "no longer allowed" in at.exception[0].value


def test_a_guard_cannot_rerun():
    at = AppTest.from_string(GUARDED).run()
    at.session_state.mode = "rerun"
    at.session_state.log = []
    at.button(key="act").click().run()
    assert at.session_state.log == ["guard"]
    assert at.exception[0].value.startswith("st.rerun() cannot be called")


def test_a_guard_needs_a_script_run_and_a_function():
    import blitnoi as bn

    with pytest.raises(StreamlitAPIException) as raised:
        bn.ext.sessions.guard(lambda: None)
    assert raised.value.error_id == "session-guard-context"
    at = AppTest.from_string("import blitnoi as bn\nbn.ext.sessions.guard(3)\n").run()
    assert "takes a function" in at.exception[0].value
