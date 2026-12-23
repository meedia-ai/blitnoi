# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The sign-in pages Blitnoï serves (docs/specs/speci_issue_8518.md, FR-6 to
FR-9, FR-12, FR-13): what they are, the form's token, `next`, one failure
for every cause, the password and the reset pages."""

import re
from urllib.parse import parse_qs, urlencode, urlparse

import pytest

from blitnoi import _auth, _auth_local, _auth_pages, _config, _i18n, _json
from blitnoi._auth_store import SqliteStore

PASSWORD = "a rather long passphrase"
HOST = "app.example.org"
ORIGIN = f"https://{HOST}"


def option(key: str, value) -> None:
    _config._ensure_loaded()
    _config._set_option(key, value, _config._USER_DEFINED)


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    _config._reset()
    option("blitnoi.auth.providers", ["password"])
    option("blitnoi.users.hashMemory", 8192)
    option("blitnoi.users.hashTime", 1)
    option("server.cookieSecret", "s" * 40)
    monkeypatch.setattr(_auth_local, "_store", SqliteStore(":memory:"))
    monkeypatch.setattr(_auth_local, "_dummy_hash", None)
    yield
    _config._reset()


def account(username="alice", password=PASSWORD, **fields):
    _auth_local.users.create(username, **fields)
    if password:
        _auth_local.set_password(_auth_local.normalize_username(username)[0], password)


class Browser:
    """Cookies and forms, as a browser without JavaScript keeps and posts
    them."""

    def __init__(self) -> None:
        self.cookies: dict[str, str] = {}

    def request(self, route, method="GET", query="", form=None, headers=()):
        sent = [("host", HOST), *headers]
        if self.cookies:
            cookie = "; ".join(
                f"{name}={value}" for name, value in self.cookies.items()
            )
            sent.append(("cookie", cookie))
        body = b""
        if method == "POST":
            sent += [("content-type", "application/x-www-form-urlencoded")]
            if not any(name == "origin" for name, _ in headers):
                sent.append(("origin", ORIGIN))
            body = urlencode(form or {}).encode()
        status, answered, content = _auth_pages.handle(
            route, method, query, sent, body, "10.0.0.1"
        )
        for name, value in answered:
            if name == "set-cookie":
                pair = value.split(";", maxsplit=1)[0]
                key, _, cookie_value = pair.partition("=")
                if "Max-Age=0" in value or "max-age=0" in value.lower():
                    self.cookies.pop(key.strip(), None)
                else:
                    self.cookies[key.strip()] = cookie_value.strip('"')
        return status, dict(answered), content.decode(), answered

    def token(self, route="login", query="") -> str:
        _, _, page, _ = self.request(route, query=query)
        return re.search(r'name="csrf" value="([0-9a-f]+)"', page)[1]

    def sign_in(self, username="alice", password=PASSWORD, next="/"):  # noqa: A002
        token = self.token()
        return self.request(
            "login",
            "POST",
            form={
                "csrf": token,
                "next": next,
                "username": username,
                "password": password,
            },
        )


def test_without_providers_nor_the_gate_there_is_no_such_page():
    _config._reset()
    for route in ("login", "password", "reset"):
        assert _auth_pages.handle(route, "GET", "", [], b"", "")[0] == 404
    option("blitnoi.auth.providers", ["password"])
    assert _auth_pages.handle("elsewhere", "GET", "", [], b"", "")[0] == 404
    assert _auth_pages.handle("login", "PUT", "", [], b"", "")[0] == 405


def test_the_sign_in_page_is_a_document_without_any_script():
    status, headers, page, _ = Browser().request("login")
    assert status == 200
    assert headers["content-type"] == "text/html; charset=utf-8"
    assert headers["cache-control"] == "no-store"
    assert headers["referrer-policy"] == "no-referrer"
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["content-security-policy"] == (
        "default-src 'none'; style-src 'unsafe-inline'; font-src 'self'; "
        "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
    )
    lowered = page.lower()
    for forbidden in (
        "<script",
        "<img",
        "<link",
        "<iframe",
        "javascript:",
        "@import",
        "http",
    ):
        assert forbidden not in lowered, forbidden
    # All the page loads is the font of the app's theme, from the server.
    assert lowered.count("url(") == 1
    assert 'src:url("/_blitnoi/auth/font/sans-serif") format("woff2")' in page
    assert '<html lang="en">' in page
    assert "<h1>Sign in</h1>" in page


def test_every_field_has_a_label_and_what_password_managers_read():
    _, _, page, _ = Browser().request("login")
    assert '<label for="username">Username</label>' in page
    assert '<label for="password">Password</label>' in page
    assert 'id="username" name="username" type="text" autocomplete="username"' in page
    assert (
        'id="password" name="password" type="password" autocomplete="current-password"'
        in page
    )
    assert 'role="alert"' not in page


def test_the_forms_token_is_a_strict_http_only_cookie_and_its_hmac():
    browser = Browser()
    _, _, page, answered = browser.request("login")
    cookie = next(value for name, value in answered if name == "set-cookie")
    assert cookie.startswith("blitnoi_auth_csrf=")
    assert "Path=/_blitnoi/auth" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=Strict" in cookie
    field = re.search(r'name="csrf" value="([0-9a-f]+)"', page)[1]
    assert field != browser.cookies["blitnoi_auth_csrf"]
    assert field == _auth_pages._csrf_field(browser.cookies["blitnoi_auth_csrf"])


@pytest.mark.parametrize(
    "headers",
    [
        [("origin", "https://evil.example.org")],
        [("origin", "https://evil.example.org"), ("sec-fetch-site", "same-origin")],
        [("origin", "null"), ("sec-fetch-site", "cross-site")],
        [("origin", ORIGIN), ("sec-fetch-site", "cross-site")],
        [("origin", ORIGIN), ("sec-fetch-site", "same-site")],
        [("origin", ORIGIN), ("sec-fetch-site", "none")],
    ],
)
def test_a_form_posted_from_another_origin_is_refused_and_sets_no_cookie(headers):
    account()
    browser = Browser()
    token = browser.token()
    form = {"csrf": token, "username": "alice", "password": PASSWORD}
    status, _, _, answered = browser.request(
        "login", "POST", form=form, headers=headers
    )
    assert status == 403
    assert not [value for name, value in answered if name == "set-cookie"]


def test_a_browser_sends_origin_null_with_the_forms_of_a_no_referrer_page():
    # As Chromium, Firefox and Safari do, since the pages' Referrer-Policy
    # is no-referrer: Sec-Fetch-Site says where the form comes from.
    account()
    browser = Browser()
    headers = [("origin", "null"), ("sec-fetch-site", "same-origin")]
    token = browser.token()
    form = {"csrf": token, "username": "alice", "password": PASSWORD}
    status, _, _, _ = browser.request("login", "POST", form=form, headers=headers)
    assert status == 303
    payload = _json.loads(
        _auth.decode_signed_value(
            "s" * 40, "_streamlit_user", browser.cookies["_streamlit_user"]
        )
    )
    # The origin the WebSocket's is compared with is the page's all the same.
    assert payload["origin"] == f"http://{HOST}"
    # A browser that sends neither header is left to the token, whose
    # SameSite=Strict cookie no cross-site request carries.
    assert (
        Browser().request("login", "POST", form=form, headers=[("origin", "null")])[0]
        == 403
    )


def test_a_form_without_its_token_is_refused():
    account()
    browser = Browser()
    token = browser.token()
    form = {"username": "alice", "password": PASSWORD}
    assert browser.request("login", "POST", form=form)[0] == 403
    assert browser.request("login", "POST", form={**form, "csrf": "0" * 64})[0] == 403
    # The token of another browser's cookie.
    other = Browser()
    assert other.request("login", "POST", form={**form, "csrf": token})[0] == 403
    assert browser.request("login", "POST", form={**form, "csrf": token})[0] == 303


def test_a_sign_in_sets_the_cookie_st_login_sets_and_comes_back_to_next():
    account(name="Alice Martin", roles=["analyst"])
    browser = Browser()
    status, headers, _, answered = browser.sign_in(next="/reports?year=2026")
    assert status == 303
    assert headers["location"] == "/reports?year=2026"
    cookie = next(
        value for name, value in answered
        if name == "set-cookie" and value.startswith("_streamlit_user=")
    )  # fmt: skip
    assert "HttpOnly" in cookie
    assert "SameSite=lax" in cookie
    assert "Max-Age=2592000" in cookie
    assert "Path=/" in cookie
    assert not any("_streamlit_user_tokens=" in value and "Max-Age=0" not in value
                   for name, value in answered if name == "set-cookie")  # fmt: skip
    raw = _auth.decode_signed_value(
        "s" * 40, "_streamlit_user", browser.cookies["_streamlit_user"]
    )
    payload = _json.loads(raw)
    assert payload["origin"] == ORIGIN
    assert payload["preferred_username"] == "alice"
    assert "Alice Martin" not in raw.decode()
    assert "analyst" not in raw.decode()

    # The identity the WebSocket then tells the script.
    cookie_header = f"_streamlit_user={browser.cookies['_streamlit_user']}"
    info = _json.loads(
        _auth.user_info_for_connection(
            [("origin", ORIGIN), ("cookie", cookie_header)], True
        )
    )
    assert info["is_logged_in"] is True
    assert info["provider"] == "password"
    assert (info["name"], info["roles"]) == ("Alice Martin", ["analyst"])
    assert "sid" not in info
    assert "iat" not in info
    assert _auth.has_identity([("cookie", cookie_header)])
    # From another origin, the cookie is no identity, as st.login's.
    elsewhere = [("origin", "https://elsewhere.example.org"), ("cookie", cookie_header)]
    assert _json.loads(_auth.user_info_for_connection(elsewhere, True)) == {}


def test_every_cause_of_failure_gives_the_same_page_byte_for_byte():
    account()
    account("outsider")

    def failed(password=PASSWORD):
        browser = Browser()
        status, _, page, _ = browser.sign_in("alice", password)
        assert status == 200
        return re.sub(r'name="csrf" value="[0-9a-f]+"', "", page)

    wrong = failed("not the passphrase at all")
    _auth_local.users.disable("alice")
    disabled = failed()
    _auth_local.users.delete("alice")
    unknown = failed()
    assert wrong == disabled == unknown
    assert (
        '<p class="error" id="error" role="alert">Incorrect username or password.</p>'
        in wrong
    )
    # The username is kept, the password is not, and the fields name the error.
    assert 'value="alice"' in wrong
    assert PASSWORD not in wrong
    assert wrong.count('aria-describedby="error"') == 2
    assert wrong.count("autofocus") == 1


@pytest.mark.parametrize(
    "target",
    [
        "https://example.org/",
        "//example.org",
        "/\\example.org",
        "\\\\example.org",
        "javascript:alert(1)",
        "example.org",
        "/ok\r\nSet-Cookie: a=b",
        "/_blitnoi/auth/login",
        "",
    ],
)
def test_next_is_kept_only_if_it_is_a_path_of_the_app(target):
    assert _auth_pages.safe_next(target) == "/"
    account()
    assert Browser().sign_in(next=target)[1]["location"] == "/"


def test_next_stays_below_the_base_url_path():
    option("server.baseUrlPath", "team/app")
    assert _auth_pages.safe_next("/team/app/page?a=1") == "/team/app/page?a=1"
    assert _auth_pages.safe_next("/team/app") == "/team/app"
    assert _auth_pages.safe_next("/team/application") == "/team/app/"
    assert _auth_pages.safe_next("/other") == "/team/app/"
    _, _, page, answered = Browser().request("login")
    assert 'action="/team/app/_blitnoi/auth/login"' in page
    assert "Path=/team/app/_blitnoi/auth" in next(
        v for n, v in answered if n == "set-cookie"
    )


def test_the_sixth_attempt_is_429_with_retry_after():
    account()
    browser = Browser()
    for _ in range(5):
        assert browser.sign_in(password="wrong passphrase")[0] == 200
    status, headers, page, _ = browser.sign_in()
    assert status == 429
    assert 1 <= int(headers["retry-after"]) <= 60
    assert re.search(r"Too many attempts\. Try again in \d+ seconds\.", page)


def test_a_store_that_cannot_be_reached_says_signing_in_is_unavailable(monkeypatch):
    account()
    browser = Browser()
    token = browser.token()
    monkeypatch.setattr(_auth_local.store(), "get_counter", lambda subject: 1 / 0)
    form = {"csrf": token, "username": "alice", "password": PASSWORD}
    status, headers, page, _ = browser.request("login", "POST", form=form)
    assert status == 503
    assert "retry-after" in headers
    assert "Signing in is unavailable. Try again in a moment." in page


def test_a_signed_in_viewer_is_sent_on_and_a_dead_cookie_is_cleared():
    account()
    browser = Browser()
    browser.sign_in()
    status, headers, _, _ = browser.request("login", query="next=/reports")
    assert (status, headers["location"]) == (303, "/reports")
    _auth_local.users.revoke_sign_ins("alice")
    status, _, _, answered = browser.request("login")
    assert status == 200
    assert "_streamlit_user" not in browser.cookies
    assert any(
        v.startswith("_streamlit_user=") for n, v in answered if n == "set-cookie"
    )


def test_the_password_page_changes_the_password_of_who_is_signed_in():
    account()
    browser = Browser()
    status, headers, _, _ = browser.request("password", query="next=/reports")
    assert status == 303
    assert urlparse(headers["location"]).path == "/_blitnoi/auth/login"
    browser.sign_in()
    token = browser.token("password")
    _, _, page, _ = browser.request("password")
    assert 'autocomplete="current-password"' in page
    assert page.count('autocomplete="new-password"') == 2
    assert "At least 12 characters." in page

    def change(current, new, again=None):
        form = {"csrf": token, "next": "/reports", "current": current, "new": new,
                "again": new if again is None else again}  # fmt: skip
        return browser.request("password", "POST", form=form)

    assert (
        "The two passwords are not the same." in change(PASSWORD, "x" * 20, "y" * 20)[2]
    )
    assert (
        "The current password is incorrect." in change("not it at all", "x y z" * 5)[2]
    )
    assert (
        "The password must be at least 12 characters." in change(PASSWORD, "short")[2]
    )
    assert "This password is too common." in change(PASSWORD, "Password123456")[2]
    status, headers, _, _ = change(PASSWORD, "another long passphrase")
    assert (status, headers["location"]) == (303, "/reports")
    assert Browser().sign_in(password="another long passphrase")[0] == 303


def test_guessing_the_current_password_is_429_with_the_real_wait():
    account()
    browser = Browser()
    browser.sign_in()
    token = browser.token("password")
    form = {
        "csrf": token,
        "current": "a wrong guess",
        "new": "x y z" * 5,
        "again": "x y z" * 5,
    }
    for _ in range(5):
        assert browser.request("password", "POST", form=form)[0] == 200
    form["current"] = PASSWORD
    status, headers, page, _ = browser.request("password", "POST", form=form)
    assert status == 429
    assert 1 <= int(headers["retry-after"]) <= 60
    assert re.search(r"Too many attempts\. Try again in \d+ seconds\.", page)


def test_an_account_that_must_change_goes_to_the_password_page_first():
    account()
    _auth_local.set_password("alice", PASSWORD, must_change=True)
    browser = Browser()
    status, headers, _, _ = browser.sign_in(next="/reports")
    location = urlparse(headers["location"])
    assert (status, location.path) == (303, "/_blitnoi/auth/password")
    assert parse_qs(location.query) == {"next": ["/reports"]}
    cookie_header = f"_streamlit_user={browser.cookies['_streamlit_user']}"
    assert not _auth.has_identity([("cookie", cookie_header)])
    _, _, page, _ = browser.request("password", query=location.query)
    assert "Choose a new password to go on." in page


def test_a_link_leads_to_a_page_where_its_owner_chooses_a_password():
    account(password=None)
    token = _auth_local.users.invite("alice", base_url=ORIGIN).split("token=")[1]
    browser = Browser()
    status, headers, page, _ = browser.request("reset", query=f"token={token}")
    assert status == 200
    assert headers["referrer-policy"] == "no-referrer"
    assert "Choose a password for the account alice." in page
    csrf = re.search(r'name="csrf" value="([0-9a-f]+)"', page)[1]
    form = {"csrf": csrf, "token": token, "new": "short", "again": "short"}
    assert "at least 12 characters" in browser.request("reset", "POST", form=form)[2]
    form.update(new=PASSWORD, again=PASSWORD)
    status, headers, _, _ = browser.request("reset", "POST", form=form)
    assert (status, headers["location"]) == (
        303,
        "/_blitnoi/auth/login?notice=password-set",
    )
    assert (
        "Your password is set."
        in browser.request("login", query="notice=password-set")[2]
    )
    # The link worked once.
    assert browser.request("reset", query=f"token={token}")[0] == 410
    assert browser.request("reset", "POST", form=form)[0] == 410
    assert browser.sign_in()[0] == 303


def test_a_link_that_does_not_work_says_so():
    status, _, page, _ = Browser().request("reset", query="token=nothing")
    assert status == 410
    assert "This link is invalid or has expired." in page


def test_the_pages_follow_the_theme_and_escape_what_the_app_says():
    option("blitnoi.auth.title", "Sales <b>& more</b>")
    option("blitnoi.auth.message", 'Ask "IT" for an account.')
    option("theme.base", "dark")
    option("theme.primaryColor", "#0055ff")
    _, _, page, _ = Browser().request("login")
    assert "Sales &lt;b&gt;&amp; more&lt;/b&gt;" in page
    assert "<b>" not in page
    assert "Ask &quot;IT&quot; for an account." in page
    assert "color-scheme:dark" in page
    assert "--primary:#0055ff;--on-primary:#ffffff" in page
    option("theme.primaryColor", "red;} body{display:none")
    assert "display:none" not in Browser().request("login")[2]


def test_without_a_base_theme_the_pages_follow_the_browser():
    _, _, page, _ = Browser().request("login")
    assert "color-scheme:light dark" in page
    assert "@media (prefers-color-scheme:dark)" in page
    # White on Streamlit's red, as the frontend's primary button, whose shade
    # follows the theme since 1.67.
    assert "--primary:#c53948;--on-primary:#ffffff" in page
    assert "--primary:#cf4250;--on-primary:#ffffff" in page
    assert "--bg:#ffffff;--text:#2f2d2b;--field:#f8f8f7;" in page
    assert "--bg:#171614;--text:#edebe8;--field:#2d2b27;" in page


def test_the_pages_follow_the_colors_and_the_font_of_a_custom_theme():
    option("theme.backgroundColor", "#10141c")
    option("theme.secondaryBackgroundColor", "#1d2330")
    option("theme.font", "serif")
    option("server.baseUrlPath", "sales")
    _, _, page, _ = Browser().request("login")
    # A dark background takes the dark theme's other colors.
    assert "color-scheme:dark;--bg:#10141c;--text:#edebe8;--field:#1d2330;" in page
    assert 'url("/sales/_blitnoi/auth/font/serif")' in page
    assert 'font:400 1rem/1.6 "Source Serif",' in page
    option("theme.backgroundColor", "#fffdf5")
    option("theme.secondaryBackgroundColor", "url(//example.org)")
    _, _, page, _ = Browser().request("login")
    assert "color-scheme:light;--bg:#fffdf5;--text:#2f2d2b;--field:#f8f8f7;" in page
    assert "example.org" not in page


def test_a_primary_color_white_does_not_read_on_gets_a_black_text():
    assert _auth_pages._on("#0055ff") == "#ffffff"
    assert _auth_pages._on("#ffe312") == "#000000"


def over(color: str, background: str) -> str:
    """`color`, `#rrggbb` or `rgba()`, as it shows over `background`."""
    if color.startswith("#"):
        return color
    *channels, alpha = (float(part) for part in color[5:-1].split(","))
    behind = _auth_pages._channels(background)
    mixed = (
        round(alpha * top + (1 - alpha) * low)
        for top, low in zip(channels, behind, strict=True)
    )
    return "#" + "".join(f"{value:02x}" for value in mixed)


def contrast(first: str, second: str) -> float:
    lighter, darker = sorted(
        (_auth_pages._luminance(first), _auth_pages._luminance(second)), reverse=True
    )
    return (lighter + 0.05) / (darker + 0.05)


@pytest.mark.parametrize("palette", [_auth_pages._LIGHT, _auth_pages._DARK])
def test_the_texts_of_both_themes_meet_wcag_aa_contrasts(palette):
    bg = palette["bg"]
    faded = _auth_pages._alpha(palette["text"], _auth_pages._FADED_ALPHA)
    assert contrast(palette["text"], bg) >= 4.5
    assert contrast(palette["text"], palette["field"]) >= 4.5
    assert contrast(palette["link"], bg) >= 4.5
    assert contrast(over(faded, bg), bg) >= 4.5
    for kind in ("error", "info"):
        assert contrast(palette[kind], over(palette[f"{kind}-bg"], bg)) >= 4.5


def test_the_texts_come_from_the_apps_catalogs_in_the_browsers_language(monkeypatch):
    monkeypatch.setattr(_i18n.catalogs, "_added", {})
    _i18n.add_translations(
        "fr",
        {
            ("blitnoi", "Sign in"): "Se connecter",
            ("blitnoi", "Username"): "Identifiant",
        },
    )
    _, _, page, _ = Browser().request(
        "login", headers=[("accept-language", "fr-FR,fr;q=0.9")]
    )
    assert '<html lang="fr">' in page
    assert "<h1>Se connecter</h1>" in page
    assert ">Identifiant</label>" in page
    # A text without a translation stays in English.
    assert ">Password</label>" in page
    _, _, page, _ = Browser().request("login", headers=[("accept-language", "de")])
    assert "<h1>Sign in</h1>" in page


def test_the_pages_follow_the_query_parameter_that_carries_the_locale(monkeypatch):
    monkeypatch.setattr(_i18n.catalogs, "_added", {})
    _i18n.add_translations("fr", {("blitnoi", "Sign in"): "Se connecter"})
    option("blitnoi.i18n.queryParam", "lang")
    german = [("accept-language", "de")]
    # On the page's own URL, or on the one the sign-in comes back to.
    assert (
        "<h1>Se connecter</h1>"
        in Browser().request("login", query="lang=fr", headers=german)[2]
    )
    carried = "next=" + "/reports%3Flang%3Dfr"
    assert (
        "<h1>Se connecter</h1>"
        in Browser().request("login", query=carried, headers=german)[2]
    )
    assert (
        "<h1>Sign in</h1>"
        in Browser().request("login", query="lang=xx", headers=german)[2]
    )
    option("blitnoi.i18n.queryParam", "")
    assert (
        "<h1>Sign in</h1>"
        in Browser().request("login", query="lang=fr", headers=german)[2]
    )


def test_every_text_is_in_the_template_of_the_catalogs():
    from pathlib import Path

    template = Path(__file__).parents[1] / "docs" / "i18n" / "blitnoi-builtins.pot"
    names = set(
        re.findall(
            r'^msgid "(.+)"$', template.read_text(encoding="utf-8"), re.MULTILINE
        )
    )
    assert set(_auth_pages.TEXTS.values()) <= names


def test_the_page_lists_the_oidc_providers_and_is_that_list_alone_with_the_gate(
    monkeypatch,
):
    from blitnoi._secrets import AttrDict

    section = AttrDict({
        "redirect_uri": "https://app.example.org/oauth2callback",
        "cookie_secret": "s" * 40,
        "google": {"client_id": "i", "client_secret": "s", "server_metadata_url": "https://g"},
    })  # fmt: skip
    monkeypatch.setattr(_auth, "get_secrets_auth_section", lambda: section)
    _, _, page, _ = Browser().request("login")
    assert "Or sign in with" in page
    assert '<a href="/_blitnoi/auth/login?oidc=google">Sign in with google</a>' in page
    assert 'name="password"' in page

    option("blitnoi.auth.providers", [])
    option("blitnoi.auth.required", True)
    _, _, page, _ = Browser().request("login")
    assert "Sign in with google" in page
    assert "<form" not in page
    assert Browser().request("password")[0] == 404

    option("blitnoi.auth.showOidcProviders", False)
    assert "google" not in Browser().request("login")[2]


@pytest.mark.parametrize("token", ["é" * 64, "短", "x" * 65])
def test_malformed_csrf_is_refused_without_an_exception(token):
    browser = Browser()
    browser.token()
    assert browser.request("login", "POST", form={"csrf": token})[0] == 403


def test_too_many_form_fields_are_refused_without_an_exception():
    browser = Browser()
    token = browser.token()
    form = {"csrf": token, **{f"field{i}": "value" for i in range(16)}}
    assert browser.request("login", "POST", form=form)[0] == 403


@pytest.mark.parametrize("origin", ["https://[", "ftp://app.example.org"])
def test_malformed_origin_is_refused_without_an_exception(origin):
    browser = Browser()
    token = browser.token()
    assert (
        browser.request(
            "login", "POST", form={"csrf": token}, headers=[("origin", origin)]
        )[0]
        == 403
    )


def test_the_cookies_of_a_request_over_https_are_secure():
    account()
    browser = Browser()
    _, _, _, answered = browser.sign_in()
    cookies = [value for name, value in answered if name == "set-cookie"]
    assert any(value.startswith("_streamlit_user=") for value in cookies)
    assert all(value.endswith("; Secure") for value in cookies)

    # Behind a proxy that ends TLS, which says so.
    _, _, _, answered = Browser().request(
        "login", headers=[("x-forwarded-proto", "https")]
    )
    assert [value for name, value in answered if name == "set-cookie"]
    assert all(
        value.endswith("; Secure") for name, value in answered if name == "set-cookie"
    )
    _, _, _, answered = Browser().request("login")
    assert not any(
        "Secure" in value for name, value in answered if name == "set-cookie"
    )


def test_the_cookies_st_login_sets_or_clears_over_https_are_secure():
    from blitnoi import _auth_routes

    cookie = ("cookie", "_streamlit_user=x; _streamlit_user_tokens=y")
    for secure in (("x-forwarded-proto", "https"), ("origin", ORIGIN)):
        _, headers, _ = _auth_routes.handle(
            "logout", "", [("host", HOST), secure, cookie]
        )
        cleared = [value for name, value in headers if name == "set-cookie"]
        assert cleared
        assert all(value.endswith("; Secure") for value in cleared)
    _, headers, _ = _auth_routes.handle("logout", "", [("host", HOST), cookie])
    assert not any("Secure" in value for name, value in headers if name == "set-cookie")
    option("server.sslCertFile", "cert.pem")
    _, headers, _ = _auth_routes.handle("logout", "", [("host", HOST), cookie])
    assert all(
        value.endswith("; Secure") for name, value in headers if name == "set-cookie"
    )


def test_a_cookie_secure_already_is_not_made_secure_twice():
    from blitnoi import _auth_routes

    headers = [("set-cookie", "a=1; Path=/; secure"), ("location", "/")]
    assert _auth_routes.secure_cookies(headers) == headers
