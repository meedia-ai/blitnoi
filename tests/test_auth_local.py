# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Signing in with managed passwords (docs/specs/speci_issue_8518.md): the
user store, hashing, the password policy, throttling, links, the sign-ins
the server can end, account management, the audit log and the errors."""

import concurrent.futures
import logging
import re
import stat
import sys
import threading
import time

import pytest

from blitnoi import _auth, _auth_local, _blitnoi, _config
from blitnoi._auth_store import SqlAlchemyStore, SqliteStore
from blitnoi.errors import StreamlitAPIException

PASSWORD = "a rather long passphrase"


def option(key: str, value) -> None:
    _config._ensure_loaded()
    _config._set_option(key, value, _config._USER_DEFINED)


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    """Each test with the "password" provider, cheap hashes, and a store in
    memory."""
    _config._reset()
    option("blitnoi.auth.providers", ["password"])
    option("blitnoi.users.hashMemory", 8192)
    option("blitnoi.users.hashTime", 1)
    monkeypatch.setattr(_auth_local, "_store", SqliteStore(":memory:"))
    monkeypatch.setattr(_auth_local, "_dummy_hash", None)
    monkeypatch.setattr(_auth_local, "_sign_in_counts", {})
    monkeypatch.setattr(_auth_local, "_throttled", 0)
    monkeypatch.setattr(_auth_local, "_ldap_seconds", 0.0)
    yield
    _config._reset()


def account(username="alice", password=PASSWORD, **fields):
    user = _auth_local.users.create(username, **fields)
    if password:
        key, _ = _auth_local.normalize_username(username)
        _auth_local.set_password(key, password)
    return user


def error_id(raised) -> str:
    return raised.value.error_id


# The store.


@pytest.fixture(params=["sqlite", "sqlalchemy"])
def store(request, tmp_path):
    if request.param == "sqlite":
        opened = SqliteStore(tmp_path / "users.db")
    else:
        pytest.importorskip("sqlalchemy")
        opened = SqlAlchemyStore(f"sqlite:///{tmp_path / 'shared.db'}")
    yield opened
    opened.close()


def record(key="alice", **fields):
    return {**_auth_local._new_account(key, key.title(), "password", 1.0), **fields}


def test_a_store_keeps_accounts_by_their_normalized_username(store):
    assert store.insert(record(local_roles=["b", "a"]))
    assert not store.insert(record())
    found = store.get("alice")
    assert found["username"] == "Alice"
    assert found["local_roles"] == ["a", "b"]
    assert found["enabled"] is True
    assert found["must_change"] is False
    assert store.update("alice", {"name": "Alice Martin", "enabled": False})
    assert store.get("alice")["name"] == "Alice Martin"
    assert store.get("alice")["enabled"] is False
    assert not store.update("bob", {"name": "Bob"})
    assert [found["username_key"] for found in store.list()] == ["alice"]
    with pytest.raises(ValueError, match="not columns"):
        store.update("alice", {"username_key": "eve"})


def test_deleting_an_account_removes_its_sign_ins_links_and_counter(store):
    store.insert(record())
    store.add_sign_in("s1", "alice", 1.0, 1e12, "10.0.0.1", "browser")
    store.add_link("t1", "alice", "invite", 1e12)
    store.hit("user:alice", 5.0, 100.0)
    assert store.delete("alice")
    assert store.get_sign_in("s1") is None
    assert store.peek_link("t1", 2.0) is None
    assert store.get_counter("user:alice") is None
    assert not store.delete("alice")


def test_sign_ins_end_one_by_one_all_but_one_and_with_time(store):
    for sid in ("s1", "s2", "s3"):
        store.add_sign_in(sid, "alice", 1.0, 100.0, "10.0.0.1", "browser")
    store.add_sign_in("old", "alice", 1.0, 5.0, "", "")
    assert store.live_sign_ins(["s1", "s2", "old", "none"], 10.0) == {
        "s1": "alice",
        "s2": "alice",
    }
    assert store.count_sign_ins(10.0) == 3
    assert store.end_sign_in("s1")
    assert not store.end_sign_in("s1")
    assert store.end_sign_ins("alice", keep="s2") == 2
    assert [row["sid_hash"] for row in store.sign_ins("alice")] == ["s2"]
    store.purge(1000.0)
    assert store.sign_ins("alice") == []


def test_a_link_works_once_until_its_time_and_a_new_one_cancels_it(store):
    store.add_link("t1", "alice", "invite", 100.0)
    assert store.peek_link("t1", 50.0) == {"username_key": "alice", "kind": "invite"}
    assert store.peek_link("t1", 100.0) is None
    store.add_link("t2", "alice", "reset", 100.0)
    assert store.use_link("t1", 50.0) is None
    assert store.use_link("t2", 50.0) == {"username_key": "alice", "kind": "reset"}
    assert store.use_link("t2", 50.0) is None
    assert store.peek_link("t2", 50.0) is None


def test_a_hash_is_replaced_only_while_the_account_still_has_it(store):
    store.insert(record(password_hash="old"))
    assert not store.replace_password_hash("alice", "other", "new")
    assert store.get("alice")["password_hash"] == "old"
    assert store.replace_password_hash("alice", "old", "new")
    assert store.get("alice")["password_hash"] == "new"
    assert not store.replace_password_hash("bob", "old", "new")
    assert not store.replace_password_hash(
        "alice", "old", "newer", {"must_change": True}
    )
    assert not store.get("alice")["must_change"]
    assert store.replace_password_hash(
        "alice", "new", "newer", {"must_change": True, "password_changed_at": 7.0}
    )
    assert store.get("alice")["password_hash"] == "newer"
    assert store.get("alice")["must_change"]
    assert store.get("alice")["password_changed_at"] == 7.0


def test_a_counter_counts_within_its_window_and_locks(store):
    assert [store.hit("address:1", float(now), 60.0) for now in (0, 10, 59)] == [
        1,
        2,
        3,
    ]
    assert store.hit("address:1", 61.0, 60.0) == 1
    store.lock("address:1", 500.0)
    assert store.get_counter("address:1")["locked_until"] == 500.0
    store.clear_counter("address:1")
    assert store.get_counter("address:1") is None


def test_two_replicas_may_open_an_empty_database_at_once(tmp_path):
    pytest.importorskip("sqlalchemy")

    url = f"sqlite:///{tmp_path / 'shared.db'}"
    opened, errors = [], []

    def start():
        try:
            opened.append(SqlAlchemyStore(url))
        except Exception as error:  # noqa: BLE001
            errors.append(error)

    threads = [threading.Thread(target=start) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors, errors
    assert {replica._schema_version() for replica in opened} == {1}
    rows = opened[0]._query("SELECT * FROM blitnoi_auth_meta")
    assert rows == [{"name": "schema", "value": "1"}]
    for replica in opened:
        replica.close()


@pytest.mark.skipif(sys.platform == "win32", reason="file modes")
def test_the_sqlite_file_is_created_with_mode_0600(tmp_path):
    path = tmp_path / ".blitnoi" / "users.db"
    SqliteStore(path).close()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_a_store_written_by_a_newer_schema_is_refused(tmp_path):
    path = tmp_path / "users.db"
    opened = SqliteStore(path)
    opened._execute("UPDATE blitnoi_auth_meta SET value = '99' WHERE name = 'schema'")
    opened.close()
    with pytest.raises(RuntimeError, match="schema 99"):
        SqliteStore(path)


# Hashing and signing in.


def test_the_store_holds_an_argon2id_phc_string_and_never_the_password():
    import base64

    account()
    stored = _auth_local.store().get("alice")["password_hash"]
    assert stored.startswith("$argon2id$v=19$m=8192,t=1,p=1$")
    assert PASSWORD not in stored
    # A 16-byte random salt (FR-10).
    salt = stored.split("$")[4]
    assert len(base64.b64decode(salt + "=" * (-len(salt) % 4))) == 16


def test_a_local_sign_in_gives_the_cookie_a_small_fixed_payload():
    account(name="Alice Martin", email="alice@example.org", roles=["analyst"])
    result = _auth_local.sign_in("Alice", PASSWORD, "10.0.0.1", "browser")
    assert result.status == "ok"
    payload = _auth_local.cookie_payload(result.account, result.sid, "http://app")
    assert set(payload) == {
        "is_logged_in", "provider", "sub", "preferred_username", "sid", "iat", "exp", "origin",
    }  # fmt: skip
    assert payload["provider"] == "password"
    assert payload["sub"] == result.account["id"]
    assert payload["exp"] - payload["iat"] == 2592000
    info = _auth_local.identity(payload)
    assert info["name"] == "Alice Martin"
    assert info["email"] == "alice@example.org"
    assert info["roles"] == ["analyst"]
    assert "sid" not in info
    assert result.sid not in str(info)


def test_a_username_that_normalization_lengthens_too_much_is_refused():
    # U+FDFA is one character, and eighteen once normalized.
    with pytest.raises(StreamlitAPIException) as raised:
        _auth_local.normalize_username("\ufdfa" * 100)
    assert error_id(raised) == "auth-username-invalid"
    assert _auth_local.sign_in("\ufdfa" * 100, PASSWORD, "", "").status == "failed"


def test_a_username_is_compared_after_nfkc_and_case_folding():
    account("Élodie")
    assert _auth_local.sign_in("ÉLODIE", PASSWORD, "", "").status == "ok"
    assert _auth_local.sign_in("Élodie", PASSWORD, "", "").status == "ok"
    with pytest.raises(StreamlitAPIException) as raised:
        _auth_local.users.create("élodie")
    assert error_id(raised) == "auth-user-exists"


@pytest.mark.parametrize(
    ("username", "password"),
    [
        ("alice", "wrong password entirely"),
        ("nobody", PASSWORD),
        ("disabled", PASSWORD),
        ("alice", ""),
        ("", PASSWORD),
        ("alice", "x" * 129),
        ("invited", PASSWORD),
    ],
)
def test_every_cause_of_failure_is_one_failure(username, password):
    account()
    account("disabled")
    _auth_local.users.disable("disabled")
    account("invited", password=None)
    assert _auth_local.sign_in(username, password, "", "") == _auth_local.SignInResult(
        "failed"
    )


def test_a_hash_made_with_other_parameters_is_remade_at_the_next_sign_in():
    account()
    before = _auth_local.store().get("alice")["password_hash"]
    option("blitnoi.users.hashMemory", 16384)
    assert _auth_local.sign_in("alice", PASSWORD, "", "").status == "ok"
    after = _auth_local.store().get("alice")["password_hash"]
    assert after != before
    assert "m=16384" in after


def test_an_imported_bcrypt_hash_is_verified_then_replaced():
    # bcrypt.hashpw(b"imported passphrase", bcrypt.gensalt(4)).
    imported = "$2b$04$AR39npJLf38kChYOJgc0.OCDh1ab.Pu/r/iRu.bdz416WHYKj4oW2"
    account("bob", password=None)
    _auth_local.store().update("bob", {"password_hash": imported})
    assert _auth_local.sign_in("bob", "not the passphrase", "", "").status == "failed"
    assert _auth_local.sign_in("bob", "imported passphrase", "", "").status == "ok"
    assert _auth_local.store().get("bob")["password_hash"].startswith("$argon2id$")
    assert _auth_local.sign_in("bob", "imported passphrase", "", "").status == "ok"


def test_signing_out_ends_the_sign_in_and_a_copy_of_the_cookie_dies_with_it():
    account()
    result = _auth_local.sign_in("alice", PASSWORD, "", "")
    payload = _auth_local.cookie_payload(result.account, result.sid, "http://app")
    copy = dict(payload)
    assert _auth_local.identity(payload) is not None
    _auth_local.end_sign_in(payload)
    assert _auth_local.identity(copy) is None


def test_an_account_that_must_change_its_password_is_no_one_until_it_has():
    account()
    _auth_local.set_password("alice", PASSWORD, must_change=True)
    result = _auth_local.sign_in("alice", PASSWORD, "", "")
    payload = _auth_local.cookie_payload(result.account, result.sid, "http://app")
    assert _auth_local.identity(payload) is None
    new = "another long passphrase"
    assert _auth_local.change_password(payload, PASSWORD, new, "") is None
    assert _auth_local.identity(payload) is not None


def test_changing_a_password_ends_the_other_sign_ins_and_keeps_this_one():
    account()
    here = _auth_local.sign_in("alice", PASSWORD, "", "")
    there = _auth_local.sign_in("alice", PASSWORD, "", "")
    payload = _auth_local.cookie_payload(here.account, here.sid, "http://app")
    other = _auth_local.cookie_payload(there.account, there.sid, "http://app")
    assert _auth_local.change_password(payload, "not it", "x" * 20, "") == (
        "current-password-wrong"
    )
    assert _auth_local.change_password(payload, PASSWORD, "short", "") == (
        "password-too-short"
    )
    assert (
        _auth_local.change_password(payload, PASSWORD, "another long passphrase", "")
        is None
    )
    assert _auth_local.identity(payload) is not None
    assert _auth_local.identity(other) is None


# The password policy.


@pytest.mark.parametrize(
    ("password", "problem"),
    [
        ("short", "password-too-short"),
        ("x" * 129, "password-too-long"),
        ("Alice.Martin", "password-is-own"),
        ("alice@example.org", "password-is-own"),
        ("The Dashboard!", "password-is-own"),
        ("Password123456", "password-common"),
        ("aaaaaaaaaaaaaa", "password-common"),
        ("123456789012", "password-common"),
        ("correct horse battery staple", None),
        ("pass phrase with spaces é", None),
    ],
)
def test_the_password_policy_says_which_rule_failed(password, problem):
    option("blitnoi.auth.title", "The Dashboard!")
    own = {"username": "alice.martin", "email": "alice@example.org"}
    assert _auth_local.password_problem(password, own) == problem


def test_common_passwords_are_allowed_when_the_option_says_so():
    option("blitnoi.users.denyCommon", False)
    assert _auth_local.password_problem("Password123456", None) is None


# Throttling.


def test_the_sixth_attempt_in_a_row_is_refused_whether_or_not_the_username_exists():
    account()
    for username in ("alice", "nobody"):
        for _ in range(5):
            assert (
                _auth_local.sign_in(username, "wrong password", "", "").status
                == "failed"
            )
        refused = _auth_local.sign_in(username, PASSWORD, "", "")
        assert refused.status == "throttled"
        assert 1 <= refused.retry_after <= 60


def test_the_right_password_works_again_once_the_time_has_passed(monkeypatch):
    account()
    now = [1000.0]
    monkeypatch.setattr(_auth_local, "_now", lambda: now[0])
    for _ in range(5):
        _auth_local.sign_in("alice", "wrong password", "", "")
    assert _auth_local.sign_in("alice", PASSWORD, "", "").status == "throttled"
    now[0] += 61
    # One more failure doubles the refusal.
    assert _auth_local.sign_in("alice", "wrong password", "", "").status == "failed"
    assert _auth_local.sign_in("alice", PASSWORD, "", "").retry_after == 120
    now[0] += 121
    assert _auth_local.sign_in("alice", PASSWORD, "", "").status == "ok"
    assert _auth_local.store().get_counter("user:alice") is None


def test_a_refusal_never_lasts_more_than_fifteen_minutes(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(_auth_local, "_now", lambda: now[0])
    for _ in range(40):
        _auth_local.sign_in("alice", "wrong password", "", "")
        now[0] += 901
    now[0] -= 901
    _auth_local.sign_in("alice", "wrong password", "", "")
    assert _auth_local.sign_in("alice", "x", "", "").retry_after <= 900


def test_unlock_clears_throttling():
    account()
    for _ in range(5):
        _auth_local.sign_in("alice", "wrong password", "", "")
    assert _auth_local.users.get("alice").locked_until is not None
    _auth_local.users.unlock("alice")
    assert _auth_local.users.get("alice").locked_until is None
    assert _auth_local.sign_in("alice", PASSWORD, "", "").status == "ok"


def test_an_address_gets_thirty_attempts_a_minute():
    option("blitnoi.auth.maxAttemptsPerAddress", 3)
    for index in range(3):
        assert (
            _auth_local.sign_in(f"user{index}", "wrong password", "10.0.0.9", "").status
            == "failed"
        )
    assert (
        _auth_local.sign_in("user9", "wrong password", "10.0.0.9", "").status
        == "throttled"
    )
    assert (
        _auth_local.sign_in("user9", "wrong password", "10.0.0.8", "").status
        == "failed"
    )


# Links.


def test_an_invitation_works_once_and_not_after_its_time(monkeypatch):
    account(password=None)
    link = _auth_local.users.invite("alice", base_url="https://app.example.org/base/")
    prefix = "https://app.example.org/base/_blitnoi/auth/reset?token="
    assert link.startswith(prefix)
    token = link.removeprefix(prefix)
    assert _auth_local.link_account(token)["username"] == "alice"
    assert _auth_local.use_link(token, "short", "") == "password-too-short"
    assert _auth_local.use_link(token, PASSWORD, "") is None
    assert _auth_local.use_link(token, PASSWORD, "") == "link-invalid"
    assert _auth_local.sign_in("alice", PASSWORD, "", "").status == "ok"

    late = _auth_local.users.reset_link("alice", base_url="http://app").split("=")[1]
    real = time.time()
    monkeypatch.setattr(_auth_local, "_now", lambda: real + 3601)
    assert _auth_local.use_link(late, PASSWORD, "") == "link-invalid"


def test_a_new_link_cancels_the_old_ones_and_the_store_keeps_no_token():
    account(password=None)
    first = _auth_local.users.invite("alice", base_url="http://app").split("=")[1]
    second = _auth_local.users.invite("alice", base_url="http://app").split("=")[1]
    assert _auth_local.link_account(first) is None
    assert _auth_local.link_account(second) is not None
    rows = _auth_local.store()._query("SELECT * FROM blitnoi_auth_links")
    assert second not in str(rows)


def test_choosing_a_password_through_a_link_ends_every_sign_in_and_unlocks():
    account()
    result = _auth_local.sign_in("alice", PASSWORD, "", "")
    payload = _auth_local.cookie_payload(result.account, result.sid, "http://app")
    for _ in range(5):
        _auth_local.sign_in("alice", "wrong password", "", "")
    token = _auth_local.users.reset_link("alice", base_url="http://app").split("=")[1]
    assert _auth_local.use_link(token, "another long passphrase", "") is None
    assert _auth_local.identity(payload) is None
    assert (
        _auth_local.sign_in("alice", "another long passphrase", "", "").status == "ok"
    )


def test_a_hash_too_busy_to_make_leaves_the_reset_link_working(monkeypatch):
    account()
    token = _auth_local.users.reset_link("alice", base_url="http://app").split("=")[1]
    before = _auth_local.store().get("alice")["password_hash"]
    hash_password = _auth_local.hash_password

    def busy(password):
        raise _auth_local.Busy

    monkeypatch.setattr(_auth_local, "hash_password", busy)
    with pytest.raises(_auth_local.Busy):
        _auth_local.use_link(token, "another long passphrase", "")
    assert _auth_local.store().get("alice")["password_hash"] == before
    monkeypatch.setattr(_auth_local, "hash_password", hash_password)
    assert _auth_local.use_link(token, "another long passphrase", "") is None


@pytest.mark.parametrize("rehash", [False, True])
def test_a_password_set_during_a_sign_in_check_fences_it(monkeypatch, rehash):
    """The sign-in checked the old password: it neither stands after the
    change nor, remaking its hash, puts the old password back."""
    account()
    if rehash:
        option("blitnoi.users.hashTime", 2)
    checked, proceed = threading.Event(), threading.Event()
    verify = _auth_local._verify

    def paused(password, stored):
        result = verify(password, stored)
        checked.set()
        assert proceed.wait(5)
        return result

    monkeypatch.setattr(_auth_local, "_verify", paused)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(_auth_local.sign_in, "alice", PASSWORD, "", "")
        assert checked.wait(5)
        try:
            _auth_local.set_password("alice", "another long passphrase")
        finally:
            proceed.set()
        result = pending.result(timeout=5)
    assert result.status == "failed"
    assert _auth_local.store().sign_ins("alice") == []
    stored = _auth_local.store().get("alice")["password_hash"]
    assert verify("another long passphrase", stored)[0]


def _change_paused_by(monkeypatch, meanwhile):
    """Changes alice's password while `meanwhile` runs between the check of
    the current one and the write: the result, and the sign-in's payload."""
    account()
    result = _auth_local.sign_in("alice", PASSWORD, "", "")
    payload = _auth_local.cookie_payload(result.account, result.sid, "http://app")
    checked, proceed = threading.Event(), threading.Event()
    verify = _auth_local._verify

    def paused(password, stored):
        outcome = verify(password, stored)
        checked.set()
        assert proceed.wait(5)
        return outcome

    monkeypatch.setattr(_auth_local, "_verify", paused)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(
            _auth_local.change_password, payload, PASSWORD, "the stale request's", ""
        )
        assert checked.wait(5)
        try:
            meanwhile()
        finally:
            proceed.set()
        changed = pending.result(timeout=5)
    monkeypatch.setattr(_auth_local, "_verify", verify)
    return changed, payload


