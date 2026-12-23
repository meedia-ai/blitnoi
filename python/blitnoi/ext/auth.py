# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Accounts and sign-in: a Blitnoï extension
(docs/specs/speci_issue_8518.md).

With `blitnoi.auth.providers`, viewers sign in on a page Blitnoï serves, with
a password the app's user store holds (`"password"`), or the one of the
company's directory (`"ldap"`). Who signed in is `st.user`, as after
`st.login`, and `st.logout()` signs out.

    import blitnoi as bn

    bn.ext.auth.require("analyst", "admin")   # one of these roles
    if bn.ext.auth.has_role("admin"):
        bn.ext.auth.admin_panel()

A password never reaches the script: no function here takes or returns one.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from urllib.parse import urlencode, urlparse

from blitnoi import _auth_local, _blitnoi, _config
from blitnoi._auth_local import SignIn, User, Users
from blitnoi._auth_store import SqlAlchemyStore, SqliteStore, UserStore
from blitnoi._execution import stop
from blitnoi._state import current
from blitnoi._user import make_url_path
from blitnoi.errors import StreamlitAPIException

__all__ = [
    "SignIn",
    "SqlAlchemyStore",
    "SqliteStore",
    "User",
    "UserStore",
    "admin_panel",
    "change_password",
    "has_role",
    "login",
    "require",
    "users",
]

# Blitnoï extension: the accounts of the user store. Members: list, get,
# create, update, set_roles, disable, enable, unlock, delete, invite,
# reset_link, sign_ins and revoke_sign_ins. None takes or returns a password.
users: Users = _auth_local.users

_NO_ACCESS = "You do not have access to this page."


def _page(route: str) -> str:
    base = _config.get_option("server.baseUrlPath") or ""
    return make_url_path(base, f"/_blitnoi/auth/{route}")


def _here() -> str:
    """The page the viewer is on, with its query parameters, as a path."""
    import blitnoi as st  # noqa: PLC0415

    base = make_url_path(_config.get_option("server.baseUrlPath") or "", "/")
    url = st.context.url
    path = urlparse(url).path if url else base
    query = urlencode(st.query_params.to_dict(), doseq=True)
    return f"{path or base}?{query}" if query else (path or base)


def _send(route: str, next: str | None) -> None:  # noqa: A002
    if current() is None:
        return
    target = next if next is not None else _here()
    _blitnoi.auth_redirect(f"{_page(route)}?{urlencode({'next': target})}")


def login(next: str | None = None) -> None:  # noqa: A002
    """Send the browser to Blitnoï's sign-in page: a Blitnoï extension.

    After the sign-in the browser comes back to `next`, a path of the app,
    by default the page and the query parameters it was on. `st.login()`
    with no argument does the same when `blitnoi.auth.providers` is set and
    `[auth]` has no default provider.
    """
    from blitnoi import _gateway  # noqa: PLC0415

    if _gateway.LOGIN_URL:
        # Behind a gateway, its sign-in (docs/specs/gateway_contract.md,
        # FR-9).
        if current() is not None:
            _blitnoi.auth_redirect(_gateway.login_location(next))
        return
    if not _auth_local.providers():
        raise StreamlitAPIException(
            "bn.ext.auth.login() needs blitnoi.auth.providers.",
            error_id="auth-no-provider",
        )
    _send("login", next)


def change_password(next: str | None = None) -> None:  # noqa: A002
    """Send the browser to the page where a signed-in viewer changes their
    password: a Blitnoï extension.

    An anonymous viewer signs in first. Raises for an identity whose
    password is not Blitnoï's: the directory's, or an OpenID Connect
    provider's."""
    context = current()
    if context is None:
        return
    info = context.user_info
    provider = info.get("provider")
    if info.get("is_logged_in") and provider != "password":
        shown = info.get("preferred_username") or info.get("email") or "The viewer"
        holder = "the directory" if provider == "ldap" else str(provider or "a proxy")
        raise StreamlitAPIException(
            f'"{shown}" signs in with {holder}, which holds its password.',
            error_id="auth-not-local",
        )
    if not _auth_local.providers():
        raise StreamlitAPIException(
            "bn.ext.auth.change_password() needs blitnoi.auth.providers.",
            error_id="auth-no-provider",
        )
    # The password page sends whoever has not signed in to the sign-in page.
    _send("password", next)


