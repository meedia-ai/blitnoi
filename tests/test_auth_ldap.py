# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Signing in with a company directory (docs/specs/speci_issue_8518.md, FR-14
to FR-17), against a directory of the tests' own: both modes, attributes,
groups and roles, what is refused without a bind, TLS, the refresh, and
`blitnoi auth ldap check`."""

import pytest

pytest.importorskip("cryptography")

from ldap_server import LdapServer, free_port

from blitnoi import _auth_directory, _auth_local, _blitnoi, _config
from blitnoi._auth_store import SqliteStore

PASSWORD = "the directory's passphrase"
PEOPLE = "ou=people,dc=example,dc=org"
GROUPS = "ou=groups,dc=example,dc=org"
ALICE = f"uid=alice,{PEOPLE}"
SERVICE = "cn=blitnoi,ou=services,dc=example,dc=org"
DECOY = f"cn=blitnoi-no-such-user,{PEOPLE}"


def option(key: str, value) -> None:
    _config._ensure_loaded()
    _config._set_option(key, value, _config._USER_DEFINED)


@pytest.fixture(scope="module")
def certificates(tmp_path_factory):
    return tmp_path_factory.mktemp("certificates")


def fill(directory) -> None:
    directory.add(SERVICE, "service secret", cn="blitnoi")
    directory.add(
        ALICE, PASSWORD, uid="alice", cn="Alice M.", displayName="Alice Martin",
        mail="alice@example.org", sAMAccountName="alice",
        memberOf=[f"cn=analysts,{GROUPS}", f"cn=coffee,{GROUPS}"],
    )  # fmt: skip
    directory.add(f"uid=bob,{PEOPLE}", PASSWORD, uid="bob", cn="Bob")
    directory.add(
        f"uid=gone,{PEOPLE}", PASSWORD, uid="gone", cn="Gone", userAccountControl="514"
    )
    directory.add(f"cn=analysts,{GROUPS}", cn="analysts", member=[ALICE])
    directory.add(f"cn=coffee,{GROUPS}", cn="coffee", member=[ALICE])
    directory.add(f"cn=staff,{GROUPS}", cn="staff", member=[f"cn=analysts,{GROUPS}"])


@pytest.fixture
def directory(certificates):
    server = LdapServer(certificates)
    fill(server.directory)
    yield server
    server.stop()


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    _config._reset()
    option("blitnoi.auth.providers", ["password", "ldap"])
    option("blitnoi.users.hashMemory", 8192)
    option("blitnoi.users.hashTime", 1)
    option("blitnoi.ldap.timeout", 2.0)
    monkeypatch.setattr(_auth_local, "_store", SqliteStore(":memory:"))
    monkeypatch.setattr(_auth_local, "_dummy_hash", None)
    yield
    _config._reset()


def search_then_bind(server) -> None:
    option("blitnoi.ldap.url", server.url)
    option("blitnoi.ldap.caFile", server.ca_file)
    option("blitnoi.ldap.bindDn", SERVICE)
    option("blitnoi.ldap.bindPassword", "service secret")
    option("blitnoi.ldap.userBase", PEOPLE)
    option("blitnoi.ldap.roleMap", {f"CN=Analysts, {GROUPS.upper()}": "analyst"})
    _auth_local.validate()


def direct_bind(server) -> None:
    option("blitnoi.ldap.url", server.url)
    option("blitnoi.ldap.caFile", server.ca_file)
    option("blitnoi.ldap.userDnTemplate", f"uid={{username}},{PEOPLE}")
    option("blitnoi.ldap.roleMap", {f"cn=analysts,{GROUPS}": "analyst"})
    _auth_local.validate()


def user_binds(server) -> list[str]:
    # Names are compared whatever their case: "Alice" binds as alice.
    return [name.casefold() for name in server.directory.binds if name != SERVICE]


@pytest.mark.parametrize("mode", [search_then_bind, direct_bind])
def test_a_directory_user_signs_in_and_is_st_user(directory, mode):
    mode(directory)
    result = _auth_local.sign_in("Alice", PASSWORD, "10.0.0.1", "browser")
    assert result.status == "ok"
    payload = _auth_local.cookie_payload(result.account, result.sid, "http://app")
    assert (payload["provider"], payload["sub"]) == ("ldap", ALICE)
    info = _auth_local.identity(payload)
    assert info["name"] == "Alice Martin"
    assert info["email"] == "alice@example.org"
    # A group the map does not name gives nothing.
    assert info["roles"] == ["analyst"]
    account = _auth_local.store().get("alice")
    assert account["provider"] == "ldap"
    assert account["password_hash"] is None
    assert user_binds(directory) == [ALICE]
    # The password is never cached: every sign-in asks the directory.
    assert _auth_local.sign_in("alice", PASSWORD, "", "").status == "ok"
    assert user_binds(directory) == [ALICE, ALICE]


def test_name_falls_back_to_cn_and_local_roles_add_to_mapped_ones(directory):
    search_then_bind(directory)
    assert _auth_local.sign_in("bob", PASSWORD, "", "").account["name"] == "Bob"
    _auth_local.sign_in("alice", PASSWORD, "", "")
    _auth_local.users.set_roles("alice", ["admin"])
    user = _auth_local.users.get("alice")
    assert (user.roles, user.local_roles) == (("admin", "analyst"), ("admin",))


def test_attributes_map_any_st_user_key_but_the_sign_ins_own(directory):
    search_then_bind(directory)
    directory.directory.entries[ALICE.casefold()]["departmentNumber"] = ["BI"]
    option(
        "blitnoi.ldap.attributes",
        {"name": "displayName", "email": "mail", "department": "departmentNumber"},
    )
    result = _auth_local.sign_in("alice", PASSWORD, "", "")
    payload = _auth_local.cookie_payload(result.account, result.sid, "http://app")
    info = _auth_local.identity(payload)
    assert (info["department"], info["name"]) == ("BI", "Alice Martin")
    # Not in the cookie, as no attribute is.
    assert "department" not in payload

    option("blitnoi.ldap.attributes", {"roles": "memberOf"})
    with pytest.raises(Exception, match='cannot map "roles"') as raised:
        _auth_local.validate()
    assert raised.value.error_id == "auth-ldap-attributes"


def test_a_directory_account_has_no_password_of_blitnois(directory):
    search_then_bind(directory)
    _auth_local.sign_in("alice", PASSWORD, "", "")
    for call in (_auth_local.users.reset_link, _auth_local.users.invite):
        with pytest.raises(Exception, match="signs in with the directory") as raised:
            call("alice")
        assert raised.value.error_id == "auth-not-local"
    with pytest.raises(Exception, match="signs in with the directory"):
        _auth_local.users.update("alice", name="Someone else")


@pytest.mark.parametrize("mode", [search_then_bind, direct_bind])
def test_what_is_refused_without_a_bind(directory, mode):
    mode(directory)
    # Most directories answer an empty password with success: it never
    # reaches them. Nor does a username that tries to change the filter.
    assert _auth_local.sign_in("alice", "", "", "").status == "failed"
    assert (
        _blitnoi.ldap_authenticate(_auth_directory.client_config(), "alice", "")[0]
        == "refused"
    )
    assert user_binds(directory) == []
    assert _auth_local.sign_in("*)(uid=*", PASSWORD, "", "").status == "failed"
    if mode is search_then_bind:
        # No entry has that name: the only bind is the decoy's, which a
        # name without an account costs as a wrong password does.
        assert user_binds(directory) == [DECOY]
        assert directory.directory.searches[-1] == (PEOPLE, "(uid=*)(uid=*)")
    else:
        # One name, as RFC 4514 escapes it: the equals sign cannot start
        # another.
        assert user_binds(directory) == [rf"uid=*)(uid\3d*,{PEOPLE}"]


def test_a_wrong_password_a_disabled_entry_and_an_outsider_are_one_failure(directory):
    search_then_bind(directory)
    assert _auth_local.sign_in("alice", "not the passphrase", "", "").status == "failed"
    assert _auth_local.sign_in("nobody", PASSWORD, "", "").status == "failed"
    assert _auth_local.sign_in("gone", PASSWORD, "", "").status == "failed"
    option("blitnoi.ldap.requiredGroup", f"cn=analysts,{GROUPS}")
    assert _auth_local.sign_in("bob", PASSWORD, "", "").status == "failed"
    assert _auth_local.sign_in("alice", PASSWORD, "", "").status == "ok"


def test_a_name_without_an_account_costs_what_a_wrong_password_does(directory):
    # Search then bind: a wrong password takes a second connection and a
    # bind. A name without an entry takes them too, against an entry no
    # directory holds, so the time of the answer does not tell them apart.
    search_then_bind(directory)
    assert _auth_local.sign_in("alice", "not the passphrase", "", "").status == "failed"
    assert user_binds(directory) == [ALICE]
    assert _auth_local.sign_in("nobody", PASSWORD, "", "").status == "failed"
    assert user_binds(directory) == [ALICE, DECOY]


def test_a_throttled_attempt_never_reaches_the_directory(directory):
    search_then_bind(directory)
    for _ in range(5):
        assert (
            _auth_local.sign_in("alice", "not the passphrase", "", "").status
            == "failed"
        )
    binds, searches = len(directory.directory.binds), len(directory.directory.searches)
    assert _auth_local.sign_in("alice", PASSWORD, "", "").status == "throttled"
    assert len(directory.directory.binds) == binds
    assert len(directory.directory.searches) == searches


def test_groups_are_searched_and_nested_groups_followed_when_asked(directory):
    search_then_bind(directory)
    option("blitnoi.ldap.groupBase", GROUPS)
    option(
        "blitnoi.ldap.roleMap",
        {f"cn=staff,{GROUPS}": "staff", f"cn=coffee,{GROUPS}": "coffee"},
    )
    assert _auth_local.sign_in("alice", PASSWORD, "", "").status == "ok"
    assert _auth_local.users.get("alice").roles == ("coffee",)
    assert directory.directory.searches[-1] == (GROUPS, f"(member={ALICE})")
    option("blitnoi.ldap.nestedGroups", True)
    assert _auth_local.sign_in("alice", PASSWORD, "", "").status == "ok"
    assert _auth_local.users.get("alice").roles == ("coffee", "staff")
    assert directory.directory.searches[-1] == (
        GROUPS, f"(member:1.2.840.113556.1.4.1941:={ALICE})",
    )  # fmt: skip


def test_neither_provider_answers_for_the_others_accounts(directory):
    search_then_bind(directory)
    _auth_local.users.create("alice")
    _auth_local.set_password("alice", "a local passphrase, not the directory's")
    # A local account is never checked against the directory.
    assert _auth_local.sign_in("alice", PASSWORD, "", "").status == "failed"
    assert user_binds(directory) == []
    assert (
        _auth_local.sign_in(
            "alice", "a local passphrase, not the directory's", "", ""
        ).status
        == "ok"
    )


def test_with_the_directory_stopped_local_accounts_keep_working(directory):
    search_then_bind(directory)
    _auth_local.users.create("root", roles=["admin"])
    _auth_local.set_password("root", "the administrator's passphrase")
    directory.stop()
    assert (
        _auth_local.sign_in("root", "the administrator's passphrase", "", "").status
        == "ok"
    )
    assert _auth_local.sign_in("alice", PASSWORD, "", "").status == "unavailable"
    # Which does not count against alice.
    assert _auth_local.store().get_counter("user:alice") is None


def test_a_certificate_of_an_unknown_authority_is_refused(directory, tmp_path):
    search_then_bind(directory)
    option("blitnoi.ldap.caFile", "")
    assert _auth_local.sign_in("alice", PASSWORD, "", "").status == "unavailable"
    assert directory.directory.binds == []
    other = tmp_path / "other"
    from ldap_server import make_certificates

    option("blitnoi.ldap.caFile", make_certificates(other)[0])
    assert _auth_local.sign_in("alice", PASSWORD, "", "").status == "unavailable"
    assert directory.directory.binds == []


def test_start_tls_and_clear_text_only_when_allowed(certificates):
    server = LdapServer(certificates, start_tls=True)
    fill(server.directory)
    try:
        assert server.url.startswith("ldap://")
        option("blitnoi.ldap.startTls", True)
        search_then_bind(server)
        assert _auth_local.sign_in("alice", PASSWORD, "", "").status == "ok"
    finally:
        server.stop()
    clear = LdapServer(None)
    fill(clear.directory)
    try:
        option("blitnoi.ldap.startTls", False)
        option("blitnoi.ldap.url", clear.url)
        with pytest.raises(Exception, match="is not encrypted") as raised:
            _auth_local.validate()
        assert raised.value.error_id == "auth-ldap-plaintext"
        # The client refuses too, whatever validated the options.
        status, _, why, _ = _blitnoi.ldap_authenticate(
            _auth_directory.client_config(), "alice", PASSWORD
        )
        assert status == "unavailable"
        assert "not encrypted" in why
        assert clear.directory.binds == []
        option("blitnoi.ldap.allowPlaintext", True)
        _auth_local.validate()
        assert _auth_local.sign_in("alice", PASSWORD, "", "").status == "ok"
    finally:
        clear.stop()


def test_several_urls_are_tried_in_order(directory):
    search_then_bind(directory)
    option("blitnoi.ldap.url", [f"ldaps://localhost:{free_port()}", directory.url])
    assert _auth_local.sign_in("alice", PASSWORD, "", "").status == "ok"


def test_a_signed_in_viewer_is_looked_up_again_and_follows_the_directory(
    directory, monkeypatch
):
    search_then_bind(directory)
    result = _auth_local.sign_in("alice", PASSWORD, "", "")
    payload = _auth_local.cookie_payload(result.account, result.sid, "http://app")
    searches = len(directory.directory.searches)
    assert _auth_local.identity(payload)["roles"] == ["analyst"]
    # Not before refreshInterval.
    assert len(directory.directory.searches) == searches

    option("blitnoi.ldap.refreshInterval", 0.0)
    directory.directory.entries[ALICE.casefold()]["displayName"] = ["Alice Durand"]
    directory.directory.entries[ALICE.casefold()]["memberOf"] = []
    info = _auth_local.identity(payload)
    assert (info["name"], info["roles"]) == ("Alice Durand", [])

    # A directory that cannot be reached changes nothing.
    url = _config.get_option("blitnoi.ldap.url")
    option("blitnoi.ldap.url", f"ldaps://localhost:{free_port()}")
    assert _auth_local.identity(payload)["name"] == "Alice Durand"
    option("blitnoi.ldap.url", url)

    # An entry that is gone ends the account's sign-ins.
    directory.directory.remove(ALICE)
    assert _auth_local.identity(payload) is None
    assert _auth_local.store().sign_ins("alice") == []


def test_with_direct_bind_there_is_nothing_to_look_up_with(directory):
    direct_bind(directory)
    option("blitnoi.ldap.refreshInterval", 0.0)
    result = _auth_local.sign_in("alice", PASSWORD, "", "")
    payload = _auth_local.cookie_payload(result.account, result.sid, "http://app")
    directory.directory.remove(ALICE)
    assert _auth_local.identity(payload) is not None


def test_active_directory_forms(directory):
    option("blitnoi.ldap.url", directory.url)
    option("blitnoi.ldap.caFile", directory.ca_file)
    option("blitnoi.ldap.userDnTemplate", "{username}@example.org")
    option("blitnoi.ldap.userBase", PEOPLE)
    option("blitnoi.ldap.userFilter", "(sAMAccountName={username})")
    _auth_local.validate()
    directory.directory.passwords["alice@example.org"] = PASSWORD
    result = _auth_local.sign_in("alice", PASSWORD, "", "")
    assert result.status == "ok"
    assert result.account["dn"] == ALICE
    assert directory.directory.binds == ["alice@example.org"]
    # A username that could change the principal name binds as no one.
    assert _auth_local.sign_in("alice@evil.org", PASSWORD, "", "").status == "failed"
    assert directory.directory.binds == ["alice@example.org"]


def test_check_prints_each_step(directory):
    search_then_bind(directory)
    succeeded, steps = _auth_directory.check(None, None)
    assert succeeded
    assert [ok for ok, _ in steps] == [True, True]
    assert steps[0][1] == f"Connected to {directory.url}, over TLS."
    assert steps[1][1] == f"Bound as the service account {SERVICE}."

    succeeded, steps = _auth_directory.check("alice", None)
    texts = [text for _, text in steps]
    assert succeeded
    assert f"(uid=alice) below {PEOPLE} found {ALICE}." in texts
    assert f"Group: cn=analysts,{GROUPS}" in texts
    assert "Roles, from blitnoi.ldap.roleMap: analyst." in texts
    assert user_binds(directory) == []

    succeeded, steps = _auth_directory.check("alice", "not the passphrase")
    assert not succeeded
    assert (
        False,
        f"The directory refused the bind as {ALICE} (result code 49).",
    ) in steps
    assert not any("not the passphrase" in text for _, text in steps)

    option("blitnoi.ldap.bindPassword", "wrong")
    succeeded, steps = _auth_directory.check(None, None)
    assert not succeeded
    assert "refused the service account" in steps[-1][1]


def test_the_cli_checks_the_directory(directory, tmp_path, capsys, monkeypatch):
    from blitnoi import cli

    flags = [
        "--blitnoi.auth.providers", "ldap",
        "--blitnoi.ldap.url", directory.url,
        "--blitnoi.ldap.caFile", directory.ca_file,
        "--blitnoi.ldap.bindDn", SERVICE,
        "--blitnoi.ldap.userBase", PEOPLE,
    ]  # fmt: skip
    monkeypatch.setenv("STREAMLIT_BLITNOI_LDAP_BIND_PASSWORD", "service secret")
    monkeypatch.chdir(tmp_path)
    import io

    # With a username, it asks for the password and tries the bind.
    monkeypatch.setattr("sys.stdin", io.StringIO(f"{PASSWORD}\n"))
    with pytest.raises(SystemExit) as exited:
        cli.main(["auth", "ldap", "check", "alice", *flags])
    printed = capsys.readouterr().out
    assert exited.value.code == 0, printed
    assert f"ok    Bound as the service account {SERVICE}." in printed
    assert f"ok    Bound as {ALICE}: the password is right." in printed
    assert "ok    Roles, from blitnoi.ldap.roleMap: none." in printed
    assert PASSWORD not in printed

    monkeypatch.setattr("sys.stdin", io.StringIO("not the passphrase\n"))
    with pytest.raises(SystemExit) as exited:
        cli.main(["auth", "ldap", "check", "alice", *flags])
    assert exited.value.code == 1
    assert "FAIL  The directory refused the bind" in capsys.readouterr().out

    # --no-bind only looks the entry up, with the service account.
    binds = len(directory.directory.binds)
    with pytest.raises(SystemExit) as exited:
        cli.main(["auth", "ldap", "check", "alice", "--no-bind", *flags])
    assert exited.value.code == 0
    assert "Bound as uid=alice" not in capsys.readouterr().out
    assert directory.directory.binds[binds:] == [SERVICE]
    with pytest.raises(SystemExit) as exited:
        cli.main(["auth", "ldap", "check", "nobody", "--no-bind", *flags])
    assert exited.value.code == 1
    assert "FAIL  (uid=nobody) below" in capsys.readouterr().out