def test_a_password_reset_during_a_change_stands(monkeypatch):
    """The administrator's reset ends the sign-in; the change that checked
    the old password does not write over it."""
    reset = "the administrator's choice"
    changed, payload = _change_paused_by(
        monkeypatch, lambda: _auth_local.set_password("alice", reset, must_change=True)
    )
    assert changed == "signed-out"
    account = _auth_local.store().get("alice")
    assert _auth_local._verify(reset, account["password_hash"])[0]
    assert account["must_change"]
    assert _auth_local.identity(payload) is None
    assert _auth_local.sign_in("alice", "the stale request's", "", "").status == (
        "failed"
    )


@pytest.mark.parametrize("action", ["revoke_sign_ins", "disable"])
def test_a_sign_in_ended_during_a_change_undoes_it(monkeypatch, action):
    """Its sign-ins revoked, or the account disabled, while the password
    was checked: the password stays as it was."""
    before = {}

    def meanwhile():
        before.update(_auth_local.store().get("alice"))
        getattr(_auth_local.users, action)("alice")

    changed, _ = _change_paused_by(monkeypatch, meanwhile)
    assert changed == "signed-out"
    account = _auth_local.store().get("alice")
    assert account["password_hash"] == before["password_hash"]
    assert account["password_changed_at"] == before["password_changed_at"]


