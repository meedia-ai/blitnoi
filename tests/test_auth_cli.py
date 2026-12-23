# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`blitnoi auth` (docs/specs/speci_issue_8518.md, FR-19): accounts from a
terminal, on the store the configuration names, and the import of a
Streamlit-Authenticator file."""

import io

import pytest

from blitnoi import _auth_local, _config, cli

PASSWORD = "a passphrase typed at a terminal"
FLAGS = [
    "--blitnoi.auth.providers", "password",
    "--blitnoi.users.hashMemory", "8192",
    "--blitnoi.users.hashTime", "1",
]  # fmt: skip


@pytest.fixture(autouse=True)
def app(tmp_path, monkeypatch):
    """Each test in an app's folder, whose store is `.blitnoi/users.db`."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(_auth_local, "_store", None)
    monkeypatch.setattr(_auth_local, "_dummy_hash", None)
    script = tmp_path / "app.py"
    script.write_text("import blitnoi as st\n", encoding="utf-8")
    yield script
    if _auth_local._store is not None:
        _auth_local._store.close()
    _config._reset()


def auth(capsys, monkeypatch, *arguments, stdin="", script=None):
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    prefix = ["auth", "--script", str(script)] if script else ["auth"]
    with pytest.raises(SystemExit) as exited:
        cli.main([*prefix, *arguments, *FLAGS])
    printed = capsys.readouterr()
    return exited.value.code, printed.out, printed.err


def test_the_first_administrator_is_made_from_a_terminal(app, capsys, monkeypatch):
    twice = f"{PASSWORD}\n{PASSWORD}\n"
    code, out, err = auth(
        capsys, monkeypatch, "user", "add", "root", "--role", "admin",
        "--name", "Root", stdin=twice, script=app,
    )  # fmt: skip
    assert (code, out, err) == (0, 'Created the account "root".\n', "")
    assert (app.parent / ".blitnoi" / "users.db").is_file()
    assert _auth_local.sign_in("root", PASSWORD, "", "").status == "ok"
    assert PASSWORD not in out + err

    code, _, err = auth(
        capsys, monkeypatch, "user", "add", "root", stdin=twice, script=app
    )
    assert (code, err) == (1, 'Error: The account "root" already exists.\n')
    code, _, err = auth(
        capsys, monkeypatch, "user", "add", "bob", stdin="short\nshort\n", script=app
    )
    assert (code, err) == (1, "Error: The password must be at least 12 characters.\n")
    code, _, err = auth(
        capsys,
        monkeypatch,
        "user",
        "add",
        "bob",
        stdin=f"{PASSWORD}\nother\n",
        script=app,
    )
    assert (code, err) == (1, "Error: the two passwords are not the same.\n")
    code, out, _ = auth(capsys, monkeypatch, "user", "list", script=app)
    assert out == "root\tpassword\tadmin\n"


def test_without_a_script_the_store_is_the_working_directorys(app, capsys, monkeypatch):
    code, out, _ = auth(capsys, monkeypatch, "user", "add", "alice", "--invite",
                        "--url", "https://app.example.org/")  # fmt: skip
    assert code == 0
    assert out.startswith("https://app.example.org/_blitnoi/auth/reset?token=")
    assert (app.parent / ".blitnoi" / "users.db").is_file()