def _viewer_roles() -> tuple[bool, set[str]]:
    context = current()
    if context is None:
        return False, set()
    info = context.user_info
    roles: Any = info.get("roles") or ()
    if isinstance(roles, str):
        roles = [roles]
    return bool(info.get("is_logged_in")), {str(role) for role in roles}


def has_role(*roles: str) -> bool:
    """Whether the viewer has one of `roles`: a Blitnoï extension. It reads
    `st.user.roles`, so it also works with an OpenID Connect provider that
    puts a `roles` claim there."""
    _auth_local.check_roles(roles)
    return bool(_viewer_roles()[1] & set(roles))


def require(*roles: str, message: str | None = None) -> None:
    """Let only a signed-in viewer go on, with one of `roles` when given:
    a Blitnoï extension.

    An anonymous viewer is sent to the sign-in page, as `login()` does. A
    viewer without any of the roles sees `message`, by default "You do not
    have access to this page.", and the run stops, as `st.stop()` stops it.
    """
    import blitnoi as st  # noqa: PLC0415

    _auth_local.check_roles(roles)
    if current() is None:
        return
    signed_in, held = _viewer_roles()
    if not signed_in:
        if _auth_local.providers():
            login()
        else:
            # Behind a gateway, its sign-in (docs/specs/gateway_contract.md,
            # FR-7).
            st.login()
        stop()
    if roles and not held & set(roles):
        st.error(message if message is not None else _NO_ACCESS)
        stop()


# The admin panel (FR-19), made of Streamlit's own elements.


def _when(moment: Any) -> str:
    return moment.strftime("%Y-%m-%d %H:%M") if moment else ""


def _state(user: User) -> str:
    if not user.enabled:
        return "disabled"
    if user.locked_until is not None:
        return "locked"
    if user.must_change:
        return "must change password"
    if user.provider == "password" and user.password_changed_at is None:
        return "invited"
    return "active"


def _attempt(action: Any, *arguments: Any, **keywords: Any) -> tuple[bool, Any]:
    import blitnoi as st  # noqa: PLC0415

    try:
        return True, action(*arguments, **keywords)
    except StreamlitAPIException as error:
        st.error(str(error))
        return False, None


def _show_link(link: str, what: str) -> None:
    import blitnoi as st  # noqa: PLC0415

    st.success(f"{what} Give it to the account's owner: it is shown once.")
    st.code(link, language=None)


def _roles_input(label: str, default: Iterable[str], key: str) -> list[str]:
    import blitnoi as st  # noqa: PLC0415

    text = st.text_input(
        label, ", ".join(default), key=key, help="Separated by commas."
    )
    return [role.strip() for role in (text or "").split(",") if role.strip()]