# Managing accounts.


def test_users_never_gives_a_hash():
    account(roles=["analyst"])
    user = _auth_local.users.get("alice")
    assert user.roles == ("analyst",)
    assert user.provider == "password"
    assert "argon2" not in repr(user)
    assert not any("password_hash" in field for field in user.__dataclass_fields__)


def test_disabling_an_account_ends_its_sign_ins():
    account()
    result = _auth_local.sign_in("alice", PASSWORD, "", "")
    payload = _auth_local.cookie_payload(result.account, result.sid, "http://app")
    assert len(_auth_local.users.sign_ins("alice")) == 1
    _auth_local.users.disable("alice")
    assert _auth_local.identity(payload) is None
    assert _auth_local.users.sign_ins("alice") == []
    _auth_local.users.enable("alice")
    assert _auth_local.sign_in("alice", PASSWORD, "", "").status == "ok"


def test_the_last_administrator_cannot_be_disabled_deleted_or_demoted():
    account("root", roles=["admin"])
    account("alice")
    for change in (
        lambda: _auth_local.users.disable("root"),
        lambda: _auth_local.users.delete("root"),
        lambda: _auth_local.users.set_roles("root", ["analyst"]),
    ):
        with pytest.raises(StreamlitAPIException) as raised:
            change()
        assert error_id(raised) == "auth-last-admin"
        assert str(raised.value) == '"root" is the last administrator.'
    _auth_local.users.set_roles("alice", ["admin"])
    _auth_local.users.set_roles("root", ["analyst"])
    assert _auth_local.users.get("root").roles == ("analyst",)