def test_accounts_are_managed_as_the_api_manages_them(app, capsys, monkeypatch):
    twice = f"{PASSWORD}\n{PASSWORD}\n"
    auth(capsys, monkeypatch, "user", "add", "root", "--role", "admin", stdin=twice)
    auth(
        capsys,
        monkeypatch,
        "user",
        "add",
        "alice",
        "--email",
        "alice@example.org",
        stdin=twice,
    )
    _auth_local.sign_in("alice", PASSWORD, "10.0.0.7", "browser")

    code, out, _ = auth(capsys, monkeypatch, "user", "show", "alice")
    assert "  email: alice@example.org\n" in out
    assert "from 10.0.0.7" in out
    code, out, _ = auth(
        capsys, monkeypatch, "user", "roles", "alice", "analyst", "viewer"
    )
    assert "  roles: analyst, viewer\n" in out
    code, out, _ = auth(capsys, monkeypatch, "user", "revoke", "alice")
    assert out == "Ended 1 sign-in.\n"
    assert auth(capsys, monkeypatch, "user", "disable", "alice")[0] == 0
    assert _auth_local.sign_in("alice", PASSWORD, "", "").status == "failed"
    assert auth(capsys, monkeypatch, "user", "unlock", "alice")[0] == 0
    assert auth(capsys, monkeypatch, "user", "enable", "alice")[0] == 0

    new = "another passphrase, typed twice"
    code, out, _ = auth(capsys, monkeypatch, "user", "passwd", "alice", "--must-change",
                        stdin=f"{new}\n{new}\n")  # fmt: skip
    assert out == 'Changed the password of "alice".\n'
    assert _auth_local.sign_in("alice", new, "", "").account["must_change"] is True
    code, out, _ = auth(
        capsys, monkeypatch, "user", "reset", "alice", "--url", "http://app"
    )
    assert out.startswith("http://app/_blitnoi/auth/reset?token=")

    code, _, err = auth(capsys, monkeypatch, "user", "delete", "root")
    assert (code, err) == (1, 'Error: "root" is the last administrator.\n')
    assert auth(capsys, monkeypatch, "user", "delete", "alice")[0] == 0
    code, _, err = auth(capsys, monkeypatch, "user", "show", "alice")
    assert (code, err) == (1, 'Error: There is no account "alice".\n')


AUTHENTICATOR_FILE = """\
cookie:
  expiry_days: 30
  key: some_signature_key
  name: some_cookie_name
credentials:
  usernames:
    jsmith:
      email: jsmith@example.org
      failed_login_attempts: 0
      first_name: John
      last_name: Smith
      logged_in: false
      password: $2b$04$IuUCnhI07Z.CDVdWTZJPVOuvU2SYwCRok9DIX1e0oFL3PFwvZ8Rb2
      roles:
      - admin
      - editor
    rbriggs:
      email: rbriggs@example.org
      name: Rebecca Briggs
      password: $2b$04$GxJwfDj1tIYAzw215joEhucevsrIfeRhgP1FVx7PJckJ6eI5NMF8S
      roles:
      - viewer
    mlee:
      email: mlee@example.org
      name: Min Lee
      password: $2b$04$1BhcOnpGEPMYxNfRge/.w.Rx.c8/ugiSC0NGLp7nawBKASMA2HrM6
    plain:
      email: plain@example.org
      password: written in clear
      roles:
      - "not a role"
"""


def test_a_streamlit_authenticator_file_gives_its_accounts(app, capsys, monkeypatch):
    pytest.importorskip("yaml")
    config = app.parent / "config.yaml"
    config.write_text(AUTHENTICATOR_FILE, encoding="utf-8")
    auth(capsys, monkeypatch, "user", "add", "mlee", "--invite")
    code, out, _ = auth(
        capsys, monkeypatch, "import", "--from", "streamlit-authenticator", str(config)
    )
    assert code == 0
    assert out.splitlines() == [
        'mlee: skipped. The account "mlee" already exists.',
        (
            'plain: roles skipped. Invalid role: "not a role". A role is 1 to 64 characters '
            "among letters, digits, -, _, . and :."
        ),
        (
            "plain: its password is not a bcrypt hash, and was left out. Invite its owner: "
            "blitnoi auth user invite plain"
        ),
        "Created 3 accounts.",
    ]
    john = _auth_local.users.get("jsmith")
    assert (john.name, john.email, john.roles) == (
        "John Smith",
        "jsmith@example.org",
        ("admin", "editor"),
    )
    for username, password in (("jsmith", "first"), ("rbriggs", "second")):
        assert _auth_local.store().get(username)["password_hash"].startswith("$2b$")
        assert (
            _auth_local.sign_in(
                username, f"{password} imported passphrase", "", ""
            ).status
            == "ok"
        )
        # Argon2id after the first sign-in.
        assert (
            _auth_local.store().get(username)["password_hash"].startswith("$argon2id$")
        )
        assert (
            _auth_local.sign_in(
                username, f"{password} imported passphrase", "", ""
            ).status
            == "ok"
        )
    assert _auth_local.sign_in("plain", "written in clear", "", "").status == "failed"
    assert "written in clear" not in str(_auth_local.store().get("plain"))
