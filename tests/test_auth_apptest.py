# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`AppTest` and accounts (docs/specs/speci_issue_8518.md, FR-29, FR-23,
FR-19): being someone without a store, through Streamlit's `at.user`, a
store in memory the test fills, `require`, `has_role`, the members of
`users`, and the admin panel."""

import pytest

from blitnoi import _auth_local, _config
from blitnoi.testing.v1 import AppTest


def option(key: str, value) -> None:
    _config._ensure_loaded()
    _config._set_option(key, value, _config._USER_DEFINED)


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    _config._reset()
    option("blitnoi.auth.providers", ["password"])
    monkeypatch.setattr(_auth_local, "_store", None)
    yield
    assert _auth_local._store is None, "a run left its store in place"
    _config._reset()


def signed_in(username, *, roles=(), **claims):
    """The `st.user` of a viewer signed in with a password."""
    return {
        "is_logged_in": True,
        "provider": "password",
        "sub": username,
        "preferred_username": username,
        "name": None,
        "email": None,
        "roles": sorted(roles),
        **claims,
    }


def viewer():
    import blitnoi as st

    st.text(f"user={sorted(st.user.to_dict().items())}")
    st.text(f"analyst={st.ext.auth.has_role('analyst', 'admin')}")


def test_user_sets_the_st_user_of_the_next_run():
    at = AppTest.from_function(viewer).run()
    assert (
        at.text[0].value
        == "user=[('email', 'test@example.com'), ('is_logged_in', False)]"
    )
    at.user = signed_in("alice", roles=["analyst"], name="Alice Martin")
    at.run()
    assert at.text[0].value == (
        "user=[('email', None), ('is_logged_in', True), ('name', 'Alice Martin'), "
        "('preferred_username', 'alice'), ('provider', 'password'), "
        "('roles', ['analyst']), ('sub', 'alice')]"
    )
    assert at.text[1].value == "analyst=True"
    at.user = {}
    at.run()
    assert at.text[0].value == "user=[('is_logged_in', False)]"
    assert at.text[1].value == "analyst=False"


def protected():
    import blitnoi as st

    st.ext.auth.require("analyst", "admin", message=st.session_state.get("message"))
    st.text("the report")


def test_require_stops_who_lacks_the_role_and_sends_the_anonymous_to_sign_in():
    at = AppTest.from_function(protected)
    at.user = {}
    at.run()
    assert not at.text
    assert not at.error
    assert not at.exception
    at.user = signed_in("bob")
    at.run()
    assert [error.value for error in at.error] == [
        "You do not have access to this page."
    ]
    assert not at.text
    at.session_state["message"] = "Analysts only."
    at.run()
    assert [error.value for error in at.error] == ["Analysts only."]
    at.user = signed_in("alice", roles=["admin"])
    at.run()
    assert at.text[0].value == "the report"
    assert not at.error


def test_without_providers_login_says_what_it_needs():
    def script():
        import blitnoi as st

        st.ext.auth.login()

    _config._reset()
    at = AppTest.from_function(script).run()
    assert (
        at.exception[0].message == "bn.ext.auth.login() needs blitnoi.auth.providers."
    )


def test_change_password_is_for_local_identities():
    def script():
        import blitnoi as st

        st.ext.auth.change_password()

    at = AppTest.from_function(script)
    at.user = signed_in("alice")
    at.run()
    assert not at.exception
    # An anonymous viewer signs in first: the password page sends them there.
    at.user = {}
    assert not at.run().exception
    at.user = signed_in("alice", provider="ldap")
    at.run()
    assert at.exception[0].message == (
        '"alice" signs in with the directory, which holds its password.'
    )
    at.user = signed_in("alice", provider="google")
    at.run()
    assert at.exception[0].message == (
        '"alice" signs in with google, which holds its password.'
    )


def manage():
    import blitnoi as st

    users = st.ext.auth.users
    users.create("carol", roles=["analyst"])
    st.text(",".join(user.username for user in users.list()))
    st.text(users.invite("carol", base_url="https://app.example.org"))


def test_users_works_on_a_store_in_memory_that_the_test_fills():
    at = AppTest.from_function(manage)
    at.users.create("root", roles=["admin"])
    at.user = signed_in("root", roles=["admin"])
    at.run()
    assert not at.exception
    assert at.text[0].value == "carol,root"
    assert at.text[1].value.startswith(
        "https://app.example.org/_blitnoi/auth/reset?token="
    )
    assert [user.username for user in at.users.list()] == ["carol", "root"]
    # Another test's app has a store of its own.
    assert AppTest.from_function(viewer).users.list() == []


MEMBERS = {
    "list": (),
    "get": ("root",),
    "create": ("dave",),
    "update": ("root",),
    "set_roles": ("root", ["admin"]),
    "disable": ("root",),
    "enable": ("root",),
    "unlock": ("root",),
    "delete": ("root",),
    "invite": ("root",),
    "reset_link": ("root",),
    "sign_ins": ("root",),
    "revoke_sign_ins": ("root",),
}


def test_every_member_of_users_needs_an_administrator_role():
    def script(members):
        import blitnoi as st
        from blitnoi.errors import StreamlitAPIException

        for name, arguments in members.items():
            try:
                getattr(st.ext.auth.users, name)(*arguments)
            except StreamlitAPIException as error:
                st.text(f"{name}: {error.error_id}: {error}")

    at = AppTest.from_function(script, args=(MEMBERS,))
    at.users.create("root", roles=["admin"])
    at.user = signed_in("alice", roles=["analyst"])
    at.run()
    assert [text.value for text in at.text] == [
        f"{name}: auth-admin-required: Managing accounts needs one of the roles admin."
        for name in MEMBERS
    ]
    assert not at.exception
    assert [user.username for user in at.users.list()] == ["root"]


def panel():
    import blitnoi as st

    st.ext.auth.admin_panel()


def test_the_admin_panel_is_for_administrators():
    at = AppTest.from_function(panel)
    at.user = signed_in("alice")
    at.run()
    assert [error.value for error in at.error] == [
        "You do not have access to this page."
    ]
    assert not at.dataframe
    assert not at.button


def test_the_admin_panel_lists_accounts_and_manages_them():
    at = AppTest.from_function(panel)
    at.users.create("root", roles=["admin"], name="Root")
    at.users.create("alice", email="alice@example.org")
    at.user = signed_in("root", roles=["admin"])
    at.run()
    assert not at.exception
    listed = at.dataframe[0].value
    assert list(listed["Username"]) == ["alice", "root"]
    assert list(listed["State"]) == ["invited", "invited"]
    assert list(listed["Roles"]) == ["", "admin"]

    at.selectbox(key="_bn_auth_account").select("alice").run()
    at.button(key="_bn_auth_toggle").click().run()
    assert not at.exception
    assert at.users.get("alice").enabled is False
    assert list(at.dataframe[0].value["State"]) == ["disabled", "invited"]

    # The last administrator cannot be disabled: the panel says so.
    at.selectbox(key="_bn_auth_account").select("root").run()
    at.button(key="_bn_auth_toggle").click().run()
    assert [error.value for error in at.error] == ['"root" is the last administrator.']
    assert at.users.get("root").enabled is True


def test_an_export_says_why_a_run_that_requires_a_viewer_stopped(capsys):
    pytest.importorskip("google.protobuf")
    from blitnoi import _export
    from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg

    started, redirect = ForwardMsg(), ForwardMsg()
    started.new_session.main_script_path = "app.py"
    redirect.auth_redirect.url = "/_blitnoi/auth/login?next=%2F"
    page = _export.snapshot([started, redirect], script_path="app.py")
    assert page.sent_to_sign_in
    _export.warn(page)
    assert "an export runs the script with no viewer" in capsys.readouterr().err
    assert not _export.snapshot([started], script_path="app.py").sent_to_sign_in