@pytest.mark.parametrize(
    ("change", "expected", "message"),
    [
        (lambda users: users.get("nobody"), "auth-user-unknown", 'There is no account "nobody".'),
        (lambda users: users.create("alice"), "auth-user-exists", 'The account "alice" already exists.'),
        (lambda users: users.create("a\x00b"), "auth-username-invalid", "Invalid username"),
        (lambda users: users.create("x" * 129), "auth-username-invalid", "Invalid username"),
        (lambda users: users.set_roles("alice", ["not a role"]), "auth-role-invalid", 'Invalid role: "not a role".'),
    ],
)  # fmt: skip
def test_management_errors_have_their_message_and_error_id(change, expected, message):
    account()
    with pytest.raises(StreamlitAPIException) as raised:
        change(_auth_local.users)
    assert error_id(raised) == expected
    assert str(raised.value).startswith(message)


# Configuration errors (FR-28).


@pytest.mark.parametrize(
    ("options", "expected", "message"),
    [
        (
            {"blitnoi.auth.providers": ["saml"]},
            "auth-provider-invalid",
            'Invalid value in blitnoi.auth.providers: "saml". Expected "password" or "ldap".',
        ),
        (
            {"blitnoi.auth.providers": ["ldap"]},
            "auth-ldap-url-missing",
            'blitnoi.auth.providers has "ldap" but blitnoi.ldap.url is not set.',
        ),
        (
            {
                "blitnoi.auth.providers": ["ldap"],
                "blitnoi.ldap.url": "ldaps://directory",
            },
            "auth-ldap-mode",
            "Set either blitnoi.ldap.userDnTemplate, or blitnoi.ldap.bindDn with blitnoi.ldap.userBase.",
        ),
        (
            {
                "blitnoi.auth.providers": ["ldap"],
                "blitnoi.ldap.url": "ldaps://directory",
                "blitnoi.ldap.userDnTemplate": "uid={username},dc=example",
                "blitnoi.ldap.bindDn": "cn=service,dc=example",
                "blitnoi.ldap.userBase": "dc=example",
            },
            "auth-ldap-mode",
            "Set either",
        ),
        (
            {
                "blitnoi.auth.providers": ["ldap"],
                "blitnoi.ldap.url": "ldap://directory",
                "blitnoi.ldap.userDnTemplate": "uid={username},dc=example",
            },
            "auth-ldap-plaintext",
            'blitnoi.ldap.url "ldap://directory" is not encrypted. Use ldaps://, or set blitnoi.ldap.startTls.',
        ),
        (
            {
                "blitnoi.auth.providers": ["ldap"],
                "blitnoi.ldap.url": "ldaps://directory",
                "blitnoi.ldap.userDnTemplate": "uid=someone,dc=example",
            },
            "auth-ldap-template",
            "blitnoi.ldap.userDnTemplate must contain {username}.",
        ),
        (
            {
                "blitnoi.auth.providers": ["ldap"],
                "blitnoi.ldap.url": "ldaps://directory",
                "blitnoi.ldap.bindDn": "cn=service,dc=example",
                "blitnoi.ldap.userBase": "dc=example",
                "blitnoi.ldap.userFilter": "(uid=someone)",
            },
            "auth-ldap-template",
            "blitnoi.ldap.userFilter must contain {username}.",
        ),
        (
            {"blitnoi.auth.required": True, "server.enableXsrfProtection": False},
            "auth-required-needs-xsrf",
            "blitnoi.auth.required needs server.enableXsrfProtection.",
        ),
        (
            {"blitnoi.users.minLength": 6},
            "auth-policy-invalid",
            "blitnoi.users.minLength must be at least 8.",
        ),
        (
            {"blitnoi.users.hashMemory": 4096},
            "auth-policy-invalid",
            "blitnoi.users.hashMemory must be at least 8192.",
        ),
        (
            {"blitnoi.auth.recheckInterval": "5 min"},
            "auth-policy-invalid",
            "blitnoi.auth.recheckInterval must be a number of seconds above 0.",
        ),
        (
            {"blitnoi.auth.recheckInterval": 0},
            "auth-policy-invalid",
            "blitnoi.auth.recheckInterval must be a number of seconds above 0.",
        ),
    ],
)
def test_invalid_configuration_has_its_message_and_error_id(options, expected, message):
    for key, value in options.items():
        option(key, value)
    with pytest.raises(StreamlitAPIException) as raised:
        _auth_local.validate()
    assert error_id(raised) == expected
    assert str(raised.value).startswith(message)


