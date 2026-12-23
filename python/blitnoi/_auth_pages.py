# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The sign-in pages Blitnoï serves below `/_blitnoi/auth/`, a Blitnoï
extension (docs/specs/speci_issue_8518.md, FR-6 to FR-9, FR-12, FR-13):
`login`, the sign-in form, `password`, where a signed-in local viewer
changes their password, and `reset`, where an invitation or a reset link
leads.

They are documents of Blitnoï's own, not the app: plain HTML and an inline
`<style>`, **without any script**, image or resource from elsewhere, and a
`Content-Security-Policy` that enforces it (C-6): all they load is the font
of the app's theme, from the server itself. In a browser, a password
is typed here and nowhere else: it never reaches a widget, the script,
`st.session_state`, a log or a store.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import logging
import secrets
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlparse

from blitnoi import _auth, _auth_local, _auth_routes, _config, _i18n, _json
from blitnoi._auth_routes import _Request, _Response
from blitnoi._user import generate_login_redirect_url, make_url_path

_LOGGER = logging.getLogger(__name__)

PAGES_PATH = "/_blitnoi/auth"
CSRF_COOKIE_NAME = "blitnoi_auth_csrf"
_CSRF_MAX_AGE_SECONDS = 3600
_HEADERS = [
    ("content-type", "text/html; charset=utf-8"),
    ("cache-control", "no-store"),
    ("referrer-policy", "no-referrer"),
    ("x-content-type-options", "nosniff"),
    (
        "content-security-policy",
        (
            "default-src 'none'; style-src 'unsafe-inline'; font-src 'self'; "
            "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
        ),
    ),
]

# The pages' texts, in English: the msgids of the catalogs
# (docs/i18n/blitnoi-builtins.pot), in the context "blitnoi".
TEXTS = {
    "sign-in": "Sign in",
    "username": "Username",
    "password": "Password",
    "failed": "Incorrect username or password.",
    "unavailable": "Signing in is unavailable. Try again in a moment.",
    "throttled": "Too many attempts. Try again in {time}.",
    "busy": "The server is busy. Try again in a moment.",
    "seconds": "{n} seconds",
    "minutes": "{n} minutes",
    "or-sign-in-with": "Or sign in with",
    "sign-in-with": "Sign in with",
    "default-provider": "single sign-on",
    "change-password": "Change your password",
    "must-change": "Choose a new password to go on.",
    "current-password": "Current password",
    "new-password": "New password",
    "new-password-again": "New password, again",
    "save-password": "Change password",
    "choose-password": "Choose your password",
    "choose-password-for": "Choose a password for the account {username}.",
    "set-password": "Set password",
    "password-set": "Your password is set. Sign in with it.",
    "password-changed": "Your password is changed.",
    "back-to-app": "Back to the app",
    "link-invalid": "This link is invalid or has expired. Ask an administrator for a new one.",
    "current-password-wrong": "The current password is incorrect.",
    "passwords-differ": "The two passwords are not the same.",
    "password-too-short": "The password must be at least {n} characters.",
    "password-too-long": "The password must be at most 128 characters.",
    "password-is-own": "The password must not be your username, your email address or the app's name.",
    "password-common": "This password is too common. Choose another.",
    "not-local": "Your password is the directory's: change it there.",
    "password-rules": "At least {n} characters. Any character is allowed, spaces included.",
}


def _asked_locales(query: dict[str, str], next_url: str) -> list[str]:
    """The locale `blitnoi.i18n.queryParam` carries, on the page's own URL or
    on the one the sign-in comes back to: what the app would follow."""
    name = str(_config.get_option("blitnoi.i18n.queryParam") or "")
    if not name:
        return []
    try:
        carried = dict(parse_qsl(urlparse(next_url).query)).get(name, "")
    except ValueError:
        carried = ""
    return [tag for tag in (query.get(name, ""), carried) if tag]