def admin_panel() -> None:
    """Render account management, with Streamlit's own elements: a Blitnoï
    extension.

    The list of accounts with their state, and dialogs to create, invite,
    grant roles, disable, unlock, reset and end sign-ins. A link is shown
    once, for the administrator to copy. It needs a viewer with one of
    `blitnoi.auth.adminRoles`, and shows `require`'s message to anyone else.
    """
    import blitnoi as st  # noqa: PLC0415

    signed_in, held = _viewer_roles()
    if not signed_in or not held & set(_auth_local.admin_roles()):
        st.error(_NO_ACCESS)
        return

    @st.dialog("Create an account")
    def create() -> None:
        username = st.text_input("Username", key="_bn_auth_new_username")
        name = st.text_input("Name", key="_bn_auth_new_name")
        email = st.text_input("Email", key="_bn_auth_new_email")
        roles = _roles_input("Roles", (), "_bn_auth_new_roles")
        st.caption(
            "The account has no password: nobody can sign in to it until its "
            "owner follows the invitation."
        )
        if st.button("Create and invite", type="primary", key="_bn_auth_new_submit"):
            created, _ = _attempt(
                users.create,
                username,
                name=name or None,
                email=email or None,
                roles=roles,
            )
            if created:
                done, link = _attempt(users.invite, username)
                if done:
                    _show_link(
                        link, "The account is created, and this is its invitation."
                    )

    @st.dialog("Roles")
    def grant(user: User) -> None:
        roles = _roles_input(
            f"Roles of {user.username}", user.local_roles, "_bn_auth_roles"
        )
        mapped = sorted(set(user.roles) - set(user.local_roles))
        if mapped:
            st.caption(f"From the directory's groups: {', '.join(mapped)}.")
        if st.button("Save", type="primary", key="_bn_auth_roles_submit"):
            saved, _ = _attempt(users.set_roles, user.username, roles)
            if saved:
                st.rerun()

    @st.dialog("Link")
    def link(user: User, kind: str) -> None:
        make = users.invite if kind == "invite" else users.reset_link
        what = "an invitation" if kind == "invite" else "a reset link"
        st.write(
            f"Make {what} for **{user.username}**. Its older links stop working, "
            "and choosing a password through it ends the account's sign-ins."
        )
        if st.button("Make the link", type="primary", key="_bn_auth_link_submit"):
            made, url = _attempt(make, user.username)
            if made:
                _show_link(url, "This is the link.")

    @st.dialog("Sign-ins")
    def sign_ins(user: User) -> None:
        rows = [
            {
                "Since": _when(row.created_at),
                "Until": _when(row.expires_at),
                "Address": row.address,
                "Browser": row.user_agent,
            }
            for row in users.sign_ins(user.username)
        ]
        if rows:
            st.dataframe(rows, hide_index=True)
        else:
            st.write(f"{user.username} is not signed in anywhere.")
        if rows and st.button("End them all", type="primary", key="_bn_auth_revoke"):
            ended, _ = _attempt(users.revoke_sign_ins, user.username)
            if ended:
                st.rerun()

    @st.dialog("Delete the account")
    def delete(user: User) -> None:
        st.write(f"Delete **{user.username}**, its sign-ins and its links?")
        if st.button("Delete", type="primary", key="_bn_auth_delete_submit"):
            deleted, _ = _attempt(users.delete, user.username)
            if deleted:
                st.rerun()

    accounts = users.list()
    st.dataframe(
        [
            {
                "Username": user.username,
                "Name": user.name or "",
                "Email": user.email or "",
                "Provider": user.provider,
                "Roles": ", ".join(user.roles),
                "State": _state(user),
                "Last sign-in": _when(user.last_login_at),
            }
            for user in accounts
        ],
        hide_index=True,
    )
    if st.button("Create an account", key="_bn_auth_create"):
        create()
    if not accounts:
        return
    by_name = {user.username: user for user in accounts}
    chosen = by_name[st.selectbox("Account", list(by_name), key="_bn_auth_account")]
    local = chosen.provider == "password"
    first, second, third, fourth = st.columns(4)
    if first.button("Roles", key="_bn_auth_grant"):
        grant(chosen)
    if second.button("Sign-ins", key="_bn_auth_sign_ins"):
        sign_ins(chosen)
    if third.button("Invite", key="_bn_auth_invite", disabled=not local):
        link(chosen, "invite")
    if fourth.button("Reset password", key="_bn_auth_reset", disabled=not local):
        link(chosen, "reset")
    first, second, third, _ = st.columns(4)
    toggle = "Disable" if chosen.enabled else "Enable"
    if first.button(toggle, key="_bn_auth_toggle"):
        action = users.disable if chosen.enabled else users.enable
        if _attempt(action, chosen.username)[0]:
            st.rerun()
    if (
        second.button(
            "Unlock", key="_bn_auth_unlock", disabled=chosen.locked_until is None
        )
        and _attempt(users.unlock, chosen.username)[0]
    ):
        st.rerun()
    if third.button("Delete", key="_bn_auth_delete"):
        delete(chosen)