def test_the_recheck_loop_survives_a_value_that_is_not_a_number():
    # Whatever the option holds, the loop waits and goes on: a thread that
    # ended on it would leave disabled accounts signed in for good.
    option("blitnoi.auth.recheckInterval", "5 min")
    assert _auth_local._recheck_interval() == 300.0
    option("blitnoi.auth.recheckInterval", 0.1)
    assert _auth_local._recheck_interval() == 1.0
    option("blitnoi.auth.recheckInterval", 42)
    assert _auth_local._recheck_interval() == 42.0


def test_a_sql_store_needs_a_url_and_a_custom_store_a_factory(monkeypatch):
    monkeypatch.setattr(_auth_local, "_store", None)
    option("blitnoi.users.backend", "sql")
    with pytest.raises(StreamlitAPIException) as raised:
        _auth_local.store()
    assert error_id(raised) == "auth-store-sql"
    assert str(raised.value) == (
        'blitnoi.users.backend is "sql": install blitnoi[sql] and set blitnoi.users.url.'
    )
    option("blitnoi.users.backend", "custom")
    with pytest.raises(StreamlitAPIException) as raised:
        _auth_local.store()
    assert error_id(raised) == "auth-store-missing"
    assert str(raised.value) == (
        'blitnoi.users.backend is "custom" but blitnoi.users.store is not set.'
    )
    option("blitnoi.users.store", "no_such_module:factory")
    with pytest.raises(StreamlitAPIException) as raised:
        _auth_local.store()
    assert error_id(raised) == "auth-store-invalid"
    assert str(raised.value).startswith(
        'Cannot load blitnoi.users.store "no_such_module:factory": '
    )
    option("blitnoi.users.store", "collections:OrderedDict")
    with pytest.raises(StreamlitAPIException) as raised:
        _auth_local.store()
    assert error_id(raised) == "auth-store-invalid"
    assert "must return a bn.ext.auth.UserStore, not OrderedDict" in str(raised.value)