def _translate(
    headers: list[tuple[str, str]], asked: list[str] | None = None
) -> tuple[str, Callable[..., str]]:
    """The pages' language, and what translates a text into it: the
    catalogs of the app, in the language `blitnoi.i18n` chooses, from its
    query parameter then from the browser, English otherwise (FR-7)."""
    chain: tuple[str, ...] = ()
    lang = "en"
    try:
        if _i18n.catalogs.base is None and _auth_local._script_path:
            _i18n.catalogs.base = Path(_auth_local._script_path).resolve().parent
        available = _i18n.available_locales()
        if _i18n.catalogs.locales():
            matched = next(
                (
                    found
                    for tag in (
                        *(
                            normalized
                            for normalized in (
                                _i18n._normalized_or_none(given)
                                for given in asked or ()
                            )
                            if normalized
                        ),
                        *_i18n._accept_language(headers),
                    )
                    if (found := _i18n._match(tag, available))
                ),
                _i18n.default_locale(),
            )
            chain = _i18n._chain(matched, matched)
            lang = matched
    except Exception:  # noqa: BLE001 (a catalog that does not read: English)
        chain = ()

    def translate(key: str, **values: Any) -> str:
        text = TEXTS[key]
        for tag in chain:
            if _i18n.language(tag) == "en":
                break
            try:
                found = _i18n.catalogs.lookup(tag, (_i18n.BUILTIN_CONTEXT, text))
            except Exception:  # noqa: BLE001
                found = None
            if found is not None and isinstance(found[0], str):
                text = found[0]
                break
        return _format(text, values)

    return lang, translate


def _format(text: str, values: dict[str, Any]) -> str:
    for name, value in values.items():
        text = text.replace("{" + name + "}", str(value))
    return text


# The theme (FR-7): the pages look like a form of the app, with the colors,
# sizes and spacings the frontend gives `st.form`, `st.text_input`,
# `st.form_submit_button`, `st.error`, `st.info` and `st.caption`.


def _channels(color: str) -> list[int] | None:
    """The red, green and blue of a `#rgb` or `#rrggbb` color."""
    color = color.strip().lstrip("#")
    if len(color) == 3:
        color = "".join(char * 2 for char in color)
    if len(color) != 6:
        return None
    try:
        return [int(color[index : index + 2], 16) for index in (0, 2, 4)]
    except ValueError:
        return None


