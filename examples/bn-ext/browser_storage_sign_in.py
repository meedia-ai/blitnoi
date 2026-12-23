# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Signing in with a cookie no script of the page can read: the token goes
in an `HttpOnly` cookie, which the server sets with a `Set-Cookie` header,
and the app finds the viewer from it on every visit; a consent cookie, which
the page may set itself, remembers the banner's answer (Blitnoï extension,
docs/specs/speci_issue_5105.md). The accounts are made up."""

import secrets
from urllib.parse import urlparse

import blitnoi as bn

COOKIE = "demo_session"
YEAR = 365 * 24 * 3600


@bn.cache_resource
def signed_in() -> dict[str, str]:
    """The server's own record of the tokens it gave, by token: the cookie
    holds a token, never who the viewer is."""
    return {}


# `Secure` cookies travel over HTTPS, and browsers accept them from
# localhost too; over plain HTTP elsewhere, they would refuse them.
url = urlparse(bn.context.url or "http://localhost")
secure = url.scheme == "https" or url.hostname in {"localhost", "127.0.0.1"}

bn.title("Members' corner")

if bn.ext.cookies.get("consent") is None:
    with bn.container(border=True):
        bn.write(
            "This page keeps a cookie to remember that you signed in, and one "
            "for this answer. Nothing else."
        )
        agree, refuse = bn.columns(2)
        if agree.button("Accept", type="primary"):
            bn.ext.cookies.set("consent", "yes", max_age=YEAR, secure=secure)
            bn.rerun()
        if refuse.button("Refuse"):
            bn.ext.cookies.set("consent", "no", max_age=YEAR, secure=secure)
            bn.rerun()
    bn.stop()

if not bn.ext.cookies.available:
    bn.warning("This browser refuses cookies: signing in lasts until the page closes.")

token = bn.ext.cookies.get(COOKIE)
name = signed_in().get(token) if token else None

if name is None:
    with bn.form("sign_in"):
        entered = bn.text_input("Your name")
        remember = bn.checkbox(
            "Keep me signed in for 30 days", disabled=bn.ext.cookies["consent"] != "yes"
        )
        if bn.form_submit_button("Sign in", type="primary") and entered:
            token = secrets.token_urlsafe(24)
            signed_in()[token] = entered
            bn.ext.cookies.set(
                COOKIE,
                token,
                # Without max_age, the cookie goes when the browser closes.
                max_age=30 * 24 * 3600 if remember else None,
                httponly=True,
                secure=secure,
                samesite="strict",
            )
            bn.rerun()
else:
    bn.success(f"Welcome back, {name}.")
    bn.caption(
        "The token is in an HttpOnly cookie: `document.cookie` does not show "
        "it, and a script injected into the page could not read it."
    )
    if bn.button("Sign out"):
        signed_in().pop(token, None)
        # A page cannot remove an HttpOnly cookie: the server does.
        bn.ext.cookies.delete(COOKIE)
        bn.rerun()

with bn.expander("What this browser sent"):
    bn.write(
        {
            cookie: "…" if cookie == COOKIE else value
            for cookie, value in bn.ext.cookies.items()
        }
    )