def test_a_custom_store_is_the_one_its_factory_returns(monkeypatch, tmp_path):
    (tmp_path / "my_store.py").write_text(
        "from blitnoi.ext.auth import SqliteStore\n"
        "def make():\n    return SqliteStore(':memory:')\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(_auth_local, "_store", None)
    option("blitnoi.users.backend", "custom")
    option("blitnoi.users.store", "my_store:make")
    assert isinstance(_auth_local.store(), SqliteStore)


def test_the_default_store_is_a_file_beside_the_main_script(monkeypatch, tmp_path):
    monkeypatch.setattr(_auth_local, "_store", None)
    monkeypatch.setattr(_auth_local, "_script_path", str(tmp_path / "app.py"))
    assert _auth_local.store().location() == str(tmp_path / ".blitnoi" / "users.db")


# The audit log and the metrics.


def test_the_audit_log_names_events_and_never_a_password_or_an_unknown_username(caplog):
    account()
    with caplog.at_level(logging.DEBUG):
        result = _auth_local.sign_in("alice", PASSWORD, "10.0.0.1", "browser")
        _auth_local.sign_in("alice", "my-wrong-password", "10.0.0.1", "browser")
        _auth_local.sign_in(
            "hunter2-typed-here", "whatever it is", "10.0.0.1", "browser"
        )
        link = _auth_local.users.invite("alice", base_url="http://app")
    lines = [r.getMessage() for r in caplog.records if r.name == "blitnoi.auth"]
    assert "event=sign-in provider=password username=alice address=10.0.0.1" in lines
    assert (
        "event=sign-in-failed provider=password username=alice address=10.0.0.1"
        in lines
    )
    assert any(line.startswith("event=link-made username=alice") for line in lines)
    unknown = next(line for line in lines if "username=#" in line)
    assert len(unknown.split("username=#")[1].split()[0]) == 8
    everything = "\n".join(r.getMessage() for r in caplog.records)
    for secret in (PASSWORD, "my-wrong-password", "hunter2-typed-here", result.sid,
                   link.split("=")[1], "$argon2id$"):  # fmt: skip
        assert secret not in everything


def test_a_throttled_attempt_names_a_known_account_and_hashes_an_unknown_one(caplog):
    account()
    for username in ("alice", "nobody"):
        for _ in range(5):
            _auth_local.sign_in(username, "wrong password", "", "")
    with caplog.at_level(logging.INFO, logger="blitnoi.auth"):
        _auth_local.sign_in("alice", PASSWORD, "10.0.0.1", "")
        _auth_local.sign_in("nobody", PASSWORD, "10.0.0.1", "")
    lines = [record.getMessage() for record in caplog.records]
    assert lines[0] == "event=sign-in-throttled username=alice address=10.0.0.1"
    assert re.fullmatch(
        r"event=sign-in-throttled username=#[0-9a-f]{8} address=10\.0\.0\.1", lines[1]
    )


def test_a_store_that_fails_after_the_check_fails_the_sign_in_as_unavailable(
    monkeypatch,
):
    account()

    def broken(*arguments, **keywords):
        raise OSError("the database went away")

    monkeypatch.setattr(_auth_local.store(), "add_sign_in", broken)
    assert _auth_local.sign_in("alice", PASSWORD, "", "").status == "unavailable"


def test_guesses_sent_at_once_do_not_pass_the_lockout():
    import collections

    account()
    barrier = threading.Barrier(40)
    results = collections.Counter()
    lock = threading.Lock()

    def guess(i):
        barrier.wait()
        # From as many addresses: only the account's lockout holds them.
        result = _auth_local.sign_in("alice", f"wrong guess {i}", f"10.0.0.{i}", "")
        with lock:
            results[result.status] += 1

    threads = [threading.Thread(target=guess, args=(i,)) for i in range(40)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert results["failed"] <= 5
    assert results["failed"] + results["throttled"] == 40
    assert _auth_local._checking == {}


def test_guesses_at_the_current_password_are_throttled():
    account()
    result = _auth_local.sign_in("alice", PASSWORD, "", "")
    payload = _auth_local.cookie_payload(result.account, result.sid, "http://app")
    for _ in range(5):
        assert _auth_local.change_password(payload, "a wrong guess", "x" * 20, "") == (
            "current-password-wrong"
        )
    with pytest.raises(_auth_local.Throttled) as refused:
        _auth_local.change_password(payload, PASSWORD, "another long passphrase", "")
    assert 1 <= refused.value.retry_after <= 60


def test_metrics_count_sign_ins_by_provider_and_result():
    account()
    _auth_local.sign_in("alice", PASSWORD, "", "")
    _auth_local.sign_in("alice", "wrong password", "", "")
    _auth_local.sign_in("nobody", "wrong password", "", "")
    counts, throttled, active, ldap_seconds = _auth_local.stats()
    assert ("password", "ok", 1) in counts
    assert ("password", "failed", 1) in counts
    assert ("none", "failed", 1) in counts
    assert (throttled, active, ldap_seconds) == (0, 1, 0.0)


def test_nothing_is_counted_and_no_store_is_opened_without_providers(monkeypatch):
    _config._reset()
    monkeypatch.setattr(_auth_local, "_store", None)
    assert _auth_local.stats() is None
    assert _auth_local.identity({"provider": "password", "sid": "x"}) is None
    assert _auth_local._store is None


# Hashing, in Rust.


def test_hashes_beyond_the_cap_wait_then_give_up():
    _blitnoi.auth_set_max_hashes(1)
    try:
        assert _blitnoi.auth_hash_waiting() == 0
        stored = _blitnoi.auth_hash_password("x" * 12, 8192, 1, 1.0)
        assert _blitnoi.auth_verify_password("x" * 12, stored, 8192, 1, 1.0) == (
            True,
            False,
        )
        assert _blitnoi.auth_verify_password("y" * 12, stored, 8192, 1, 1.0) == (
            False,
            False,
        )
        assert _blitnoi.auth_verify_password("x" * 12, stored, 16384, 1, 1.0) == (
            True,
            True,
        )
        assert _blitnoi.auth_verify_password("x", "not a hash", 8192, 1, 1.0) == (
            False,
            False,
        )
    finally:
        _blitnoi.auth_set_max_hashes(4)


# st.user.


def test_st_user_is_logged_out_not_missing_once_providers_are_set():
    from blitnoi import _state, _user

    context = _state.RunContext.__new__(_state.RunContext)
    context.user_info = {}
    _state.set_current(context)
    try:
        assert _user._get_user_info() == {"is_logged_in": False}
        context.user_info = {"is_logged_in": True, "roles": ["a"], "_sign_in": "abc"}
        assert _user._get_user_info() == {"is_logged_in": True, "roles": ["a"]}
    finally:
        _state.set_current(None)


def test_st_login_without_argument_means_blitnois_page_only_without_a_default_provider(
    monkeypatch,
):
    from blitnoi import _user
    from blitnoi._secrets import AttrDict

    sections = {
        "none": AttrDict({}),
        "named only": AttrDict({"redirect_uri": "x", "google": {"client_id": "i"}}),
        "its own keys": AttrDict({"redirect_uri": "x", "client_id": "i"}),
        "a default table": AttrDict(
            {"redirect_uri": "x", "default": {"client_id": "i"}}
        ),
    }
    found = {}
    for name, section in sections.items():
        monkeypatch.setattr(
            _auth, "get_secrets_auth_section", lambda section=section: section
        )
        found[name] = _user._has_default_provider()
    assert found == {
        "none": False, "named only": False, "its own keys": True, "a default table": True,
    }  # fmt: skip


def test_a_managed_cookie_is_no_identity_once_providers_are_off():
    _config._reset()
    assert (
        _auth._checked_sign_in(
            {"provider": "password", "sid": "x", "is_logged_in": True}
        )
        == {}
    )
    oidc = {"provider": "google", "is_logged_in": True, "email": "a@b.c"}
    assert _auth._checked_sign_in(oidc) == oidc


def test_live_sign_ins_bound_query_parameters_and_deduplicate(store, monkeypatch):
    for sid in ("s0", "s500", "s1000"):
        store.add_sign_in(sid, "alice", 1.0, 100.0, "", "")
    store.add_sign_in("expired", "alice", 1.0, 5.0, "", "")
    query = store._query
    sizes = []

    def bounded_query(sql, **parameters):
        sizes.append(len(parameters))
        assert len(parameters) <= 501
        return query(sql, **parameters)

    monkeypatch.setattr(store, "_query", bounded_query)
    asked = [f"s{i}" for i in range(1200)] + ["expired"]
    assert store.live_sign_ins(asked * 2, 10.0) == {
        "s0": "alice",
        "s500": "alice",
        "s1000": "alice",
    }
    assert sizes == [501, 501, 202]
    assert store.live_sign_ins([], 10.0) == {}


def test_sqlite_reads_do_not_need_the_writer_lock(tmp_path):
    path = tmp_path / "concurrent.db"
    reader, writer = SqliteStore(path), SqliteStore(path)
    try:
        reader.insert(record())
        reader._connection.execute("PRAGMA busy_timeout=0")
        with writer._transaction():
            writer.update("alice", {"name": "Pending"})
            assert reader.get("alice")["name"] is None
            assert writer.get("alice")["name"] == "Pending"
        assert reader.get("alice")["name"] == "Pending"
    finally:
        reader.close()
        writer.close()