def _luminance(color: str) -> float | None:
    channels = _channels(color)
    if channels is None:
        return None
    linear = [
        value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
        for value in (channel / 255 for channel in channels)
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _alpha(color: str, alpha: float) -> str:
    """`color`, a color `_luminance` reads, as transparent as `alpha` says."""
    red, green, blue = _channels(color) or (0, 0, 0)
    return f"rgba({red},{green},{blue},{alpha})"


def _on(color: str) -> str:
    """The color of a text on `color`: white, as the frontend writes on the
    primary color, unless black is all that reads on it."""
    luminance = _luminance(color)
    if luminance is None or 1.05 / (luminance + 0.05) >= 3:
        return "#ffffff"
    return "#000000"


def _safe_css(value: Any) -> str | None:
    """A theme option that can go in a style sheet as it is."""
    text = str(value or "").strip()
    if not text or any(char in text for char in "{}<>;\\\"'/()@"):
        return None
    return text


# The frontend's colors, at its light and dark themes (Streamlit 1.67's
# defaults: #17450, #17467, #17766).
_LIGHT = {
    "bg": "#ffffff",
    "text": "#2f2d2b",
    "field": "#f8f8f7",
    "link": "#244fb4",
    "error": "#9e303b",
    "error-bg": "#fff1f2",
    "info": "#244fb4",
    "info-bg": "#edf5ff",
}
_DARK = {
    "bg": "#171614",
    "text": "#edebe8",
    "field": "#2d2b27",
    "link": "#85b8f8",
    "error": "#f2919a",
    "error-bg": "#412023",
    "info": "#85b8f8",
    "info-bg": "#1e2a3d",
}
# The primary color of each theme, when `theme.primaryColor` is not set.
_LIGHT_PRIMARY = "#c53948"
_DARK_PRIMARY = "#cf4250"
# How transparent the text is as a border, and as a caption: the frontend's
# 0.6 does not read at the light theme (WCAG 2.2, 1.4.3).
_BORDER_ALPHA = 0.2
_FADED_ALPHA = 0.7
# The families of `theme.font`: the name of the font the server sends from
# the frontend bundle (`/_blitnoi/auth/font/`), and what stands in for it.
_FONTS = {
    "sans-serif": ("Source Sans", '"Source Sans 3", system-ui, sans-serif'),
    "serif": ("Source Serif", '"Source Serif 4", Georgia, serif'),
    "monospace": ("Source Code", '"Source Code Pro", ui-monospace, monospace'),
}


def _variables(palette: dict[str, str], primary: str) -> str:
    return (
        "".join(f"--{name}:{value};" for name, value in palette.items())
        + f"--border:{_alpha(palette['text'], _BORDER_ALPHA)};"
        f"--faded:{_alpha(palette['text'], _FADED_ALPHA)};"
        f"--primary:{primary};--on-primary:{_on(primary)};"
        f"--focus:{_alpha(primary, 0.5)};"
    )


def _style() -> str:
    get = _config.get_option
    base = get("theme.base")
    configured = _safe_css(get("theme.primaryColor"))
    if configured is not None and _luminance(configured) is None:
        configured = None
    light_primary = configured or _LIGHT_PRIMARY
    dark_primary = configured or _DARK_PRIMARY
    family = str(get("theme.font") or "sans-serif")
    if family not in _FONTS:
        family = "sans-serif"
    name, fallback = _FONTS[family]
    options = {
        "bg": "theme.backgroundColor",
        "text": "theme.textColor",
        "field": "theme.secondaryBackgroundColor",
    }
    custom = {
        key: value
        for key, option in options.items()
        if (value := _safe_css(get(option))) and _luminance(value) is not None
    }

    def palette(defaults: dict[str, str]) -> dict[str, str]:
        return {**defaults, **custom}

    if base not in {"light", "dark"} and custom:
        # As the frontend does, the theme is the one of the background.
        background = _luminance(custom.get("bg", _LIGHT["bg"])) or 0.0
        base = "light" if background > 0.18 else "dark"
    if base == "dark":
        root = f":root{{color-scheme:dark;{_variables(palette(_DARK), dark_primary)}}}"
    elif base == "light":
        root = (
            f":root{{color-scheme:light;{_variables(palette(_LIGHT), light_primary)}}}"
        )
    else:
        root = (
            f":root{{color-scheme:light dark;{_variables(_LIGHT, light_primary)}}}"
            "@media (prefers-color-scheme:dark){"
            f":root{{{_variables(_DARK, dark_primary)}}}}}"
        )
    font_url = quote(_page_path(f"font/{family}"), safe="/")
    return (
        f'@font-face{{font-family:"{name}";font-weight:200 900;font-display:swap;'
        f'src:url("{font_url}") format("woff2");}}'
        + root
        + f"body{{margin:0;background:var(--bg);color:var(--text);"
        f'font:400 1rem/1.6 "{name}",{fallback};-webkit-font-smoothing:auto;}}'
        "main{box-sizing:border-box;max-width:30rem;margin:0 auto;"
        "padding:min(6rem,12vh) 1rem 4rem;display:flex;flex-direction:column;gap:1rem;}"
        "h1{font-size:clamp(2rem,9vw,2.75rem);font-weight:700;line-height:1.2;"
        "margin:0 0 -1rem;padding:1.25rem 0 1rem;}"
        "p{margin:0;}"
        ".title,.hint{font-size:.875rem;color:var(--faded);}"
        "form{display:flex;flex-direction:column;gap:1rem;margin:0;"
        "padding:calc(1rem - 1px);border:1px solid var(--border);border-radius:.5rem;}"
        "label{display:flex;align-items:center;min-height:1.5rem;margin:0 0 .25rem;"
        "font-size:.875rem;}"
        "input{box-sizing:border-box;width:100%;min-height:2.5rem;padding:.5rem .75rem;"
        "font:inherit;font-size:.875rem;line-height:1.4;color:var(--text);"
        "caret-color:var(--text);background:var(--field);"
        "border:1px solid var(--field);border-radius:.5rem;outline:0;}"
        "input:focus{border-color:var(--primary);}"
        "input[aria-invalid=true]:not(:focus){border-color:var(--error);}"
        "@media (max-width:40rem){input{font-size:1rem;}}"
        ".hint{margin:.25rem 0 0;}"
        "button{width:100%;min-height:2.5rem;margin:0;padding:.25rem .75rem;"
        "font:inherit;font-size:.875rem;color:var(--on-primary);"
        "background:var(--primary);border:1px solid var(--primary);"
        "border-radius:.5rem;cursor:pointer;}"
        "button:hover,button:active,button:focus-visible{"
        "background:color-mix(in srgb,var(--primary),#000 15%);"
        "border-color:color-mix(in srgb,var(--primary),#000 15%);}"
        "button:focus-visible{outline:0;box-shadow:0 0 0 .2rem var(--focus);}"
        ".error,.notice{padding:1rem;border-radius:.5rem;}"
        ".error{color:var(--error);background:var(--error-bg);}"
        ".notice{color:var(--info);background:var(--info-bg);}"
        "a{color:var(--link);}"
        "ul{list-style:none;padding:0;margin:0;}li{margin:0 0 .5rem;}"
        "hr{width:100%;border:0;border-top:1px solid var(--border);margin:2rem 0;}"
    )


# Requests.


def _header(headers: list[tuple[str, str]], name: str) -> str:
    return next((value for key, value in headers if key.lower() == name), "")


def _base_path() -> str:
    return make_url_path(_config.get_option("server.baseUrlPath") or "", "/")


def _page_path(route: str) -> str:
    return make_url_path(
        _config.get_option("server.baseUrlPath") or "", f"{PAGES_PATH}/{route}"
    )


def safe_next(target: str | None) -> str:
    """Where a sign-in comes back to (FR-9): `target` only if it is a path
    below `server.baseUrlPath`, with no scheme, host, backslash or leading
    `//`. Anything else is the app's main page, silently."""
    base = _base_path()
    if not target or not isinstance(target, str):
        return base
    if (
        not target.startswith("/")
        or target.startswith("//")
        or "\\" in target
        or any(ord(char) < 0x20 or ord(char) == 0x7F for char in target)
    ):
        return base
    try:
        parsed = urlparse(target)
    except ValueError:
        return base
    if parsed.scheme or parsed.netloc:
        return base
    prefix = base.rstrip("/")
    if prefix and parsed.path != prefix and not parsed.path.startswith(prefix + "/"):
        return base
    # Never back to a sign-in page, which would come back here.
    if parsed.path.startswith(make_url_path(prefix, PAGES_PATH)):
        return base
    return target


def _request_origin(headers: list[tuple[str, str]]) -> str:
    """The origin the page is served on, which the WebSocket's is compared
    with."""
    origin = _header(headers, "origin")
    if origin.startswith(("http://", "https://")):
        return origin.rstrip("/")
    host = _header(headers, "x-blitnoi-host") or _header(headers, "host")
    secure = (
        _config.get_option("server.sslCertFile")
        or _header(headers, "x-forwarded-proto").lower() == "https"
    )
    return f"{'https' if secure else 'http'}://{host}"


class _PageRequest(_Request):
    """A request to a sign-in page: what the endpoints of `st.login` read of
    one, and whether it came over HTTPS, which makes its cookies `Secure`."""

    def __init__(self, query: str, headers: list[tuple[str, str]]) -> None:
        super().__init__(query, headers)
        self.secure = _auth_routes.came_over_https(headers)


def _is_same_origin(headers: list[tuple[str, str]]) -> bool:
    """Whether a form comes from a page of this origin (FR-8): `Origin`,
    and `Sec-Fetch-Site` when present.

    The pages' `Referrer-Policy: no-referrer` makes browsers send
    `Origin: null` with their forms: `Sec-Fetch-Site` then says where the
    form comes from. A browser that sends neither is left to the form's
    token, whose `SameSite=Strict` cookie no cross-site request carries."""
    site = _header(headers, "sec-fetch-site").lower()
    if site and site != "same-origin":
        return False
    origin = _header(headers, "origin")
    if not origin or origin == "null":
        return True
    host = _header(headers, "x-blitnoi-host") or _header(headers, "host")
    try:
        parsed = urlparse(origin)
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and parsed.netloc.lower() == host.lower()


def _csrf_field(value: str) -> str:
    key = _auth.get_cookie_secret().encode("utf-8")
    return hmac.new(
        key, f"blitnoi-auth-csrf:{value}".encode(), hashlib.sha256
    ).hexdigest()


def _csrf_token(request: _Request, response: _Response) -> str:
    """The form's token: a random value in a cookie, whose HMAC is a hidden
    field. This stops a cross-site sign-in."""
    value = request.cookies.get(CSRF_COOKIE_NAME, "")
    if not (32 <= len(value) <= 64 and value.isascii() and value.isalnum()):
        value = secrets.token_hex(24)
    cookie = (
        f"{CSRF_COOKIE_NAME}={value}; Path={_page_path('').rstrip('/')}; "
        f"Max-Age={_CSRF_MAX_AGE_SECONDS}; HttpOnly; SameSite=Strict"
    )
    response.headers.append(("set-cookie", cookie))
    return _csrf_field(value)


def _csrf_is_valid(request: _Request, form: dict[str, str]) -> bool:
    value = request.cookies.get(CSRF_COOKIE_NAME, "")
    given = form.get("csrf", "")
    return (
        32 <= len(value) <= 64
        and value.isascii()
        and value.isalnum()
        and len(given) == 64
        and given.isascii()
        and hmac.compare_digest(_csrf_field(value), given)
    )


def _sign_in_payload(request: _Request) -> dict[str, Any] | None:
    """The payload of the identity cookie, when it is one of this
    specification's sign-ins."""
    raw = _auth_routes._get_cookie_value_from_request(request, _auth.USER_COOKIE_NAME)
    if not raw:
        return None
    try:
        payload = _json.loads(raw)
    except (_json.JSONDecodeError, UnicodeDecodeError):
        return None
    if isinstance(payload, dict) and _auth_local.is_local_identity(payload):
        return payload
    return None


# Responses.


def _redirect(url: str) -> _Response:
    response = _Response(303)
    response.headers.append(("location", quote(str(url), safe=":/%#?=@[]!$&'()*+,;")))
    response.headers.append(("cache-control", "no-store"))
    return response


def _document(
    status: int,
    lang: str,
    heading: str,
    body: str,
    *,
    retry_after: int = 0,
) -> _Response:
    escape = html.escape
    title = str(_config.get_option("blitnoi.auth.title") or "")
    message = str(_config.get_option("blitnoi.auth.message") or "")
    page_title = f"{heading} · {title}" if title else heading
    document = (
        f'<!doctype html>\n<html lang="{escape(lang, quote=True)}">\n<head>\n'
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="robots" content="noindex">\n'
        f"<title>{escape(page_title)}</title>\n<style>{_style()}</style>\n</head>\n"
        "<body>\n<main>\n"
        + (f'<p class="title">{escape(title)}</p>\n' if title else "")
        + f"<h1>{escape(heading)}</h1>\n"
        + (f"<p>{escape(message)}</p>\n" if message else "")
        + body
        + "</main>\n</body>\n</html>\n"
    )
    response = _Response(status, document.encode("utf-8"))
    response.headers.extend(_HEADERS)
    if retry_after:
        response.headers.append(("retry-after", str(retry_after)))
    return response


def _field(
    name: str,
    label: str,
    *,
    kind: str,
    autocomplete: str,
    value: str = "",
    error_id: str = "",
    autofocus: bool = False,
    hint: str = "",
) -> str:
    escape = html.escape
    described = " ".join(
        part for part in (error_id, f"{name}-hint" if hint else "") if part
    )
    attributes = [
        f'id="{name}"',
        f'name="{name}"',
        f'type="{kind}"',
        f'autocomplete="{autocomplete}"',
        'autocapitalize="none"',
        'spellcheck="false"',
        "required",
        'maxlength="128"',
    ]
    if value:
        attributes.append(f'value="{escape(value, quote=True)}"')
    if described:
        attributes.append(f'aria-describedby="{described}"')
    if error_id:
        attributes.append('aria-invalid="true"')
    if autofocus:
        attributes.append("autofocus")
    field = (
        f'<div>\n<label for="{name}">{escape(label)}</label>\n'
        f"<input {' '.join(attributes)}>\n"
    )
    if hint:
        field += f'<p class="hint" id="{name}-hint">{escape(hint)}</p>\n'
    return field + "</div>\n"


def _alert(text: str) -> str:
    return (
        f'<p class="error" id="error" role="alert">{html.escape(text)}</p>\n'
        if text
        else ""
    )


def _hidden(name: str, value: str) -> str:
    return f'<input type="hidden" name="{name}" value="{html.escape(value, quote=True)}">\n'


def _wait_text(translate: Callable[..., str], seconds: int) -> str:
    if seconds < 120:
        return translate("seconds", n=max(seconds, 1))
    return translate("minutes", n=-(-seconds // 60))


# OpenID Connect providers, which the sign-in page lists (FR-7).


def _oidc_providers() -> list[str]:
    if not _config.get_option("blitnoi.auth.showOidcProviders"):
        return []
    section = _auth.get_secrets_auth_section()
    if not section:
        return []
    names = [
        str(name)
        for name, value in section.items()
        if hasattr(value, "keys")
        and _auth_routes._looks_like_provider_section(dict(value))
    ]
    if _auth.generate_default_provider_section(section).get("client_id"):
        names.insert(0, "default")
    return names


def _oidc_list(translate: Any, *, alone: bool) -> str:
    names = _oidc_providers()
    if not names:
        return ""
    items = []
    for name in names:
        shown = translate("default-provider") if name == "default" else name
        label = f"{translate('sign-in-with')} {shown}"
        href = f"{_page_path('login')}?{urlencode({'oidc': name})}"
        items.append(
            f'<li><a href="{html.escape(href, quote=True)}">{html.escape(label)}</a></li>\n'
        )
    heading = (
        "" if alone else f"<hr>\n<p>{html.escape(translate('or-sign-in-with'))}</p>\n"
    )
    return f"{heading}<ul>\n{''.join(items)}</ul>\n"


# The pages.


def _login_form(
    request: _Request,
    lang: str,
    translate: Any,
    *,
    next_url: str,
    status: int = 200,
    username: str = "",
    error: str = "",
    notice: str = "",
    retry_after: int = 0,
) -> _Response:
    has_form = bool(_auth_local.providers())
    body = f'<p class="notice">{html.escape(notice)}</p>\n' if notice else ""
    response = _Response(status)
    if has_form:
        token = _csrf_token(request, response)
        body += (
            _alert(error)
            + f'<form method="post" action="{html.escape(_page_path("login"), quote=True)}">\n'
            + _hidden("csrf", token)
            + _hidden("next", next_url)
            + _field(
                "username",
                translate("username"),
                kind="text",
                autocomplete="username",
                value=username,
                error_id="error" if error else "",
                autofocus=True,
            )
            + _field(
                "password",
                translate("password"),
                kind="password",
                autocomplete="current-password",
                error_id="error" if error else "",
            )
            + f'<button type="submit">{html.escape(translate("sign-in"))}</button>\n</form>\n'
        )
    body += _oidc_list(translate, alone=not has_form)
    document = _document(
        status, lang, translate("sign-in"), body, retry_after=retry_after
    )
    document.headers.extend(response.headers)
    return document


def _set_identity_cookie(
    response: _Response, request: _Request, payload: dict[str, Any]
) -> None:
    """Sets `_streamlit_user`, signed as `st.login` signs it, with the
    attributes `st.login` gives it and a `Max-Age` of
    `blitnoi.auth.sessionTtl` (FR-3). There is no tokens cookie."""
    _auth_routes._delete_legacy_root_auth_cookies(response)
    _auth_routes._clear_single_auth_cookie_and_chunks(
        response, request, _auth.TOKENS_COOKIE_NAME
    )
    value = _auth.create_signed_value(
        _auth.get_cookie_secret(), _auth.USER_COOKIE_NAME, _json.dumps(payload)
    )
    response.set_cookie(
        _auth.USER_COOKIE_NAME,
        value.decode("utf-8"),
        httponly=True,
        samesite=_auth_routes._AUTH_COOKIE_SAMESITE,
        path=_auth_routes._get_cookie_path(),
        max_age=int(_auth_local.session_ttl()),
    )


def _login(
    request: _Request, method: str, form: dict[str, str], context: _Context
) -> _Response:
    lang, translate = context.lang, context.translate
    if method == "GET":
        oidc = request.query_params.get("oidc")
        if oidc is not None:
            if oidc not in _oidc_providers():
                return _redirect(_page_path("login"))
            return _redirect(generate_login_redirect_url(oidc))
        next_url = safe_next(request.query_params.get("next"))
        payload = _sign_in_payload(request)
        if payload is not None and _auth_local.providers():
            found = _auth_local.account_of_sign_in(payload)
            if found is not None:
                if found[0]["must_change"]:
                    return _redirect(
                        f"{_page_path('password')}?{urlencode({'next': next_url})}"
                    )
                return _redirect(next_url)
        notice = (
            translate("password-set")
            if request.query_params.get("notice") == "password-set"
            else ""
        )
        page = _login_form(request, lang, translate, next_url=next_url, notice=notice)
        if payload is not None:
            # A cookie whose sign-in ended is no identity: it is cleared.
            _auth_routes._clear_auth_cookie(page, request)
        return page
    if not _auth_local.providers():
        return _Response(404, b"Not Found")
    next_url = safe_next(form.get("next"))
    username = form.get("username", "")
    result = _auth_local.sign_in(
        username, form.get("password", ""), context.address, context.user_agent
    )
    shown = username[: _auth_local.MAX_USERNAME_CHARS]
    if result.status == "ok" and result.account is not None:
        target = next_url
        if result.account["must_change"]:
            target = f"{_page_path('password')}?{urlencode({'next': next_url})}"
        response = _redirect(target)
        _set_identity_cookie(
            response,
            request,
            _auth_local.cookie_payload(result.account, result.sid, context.origin),
        )
        return response
    if result.status == "throttled":
        return _login_form(
            request,
            lang,
            translate,
            next_url=next_url,
            status=429,
            username=shown,
            error=translate(
                "throttled", time=_wait_text(translate, result.retry_after)
            ),
            retry_after=result.retry_after,
        )
    if result.status in {"busy", "unavailable"}:
        return _login_form(
            request,
            lang,
            translate,
            next_url=next_url,
            status=503,
            username=shown,
            error=translate(result.status),
            retry_after=result.retry_after or _auth_local.RETRY_AFTER_BUSY_SECONDS,
        )
    # One message for every cause (FR-8).
    return _login_form(
        request,
        lang,
        translate,
        next_url=next_url,
        username=shown,
        error=translate("failed"),
    )


def _password_form(
    request: _Request,
    context: _Context,
    *,
    next_url: str,
    must_change: bool,
    username: str,
    error: str = "",
    error_field: str = "",
    status: int = 200,
    retry_after: int = 0,
) -> _Response:
    translate = context.translate
    minimum = int(_config.get_option("blitnoi.users.minLength"))
    response = _Response(status)
    token = _csrf_token(request, response)

    def field(name: str, label: str, autocomplete: str, hint: str = "") -> str:
        in_error = bool(error) and error_field == name
        return _field(
            name,
            translate(label),
            kind="password",
            autocomplete=autocomplete,
            error_id="error" if in_error else "",
            autofocus=in_error or (not error and name == "current"),
            hint=hint,
        )

    body = (
        (f"<p>{html.escape(translate('must-change'))}</p>\n" if must_change else "")
        + _alert(error)
        + f'<form method="post" action="{html.escape(_page_path("password"), quote=True)}">\n'
        + _hidden("csrf", token)
        + _hidden("next", next_url)
        # Password managers file the new password under this name.
        + f'<input type="text" name="username" autocomplete="username" '
        f'value="{html.escape(username, quote=True)}" hidden readonly>\n'
        + field("current", "current-password", "current-password")
        + field(
            "new",
            "new-password",
            "new-password",
            translate("password-rules", n=minimum),
        )
        + field("again", "new-password-again", "new-password")
        + f'<button type="submit">{html.escape(translate("save-password"))}</button>\n</form>\n'
        + (
            ""
            if must_change
            else f'<p><a href="{html.escape(next_url, quote=True)}">'
            f"{html.escape(translate('back-to-app'))}</a></p>\n"
        )
    )
    document = _document(
        status,
        context.lang,
        translate("change-password"),
        body,
        retry_after=retry_after,
    )
    document.headers.extend(response.headers)
    return document


_NEW_PASSWORD_PROBLEMS = {
    "password-too-short",
    "password-too-long",
    "password-is-own",
    "password-common",
}


def _problem_text(translate: Callable[..., str], problem: str) -> str:
    minimum = int(_config.get_option("blitnoi.users.minLength"))
    return translate(problem, n=minimum)


def _password(
    request: _Request, method: str, form: dict[str, str], context: _Context
) -> _Response:
    translate = context.translate
    next_url = safe_next(
        form.get("next") if method == "POST" else request.query_params.get("next")
    )
    payload = _sign_in_payload(request)
    found = _auth_local.account_of_sign_in(payload, refresh=False) if payload else None
    if found is None or payload is None:
        here = f"{_page_path('password')}?{urlencode({'next': next_url})}"
        return _redirect(f"{_page_path('login')}?{urlencode({'next': here})}")
    account = found[0]
    if account["provider"] != "password":
        body = (
            f"<p>{html.escape(translate('not-local'))}</p>\n"
            f'<p><a href="{html.escape(next_url, quote=True)}">'
            f"{html.escape(translate('back-to-app'))}</a></p>\n"
        )
        return _document(403, context.lang, translate("change-password"), body)
    shared: dict[str, Any] = {
        "next_url": next_url,
        "must_change": account["must_change"],
        "username": account["username"],
    }
    if method == "GET":
        return _password_form(request, context, **shared)
    new = form.get("new", "")
    if new != form.get("again", ""):
        return _password_form(
            request,
            context,
            error=translate("passwords-differ"),
            error_field="again",
            **shared,
        )
    retry_after = 0
    try:
        problem = _auth_local.change_password(
            payload, form.get("current", ""), new, context.address
        )
    except _auth_local.Busy:
        problem, retry_after = "busy", _auth_local.RETRY_AFTER_BUSY_SECONDS
    except _auth_local.Throttled as refused:
        problem, retry_after = "throttled", refused.retry_after
    if problem is None:
        return _redirect(next_url)
    if problem == "signed-out":
        return _redirect(_page_path("login"))
    if problem == "throttled":
        text = translate("throttled", time=_wait_text(translate, retry_after))
    else:
        text = _problem_text(translate, problem)
    return _password_form(
        request,
        context,
        error=text,
        error_field="new" if problem in _NEW_PASSWORD_PROBLEMS else "current",
        status={"throttled": 429, "busy": 503}.get(problem, 200),
        retry_after=retry_after,
        **shared,
    )


def _reset(
    request: _Request, method: str, form: dict[str, str], context: _Context
) -> _Response:
    translate = context.translate
    token = (
        form.get("token", "")
        if method == "POST"
        else request.query_params.get("token", "")
    )
    account = _auth_local.link_account(token)
    if account is None or account["provider"] != "password":
        body = _alert(translate("link-invalid"))
        return _document(410, context.lang, translate("choose-password"), body)

    def page(error: str = "", error_field: str = "new", status: int = 200) -> _Response:
        minimum = int(_config.get_option("blitnoi.users.minLength"))
        response = _Response(status)
        csrf = _csrf_token(request, response)
        body = (
            f"<p>{html.escape(translate('choose-password-for', username=account['username']))}</p>\n"
            + _alert(error)
            + f'<form method="post" action="{html.escape(_page_path("reset"), quote=True)}">\n'
            + _hidden("csrf", csrf)
            + _hidden("token", token)
            + f'<input type="text" name="username" autocomplete="username" '
            f'value="{html.escape(account["username"], quote=True)}" hidden readonly>\n'
            + _field(
                "new",
                translate("new-password"),
                kind="password",
                autocomplete="new-password",
                error_id="error" if error and error_field == "new" else "",
                autofocus=not error or error_field == "new",
                hint=translate("password-rules", n=minimum),
            )
            + _field(
                "again",
                translate("new-password-again"),
                kind="password",
                autocomplete="new-password",
                error_id="error" if error and error_field == "again" else "",
                autofocus=bool(error) and error_field == "again",
            )
            + f'<button type="submit">{html.escape(translate("set-password"))}</button>\n</form>\n'
        )
        document = _document(status, context.lang, translate("choose-password"), body)
        document.headers.extend(response.headers)
        return document

    if method == "GET":
        return page()
    new = form.get("new", "")
    if new != form.get("again", ""):
        return page(translate("passwords-differ"), "again")
    try:
        problem = _auth_local.use_link(token, new, context.address)
    except _auth_local.Busy:
        return page(translate("busy"), status=503)
    if problem == "link-invalid":
        body = _alert(translate("link-invalid"))
        return _document(410, context.lang, translate("choose-password"), body)
    if problem:
        return page(_problem_text(translate, problem))
    return _redirect(f"{_page_path('login')}?notice=password-set")


class _Context:
    """What a page reads of its request besides the form."""

    def __init__(
        self,
        headers: list[tuple[str, str]],
        remote_ip: str,
        asked: list[str] | None = None,
    ) -> None:
        self.lang, self.translate = _translate(headers, asked)
        # An IPv4 address a dual-stack socket reports is that address.
        mapped = remote_ip.lower().removeprefix("::ffff:")
        self.address = mapped if mapped.count(".") == 3 else remote_ip
        self.user_agent = _header(headers, "user-agent")
        self.origin = _request_origin(headers)


_ROUTES = {"login": _login, "password": _password, "reset": _reset}


def _parse_form(headers: list[tuple[str, str]], body: bytes) -> dict[str, str] | None:
    content_type = _header(headers, "content-type").split(";")[0].strip().lower()
    if content_type != "application/x-www-form-urlencoded":
        return None
    try:
        text = body.decode("utf-8")
        return dict(parse_qsl(text, keep_blank_values=True, max_num_fields=16))
    except ValueError:  # UnicodeDecodeError too
        return None


def handle(
    route: str,
    method: str,
    query: str,
    headers: list[tuple[str, str]],
    body: bytes,
    remote_ip: str,
) -> tuple[int, list[tuple[str, str]], bytes]:
    """Answers a request to a sign-in page, as (status, headers, body)."""
    plain = [
        ("content-type", "text/plain; charset=utf-8"),
        ("cache-control", "no-store"),
    ]
    if not _auth_local.in_use() or route not in _ROUTES:
        return 404, plain, b"Not Found"
    if method not in {"GET", "POST"}:
        return 405, [*plain, ("allow", "GET, POST")], b"Method Not Allowed"
    if route != "login" and not _auth_local.providers():
        return 404, plain, b"Not Found"
    request = _PageRequest(query, headers)
    form: dict[str, str] = {}
    if method == "POST":
        parsed = _parse_form(headers, bytes(body))
        # Refused unless it is same-origin and carries the form's token.
        if (
            parsed is None
            or not _is_same_origin(headers)
            or not _csrf_is_valid(request, parsed)
        ):
            return 403, plain, b"Forbidden"
        form = parsed
    try:
        next_url = form.get("next") or request.query_params.get("next") or ""
        asked = _asked_locales(request.query_params, next_url)
        response = _ROUTES[route](
            request, method, form, _Context(headers, remote_ip, asked)
        )
    except Exception:
        _LOGGER.exception("Error answering a sign-in page")
        return 500, plain, b"Internal Server Error"
    if request.secure:
        response.headers = _auth_routes.secure_cookies(response.headers)
    return response.status, response.headers, response.body
