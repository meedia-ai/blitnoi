# Copyright (c) Streamlit Inc. (2018-2022) Snowflake Inc. (2022-2026)
# Copyright (c) 2026 meeDIA
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Parts adapted from Streamlit 1.69's
# `streamlit.web.server.starlette.starlette_auth_routes` for Blitnoï.
"""The endpoints of `st.login`, as Streamlit 1.69's Starlette server has
them: /auth/login sends the browser to the identity provider,
/oauth2callback gets the viewer's identity back and keeps it in a signed
cookie, /auth/logout forgets it. OpenID Connect goes through Authlib, and
the state of a login in progress in Starlette's session cookie."""

from __future__ import annotations

import asyncio
import functools
import http.cookies
import logging
import os
import re
import time
from base64 import b64decode, b64encode
from typing import Any
from urllib.parse import parse_qsl, quote

from blitnoi import _auth, _config, _json
from blitnoi._context import _parse_cookies
from blitnoi._user import make_url_path
from blitnoi.errors import StreamlitAuthError, StreamlitMissingAuthlibError

_LOGGER = logging.getLogger(__name__)

_AUTH_COOKIE_SAMESITE = "lax"
_AUTH_COOKIE_NAMES = (_auth.USER_COOKIE_NAME, _auth.TOKENS_COOKIE_NAME)
# Starlette's SessionMiddleware keeps sessions 14 days.
_SESSION_MAX_AGE_SECONDS = 14 * 24 * 60 * 60
# Cookie header bytes left for cookies other than the auth cookies. The
# WebSocket handshake fails (HTTP 431, or 400 before websockets 17) when the
# Cookie line exceeds WEBSOCKETS_MAX_LINE_LENGTH (8192 by default; websockets
# 13+ honors the variable), so the app never connects. The reserve covers:
# - "Cookie: " and CRLF (10 bytes)
# - the _streamlit_xsrf cookie (about 70 bytes)
# - other small cookies on the domain. The OAuth _streamlit_session cookie is
#   usually gone after the callback; each login still pending in another tab
#   adds about 1 KB.
_COOKIE_HEADER_RESERVE_BYTES = 512
_COOKIE_LIMIT_REMEDY = (
    "Reduce the claims in the identity provider's tokens (for example, filter "
    "group claims), or raise the Cookie header limits of your reverse proxy "
    "and of the WebSocket server (the WEBSOCKETS_MAX_LINE_LENGTH environment "
    "variable, websockets 13+)."
)
# Both warnings take two %s arguments: the StreamlitAuthError message and
# _COOKIE_LIMIT_REMEDY.
_ACCESS_NOT_STORED_WARNING = (
    "The access token isn't stored for this login because the auth cookies "
    "would exceed the Cookie header limit, so st.user.tokens won't include "
    '"access". %s %s'
)
_NO_TOKENS_STORED_WARNING = (
    "No tokens are stored for this login because the auth cookies would "
    "exceed the Cookie header limit. Logout won't send id_token_hint, and "
    "st.user.tokens won't include any configured tokens. %s %s"
)
# Microsoft Entra ID's multi-tenant metadata ("common" and "organizations")
# gives the issuer as a template with this placeholder for the tenant ID.
_ENTRA_TENANT_ID_PLACEHOLDER = "{tenantid}"
_GUID_PATTERN = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE
)


class _Session(dict[str, Any]):  # noqa: FURB189 (the session middleware reads a dict)
    """Starlette's session: a dict that tracks whether it changed, and
    whether it was written to, which makes responses vary with cookies."""

    accessed = False
    modified = False

    def __setitem__(self, key: str, value: Any) -> None:
        self.accessed = self.modified = True
        super().__setitem__(key, value)

    def __delitem__(self, key: str) -> None:
        self.accessed = self.modified = True
        super().__delitem__(key)

    def pop(self, key: str, *args: Any) -> Any:  # ty: ignore[incompatible-method-override]
        self.modified = self.modified or key in self
        return super().pop(key, *args)


class _Request:
    """What the endpoints read of a request, as Starlette has it."""

    def __init__(self, query: str, headers: list[tuple[str, str]]) -> None:
        # As Starlette's QueryParams, the last value of a name wins.
        self.query_params = dict(parse_qsl(query, keep_blank_values=True))
        cookie_header = next(
            (value for name, value in headers if name.lower() == "cookie"), None
        )
        self.cookies = _parse_cookies(cookie_header) if cookie_header else {}
        self.raw_session = _Session()
        self.session_was_empty = True
        data = self.cookies.get(_auth.SESSION_COOKIE_NAME)
        if data is not None:
            try:
                unsigned = _session_signer().unsign(
                    data.encode("utf-8"), max_age=_SESSION_MAX_AGE_SECONDS
                )
                self.raw_session = _Session(_json.loads(b64decode(unsigned)))
                self.session_was_empty = False
            except Exception:  # noqa: BLE001 (a bad signature, as Starlette)
                self.raw_session = _Session()

    @property
    def session(self) -> _Session:
        """The session; as in Starlette, reading it makes the response vary
        with cookies."""
        self.raw_session.accessed = True
        return self.raw_session


class _Response:
    """A response, with headers in the order Starlette writes them."""

    def __init__(self, status: int, body: bytes = b"") -> None:
        self.status = status
        self.body = body
        self.headers: list[tuple[str, str]] = []

    def set_cookie(
        self,
        key: str,
        value: str = "",
        max_age: int | None = None,
        expires: int | None = None,
        path: str = "/",
        httponly: bool = False,
        samesite: str | None = "lax",
    ) -> None:
        """As Starlette's `Response.set_cookie`."""
        cookie: http.cookies.BaseCookie[str] = http.cookies.SimpleCookie()
        cookie[key] = value
        if max_age is not None:
            cookie[key]["max-age"] = max_age
        if expires is not None:
            cookie[key]["expires"] = expires
        if path is not None:
            cookie[key]["path"] = path
        if httponly:
            cookie[key]["httponly"] = True
        if samesite is not None:
            cookie[key]["samesite"] = samesite
        self.headers.append(("set-cookie", cookie.output(header="").strip()))

    def delete_cookie(self, key: str, path: str = "/") -> None:
        """As Starlette's `Response.delete_cookie`."""
        self.set_cookie(key, max_age=0, expires=0, path=path)


def _redirect(url: str) -> _Response:
    """As Starlette's `RedirectResponse`, with status 302."""
    response = _Response(302)
    response.headers.append(("location", quote(str(url), safe=":/%#?=@[]!$&'()*+,;")))
    return response


def _session_signer() -> Any:
    import itsdangerous  # noqa: PLC0415

    return itsdangerous.TimestampSigner(_auth.get_cookie_secret())


def _save_session(request: _Request, response: _Response) -> None:
    """Writes the session cookie, as Starlette's SessionMiddleware does."""
    session = request.raw_session
    # `handle` makes it `Secure` over HTTPS, as every other cookie.
    security_flags = "httponly; samesite=lax"
    if session.modified and session:
        data = b64encode(_json.dumpb(session))
        signed = _session_signer().sign(data).decode("utf-8")
        response.headers.append(
            (
                "set-cookie",
                (
                    f"{_auth.SESSION_COOKIE_NAME}={signed}; path=/; "
                    f"Max-Age={_SESSION_MAX_AGE_SECONDS}; {security_flags}"
                ),
            )
        )
    elif session.modified and not request.session_was_empty:
        response.headers.append(
            (
                "set-cookie",
                (
                    f"{_auth.SESSION_COOKIE_NAME}=null; path=/; "
                    f"expires=Thu, 01 Jan 1970 00:00:00 GMT; {security_flags}"
                ),
            )
        )
    if session.accessed:
        response.headers.append(("vary", "Cookie"))


# Authlib, without Starlette.


def _normalize_nested_config(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _normalize_nested_config(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_nested_config(item) for item in value]
    return value


def _looks_like_provider_section(value: dict[str, Any]) -> bool:
    provider_keys = {
        "client_id",
        "client_secret",
        "server_metadata_url",
        "authorize_url",
        "api_base_url",
        "request_token_url",
    }
    return any(key in value for key in provider_keys)


class _AuthlibConfig(dict[str, Any]):  # noqa: FURB189
    """The secrets, as Authlib looks settings up: `GOOGLE_CLIENT_ID` finds
    `client_id` in `[auth.google]`."""

    def __init__(self, data: dict[str, Any]) -> None:
        normalized = {k: _normalize_nested_config(v) for k, v in data.items()}
        super().__init__(normalized)
        self._provider_sections: dict[str, dict[str, Any]] = {
            key.lower(): value
            for key, value in normalized.items()
            if isinstance(value, dict) and _looks_like_provider_section(value)
        }

    def get(self, key: Any, default: Any = None) -> Any:
        if key in self:
            return super().get(key, default)
        if not isinstance(key, str):
            return default
        provider_key, sep, param = key.partition("_")
        if not sep:
            return default
        provider_section = self._provider_sections.get(provider_key.lower())
        if provider_section is None:
            return default
        return provider_section.get(param.lower(), default)


def _is_valid_entra_tenant_issuer(
    claims: Any, iss: Any, issuer_template: str, jwks: dict[str, Any] | None
) -> bool:
    """Return whether ``iss`` is valid for Entra's ``{tenantid}`` issuer template.

    Follows Microsoft's rules for multi-tenant apps:

    - The ``tid`` claim is a GUID.
    - ``iss`` equals the metadata issuer with ``{tenantid}`` replaced by ``tid``.
    - The signing key is in ``jwks``. If it has an ``issuer`` (Entra's v1.0
      keys don't), that issuer matches ``iss`` the same way.

    See https://learn.microsoft.com/en-us/entra/identity-platform/access-tokens#validate-the-issuer
    """
    tid = claims.get("tid")
    if not isinstance(tid, str) or not _GUID_PATTERN.fullmatch(tid):
        return False
    if iss != issuer_template.replace(_ENTRA_TENANT_ID_PLACEHOLDER, tid):
        return False
    kid = claims.header.get("kid")
    signing_key = next(
        (key for key in (jwks or {}).get("keys", []) if key.get("kid") == kid), None
    )
    if signing_key is None:
        return False
    key_issuer = signing_key.get("issuer")
    return key_issuer is None or (
        key_issuer.replace(_ENTRA_TENANT_ID_PLACEHOLDER, tid) == iss
    )


# Those a browser's session cookie holds, as Authlib's own limit.
_MAX_PENDING_SIGN_INS = 5


@functools.cache
def _oauth_class() -> type[Any]:
    """Authlib's Starlette OAuth registry, with sessions as plain dicts, and
    Streamlit's S256 PKCE."""
    try:
        from authlib.integrations.base_client import (  # noqa: PLC0415
            BaseApp,
            BaseOAuth,
            FrameworkIntegration,
            OAuthError,
        )
        from authlib.integrations.base_client.async_app import (  # noqa: PLC0415
            AsyncOAuth2Mixin,
        )
        from authlib.integrations.base_client.async_openid import (  # noqa: PLC0415
            AsyncOpenIDMixin,
        )
        from authlib.integrations.httpx_client import (  # noqa: PLC0415
            AsyncOAuth2Client,
        )
    except ModuleNotFoundError as exc:
        module_name = exc.name or ""
        # ImportError.name, a string.
        # pylint: disable-next=no-member
        if module_name == "authlib" or module_name.startswith("authlib."):
            raise StreamlitMissingAuthlibError from exc
        raise

    class Integration(FrameworkIntegration):
        """Authlib's `StarletteIntegration`: login state in the session."""

        # Async, as StarletteIntegration's are, over FrameworkIntegration's.
        # pylint: disable=invalid-overridden-method

        async def get_state_data(self, session: dict[str, Any], state: str) -> Any:
            value = session.get(f"_state_{self.name}_{state}")
            if not value or value["exp"] < time.time():
                return None
            return value["data"]

        async def set_state_data(
            self, session: dict[str, Any], state: str, data: Any
        ) -> None:
            # As Authlib from 1.10 on: the sign-ins begun in other tabs can
            # end too, but for the oldest, which the cookie has no room for.
            self._clear_session_state(session)
            pending = [key for key in session if key.startswith("_state_")]
            pending.sort(key=lambda key: session[key]["exp"], reverse=True)
            for key in pending[_MAX_PENDING_SIGN_INS - 1 :]:
                session.pop(key)
            session[f"_state_{self.name}_{state}"] = {
                "data": data,
                "exp": time.time() + self.expires_in,
            }

        async def clear_state_data(self, session: dict[str, Any], state: str) -> None:
            session.pop(f"_state_{self.name}_{state}", None)
            self._clear_session_state(session)

        def update_token(
            self, token: Any, refresh_token: Any = None, access_token: Any = None
        ) -> None:
            pass

        @staticmethod
        def load_config(oauth: Any, name: str, params: Any) -> dict[str, Any]:
            if not oauth.config:
                return {}
            rv = {}
            for k in params:
                v = oauth.config.get(f"{name}_{k}".upper(), default=None)
                if v is not None:
                    rv[k] = v
            return rv

    class App(AsyncOAuth2Mixin, AsyncOpenIDMixin, BaseApp):
        """Authlib's `StarletteOAuth2App`, as Streamlit subclasses it."""

        client_cls = AsyncOAuth2Client

        async def load_server_metadata(self) -> dict[str, Any]:
            metadata: dict[str, Any] = await super().load_server_metadata()
            if "S256" in (metadata.get("code_challenge_methods_supported") or []):
                self.client_kwargs["code_challenge_method"] = "S256"
            return metadata

        # The other arguments go through `kwargs`, as in Streamlit.
        # pylint: disable-next=arguments-differ
        async def parse_id_token(  # type: ignore[override]  # ty: ignore[incompatible-method-override]
            self,
            token: dict[str, Any],
            nonce: str | None,
            claims_options: dict[str, Any] | None = None,
            **kwargs: Any,
        ) -> Any:
            """Validate Entra multi-tenant ID tokens against the token's tenant.

            Entra's ``common`` and ``organizations`` metadata give the issuer
            as the ``{tenantid}`` template, and Authlib compares ``iss`` to it
            literally, so it rejects every token. Authlib leaves this to the
            client (https://github.com/authlib/authlib/issues/605). Other
            issuers keep Authlib's exact match, and caller-provided
            ``claims_options`` are passed through unchanged.
            """
            metadata = await self.load_server_metadata()
            issuer = metadata.get("issuer")
            if (
                claims_options is None
                and isinstance(issuer, str)
                and _ENTRA_TENANT_ID_PLACEHOLDER in issuer
            ):
                claims_options = {
                    "iss": {
                        # Read the key set when the hook runs: Authlib fetches
                        # it from jwks_uri inside parse_id_token, and refetches
                        # it for an unknown key ID.
                        "validate": lambda claims, iss: _is_valid_entra_tenant_issuer(
                            claims, iss, issuer, self.server_metadata.get("jwks")
                        )
                    }
                }
            return await super().parse_id_token(
                token, nonce, claims_options=claims_options, **kwargs
            )

        async def authorize_redirect(
            self, request: _Request, redirect_uri: str
        ) -> _Response:
            rv = await self.create_authorization_url(redirect_uri)
            state = rv.pop("state", None)
            if not state:
                raise RuntimeError("Missing state value")
            url = rv.pop("url")
            # Authlib 1.10 refuses a callback whose state names no flow.
            await self.framework.set_state_data(
                request.session,
                state,
                {"redirect_uri": redirect_uri, **rv, "flow": "authorize"},
            )
            return _redirect(url)

        async def authorize_access_token(self, request: _Request) -> dict[str, Any]:
            error = request.query_params.get("error")
            if error:
                description = request.query_params.get("error_description")
                raise OAuthError(error=error, description=description)
            params = {
                "code": request.query_params.get("code"),
                "state": request.query_params.get("state"),
            }
            state_data = await self.framework.get_state_data(
                request.session, params.get("state")
            )
            await self.framework.clear_state_data(request.session, params.get("state"))
            params = self._format_state_params(state_data, params)
            token: dict[str, Any] = await self.fetch_access_token(**params)
            if "id_token" in token and "nonce" in state_data:
                # Authlib's own leeway, 120 s: its oldest versions take none.
                token["userinfo"] = await self.parse_id_token(
                    token, nonce=state_data["nonce"]
                )
            return token

    class OAuth(BaseOAuth):
        oauth2_client_cls = App
        framework_integration_cls = Integration

        def __init__(self, config: Any = None) -> None:
            super().__init__()
            self.config = config

    return OAuth


def _create_oauth_client(provider: str) -> tuple[Any, str]:
    """An OAuth client for the provider of the secrets, and where the
    provider sends the browser back."""
    oauth_class = _oauth_class()
    auth_section = _auth.get_secrets_auth_section()
    if auth_section:
        redirect_uri = _auth.get_redirect_uri(auth_section) or "/"
        config = auth_section.to_dict()
    else:
        config = {}
        redirect_uri = "/"
    provider_section = config.setdefault(provider, {})
    if not provider_section and provider == "default" and auth_section:
        provider_section = _auth.generate_default_provider_section(auth_section)
        config["default"] = provider_section
    provider_client_kwargs = provider_section.setdefault("client_kwargs", {})
    if "scope" not in provider_client_kwargs:
        provider_client_kwargs["scope"] = "openid email profile"
    if "prompt" not in provider_client_kwargs:
        provider_client_kwargs["prompt"] = "select_account"
    oauth = oauth_class(config=_AuthlibConfig(config))
    oauth.register(provider)
    return oauth.create_client(provider), redirect_uri


# The auth cookies.


def _get_cookie_path() -> str:
    base_path: str | None = _config.get_option("server.baseUrlPath")
    if base_path:
        return "/" + base_path.strip("/")
    return "/"


def _get_auth_cookie_attribute_size() -> int:
    return len(
        f"; Path={_get_cookie_path()}; HttpOnly; "
        f"SameSite={_AUTH_COOKIE_SAMESITE}; "
        # `secure_cookies` adds it over HTTPS.
        "Secure; "
        f"Max-Age={_auth.AUTH_COOKIE_MAX_AGE_SECONDS}"
    )


def _create_signed_value_wrapper(cookie_name: str, value: str) -> bytes:
    return _auth.create_signed_value(_auth.get_cookie_secret(), cookie_name, value)


def _set_single_cookie(
    response: _Response, cookie_name: str, serialized_value: str
) -> None:
    signed_value = _create_signed_value_wrapper(cookie_name, serialized_value)
    response.set_cookie(
        cookie_name,
        signed_value.decode("utf-8"),
        httponly=True,
        samesite=_AUTH_COOKIE_SAMESITE,
        path=_get_cookie_path(),
        max_age=_auth.AUTH_COOKIE_MAX_AGE_SECONDS,
    )


def _set_auth_cookie(
    response: _Response,
    user_info: dict[str, Any],
    tokens: dict[str, Any],
    *,
    request: _Request,
) -> None:
    """Set signed user and token cookies within the Cookie header limit.

    Cookies use itsdangerous signing and are compressed or split into chunks
    when they exceed browser limits.

    - Writes the identity cookie first, using up to the full limit from
      ``_get_cookie_header_limit``.
    - Gives the tokens cookie the remaining bytes and falls back from all
      selected tokens to the ID token only, then to no tokens (deleting the
      tokens cookie).
    - Deletes numbered chunk cookies left over from a previous login so they
      don't inflate the Cookie header.

    Raises
    ------
    StreamlitAuthError
        If the identity cookie does not fit in the Cookie header limit.
    """

    def set_single_cookie(cookie_name: str, value: str) -> None:
        _set_single_cookie(response, cookie_name, value)

    _delete_legacy_root_auth_cookies(response)
    # Delete leftover chunks before writing: browsers apply Set-Cookie headers
    # in order, so a chunk name this login rewrites keeps its new value.
    _clear_cookie_chunk_siblings(response, request, _auth.USER_COOKIE_NAME)
    _clear_cookie_chunk_siblings(response, request, _auth.TOKENS_COOKIE_NAME)

    cookie_attr_size = _get_auth_cookie_attribute_size()
    header_limit = _get_cookie_header_limit()
    user_cookie_bytes = _auth.set_cookie_with_chunks(
        set_single_cookie,
        _create_signed_value_wrapper,
        _auth.USER_COOKIE_NAME,
        user_info,
        cookie_attr_size=cookie_attr_size,
        max_header_bytes=header_limit,
    )
    tokens_header_limit = (
        header_limit - user_cookie_bytes - len(_auth.COOKIE_HEADER_SEPARATOR)
    )

    # Each candidate payload is paired with the warning logged if it doesn't fit.
    token_candidates: list[tuple[dict[str, Any], str]] = []
    if "access_token" in tokens and "id_token" in tokens:
        token_candidates = [
            (tokens, _ACCESS_NOT_STORED_WARNING),
            ({"id_token": tokens["id_token"]}, _NO_TOKENS_STORED_WARNING),
        ]
    elif tokens:
        token_candidates = [(tokens, _NO_TOKENS_STORED_WARNING)]

    for payload, warning in token_candidates:
        try:
            _auth.set_cookie_with_chunks(
                set_single_cookie,
                _create_signed_value_wrapper,
                _auth.TOKENS_COOKIE_NAME,
                payload,
                cookie_attr_size=cookie_attr_size,
                max_header_bytes=tokens_header_limit,
            )
            break
        except StreamlitAuthError as ex:
            _LOGGER.warning(warning, ex, _COOKIE_LIMIT_REMEDY)
    else:  # No payload fit, or there were no tokens to store.
        _delete_cookie_at_current_and_legacy_paths(response, _auth.TOKENS_COOKIE_NAME)


def _get_cookie_header_limit() -> int:
    """Return the Cookie request-header bytes available to the auth cookies."""
    max_line_length = int(os.environ.get("WEBSOCKETS_MAX_LINE_LENGTH", "8192"))
    return max_line_length - _COOKIE_HEADER_RESERVE_BYTES


def _get_signed_cookie_from_request(
    request: _Request, cookie_name: str
) -> bytes | None:
    cookie_value = request.cookies.get(cookie_name)
    if cookie_value is None:
        return None
    return _auth.decode_signed_value(
        _auth.get_cookie_secret(), cookie_name, cookie_value.encode("latin-1")
    )


def _delete_cookie_at_current_and_legacy_paths(
    response: _Response, cookie_name: str
) -> None:
    cookie_path = _get_cookie_path()
    response.delete_cookie(cookie_name, path=cookie_path)
    if cookie_path != "/":
        response.delete_cookie(cookie_name, path="/")


def _delete_legacy_root_auth_cookies(response: _Response) -> None:
    if _get_cookie_path() == "/":
        return
    for cookie_name in _AUTH_COOKIE_NAMES:
        response.delete_cookie(cookie_name, path="/")


def _clear_cookie_chunk_siblings(
    response: _Response, request: _Request, cookie_name: str
) -> None:
    """Delete the numbered ``{cookie_name}_<n>`` chunk cookies sent with the request.

    The ``.isdigit()`` check matches only numeric siblings, so clearing
    ``_streamlit_user`` does not delete ``_streamlit_user_tokens``.
    """
    chunk_prefix = f"{cookie_name}_"
    for name in request.cookies:
        if name.startswith(chunk_prefix) and name[len(chunk_prefix) :].isdigit():
            _delete_cookie_at_current_and_legacy_paths(response, name)


def _clear_single_auth_cookie_and_chunks(
    response: _Response, request: _Request, cookie_name: str
) -> None:
    _delete_cookie_at_current_and_legacy_paths(response, cookie_name)
    _clear_cookie_chunk_siblings(response, request, cookie_name)


def _clear_auth_cookie(response: _Response, request: _Request) -> None:
    for cookie_name in _AUTH_COOKIE_NAMES:
        _clear_single_auth_cookie_and_chunks(response, request, cookie_name)


def _is_auth_cookie_present_but_invalid(request: _Request, cookie_name: str) -> bool:
    return (
        request.cookies.get(cookie_name) is not None
        and _get_signed_cookie_from_request(request, cookie_name) is None
    )


def _clear_invalid_auth_cookies(response: _Response, request: _Request) -> None:
    if _is_auth_cookie_present_but_invalid(request, _auth.USER_COOKIE_NAME):
        _LOGGER.debug("Clearing invalid auth cookies (identity cookie undecodable).")
        _clear_auth_cookie(response, request)
        return
    if _is_auth_cookie_present_but_invalid(request, _auth.TOKENS_COOKIE_NAME):
        _LOGGER.debug("Clearing invalid tokens cookie (tokens cookie undecodable).")
        _clear_single_auth_cookie_and_chunks(
            response, request, _auth.TOKENS_COOKIE_NAME
        )


def _redirect_to_base(base_url: str) -> _Response:
    return _redirect(make_url_path(base_url, "/"))


def _redirect_to_base_clearing_invalid_cookies(
    request: _Request, base_url: str
) -> _Response:
    response = _redirect_to_base(base_url)
    _clear_invalid_auth_cookies(response, request)
    return response


def _parse_provider_token(provider_token: str | None) -> str | None:
    if provider_token is None:
        return None
    try:
        payload = _auth.decode_provider_token(provider_token)
    except StreamlitAuthError:
        return None
    provider: str | None = payload["provider"]
    return provider


def _get_provider_by_state(
    request: _Request, state_code_from_url: str | None
) -> str | None:
    """The provider of a login in progress, from Authlib's
    `_state_{provider}_{state}` session keys."""
    if state_code_from_url is None:
        return None
    state_provider_mapping: dict[str, str] = {}
    for key in list(request.session.keys()):
        if not key.startswith("_state_"):
            continue
        try:
            _, _, recorded_provider, code = key.split("_", 3)
        except ValueError:
            continue
        state_provider_mapping[code] = recorded_provider
    return state_provider_mapping.get(state_code_from_url)


def _get_cookie_value_from_request(request: _Request, cookie_name: str) -> bytes | None:
    return _auth.get_cookie_with_chunks(
        lambda name: _get_signed_cookie_from_request(request, name), cookie_name
    )


async def _get_provider_logout_url(request: _Request) -> str | None:
    """The provider's logout URL, when its metadata has one."""
    cookie_value = _get_cookie_value_from_request(request, _auth.USER_COOKIE_NAME)
    if not cookie_value:
        return None
    try:
        user_info = _json.loads(cookie_value)
        provider = user_info.get("provider")
        if not provider:
            return None
        client, _ = _create_oauth_client(provider)
        metadata = await client.load_server_metadata()
        end_session_endpoint = metadata.get("end_session_endpoint")
        if not end_session_endpoint:
            _LOGGER.info("No end_session_endpoint found for provider %s", provider)
            return None
        redirect_uri = _auth.get_validated_redirect_uri()
        if redirect_uri is None:
            _LOGGER.info("Redirect url could not be determined")
            return None
        id_token: str | None = None
        tokens_cookie_value = _get_cookie_value_from_request(
            request, _auth.TOKENS_COOKIE_NAME
        )
        if tokens_cookie_value:
            try:
                tokens = _json.loads(tokens_cookie_value)
                id_token = tokens.get("id_token")
            except (_json.JSONDecodeError, TypeError):
                _LOGGER.exception("Error, invalid tokens cookie value.")
                return None
        try:
            logout_params = _auth.get_logout_params(
                _auth.get_secrets_auth_section(), provider
            )
        except StreamlitAuthError as ex:
            # The message names the misconfigured section: no traceback.
            _LOGGER.error(  # noqa: TRY400
                "Logging out without redirecting to the identity provider. %s", ex
            )
            return None
        return _auth.build_logout_url(
            end_session_endpoint=end_session_endpoint,
            client_id=client.client_id,
            post_logout_redirect_uri=redirect_uri,
            id_token=id_token,
            logout_params=logout_params,
            # The claims st.user shows: without the origin, nor a "tokens"
            # claim, which the exposed tokens replace.
            user_claims={
                k: v for k, v in user_info.items() if k not in {"origin", "tokens"}
            },
        )
    except Exception as e:  # noqa: BLE001
        _LOGGER.warning("Failed to get provider logout URL: %s", e)
        return None


async def _auth_login(request: _Request, base_url: str) -> _Response:
    provider = _parse_provider_token(request.query_params.get("provider"))
    if provider is None:
        return _redirect_to_base_clearing_invalid_cookies(request, base_url)
    client, redirect_uri = _create_oauth_client(provider)
    try:
        response: _Response = await client.authorize_redirect(request, redirect_uri)
        _clear_invalid_auth_cookies(response, request)
    except Exception:
        _LOGGER.warning("Error during OAuth authorization redirect.", exc_info=True)
        return _Response(400, b"Authentication error")
    return response


def _end_managed_sign_in(request: _Request) -> bool:
    """Ends the sign-in of an identity that is not OpenID Connect's, a
    Blitnoï extension (docs/specs/speci_issue_8518.md, FR-5, FR-20): whether
    the identity was one."""
    cookie_value = _get_cookie_value_from_request(request, _auth.USER_COOKIE_NAME)
    if not cookie_value:
        return False
    try:
        payload = _json.loads(cookie_value)
    except (_json.JSONDecodeError, UnicodeDecodeError):
        return False
    if not isinstance(payload, dict) or not _auth._is_managed_sign_in(payload):
        return False
    from blitnoi import _auth_local  # noqa: PLC0415

    try:
        _auth_local.end_sign_in(payload)
    except Exception:
        _LOGGER.exception("Error ending a sign-in")
    return True


async def _auth_logout(request: _Request, base_url: str) -> _Response:
    if _end_managed_sign_in(request):
        # No provider to ask for a logout URL.
        response = _redirect_to_base(base_url)
        _clear_auth_cookie(response, request)
        return response
    provider_logout_url = await _get_provider_logout_url(request)
    if provider_logout_url:
        response = _redirect(provider_logout_url)
    else:
        response = _redirect_to_base(base_url)
    _clear_auth_cookie(response, request)
    return response


async def _auth_callback(request: _Request, base_url: str) -> _Response:
    state = request.query_params.get("state")
    provider = _get_provider_by_state(request, state)
    origin = _auth.get_origin_from_redirect_uri()
    if origin is None:
        _LOGGER.error("Error, misconfigured origin for `redirect_uri` in secrets.")
        return _redirect_to_base_clearing_invalid_cookies(request, base_url)
    error = request.query_params.get("error")
    if error:
        error_description = request.query_params.get("error_description")
        _LOGGER.error(
            "Error during authentication: %s. Error description: %s",
            error.replace("\n", "").replace("\r", ""),
            error_description.replace("\n", "").replace("\r", "")
            if error_description
            else None,
        )
        return _redirect_to_base_clearing_invalid_cookies(request, base_url)
    if provider is None:
        _LOGGER.warning(
            "Missing provider for OAuth callback; this often indicates a stale "
            "or replayed callback (for example, from browser back/forward "
            "navigation).",
        )
        return _redirect_to_base_clearing_invalid_cookies(request, base_url)
    client, _ = _create_oauth_client(provider)
    try:
        token = await client.authorize_access_token(request)
    except Exception:
        _LOGGER.warning(
            "OAuth token exchange failed for provider '%s'. Clearing auth cookies.",
            provider,
            exc_info=True,
        )
        response = _redirect_to_base(base_url)
        _clear_auth_cookie(response, request)
        return response
    user = token.get("userinfo") or {}
    response = _redirect_to_base_clearing_invalid_cookies(request, base_url)
    cookie_value = dict(user, origin=origin, is_logged_in=True, provider=provider)
    tokens = _auth.get_tokens_to_store(token)
    if user:
        try:
            _set_auth_cookie(response, cookie_value, tokens, request=request)
        except StreamlitAuthError as ex:
            _LOGGER.warning(
                "Login with provider '%s' failed: %s %s",
                provider,
                ex,
                _COOKIE_LIMIT_REMEDY,
            )
            response = _redirect_to_base(base_url)
            _clear_auth_cookie(response, request)
            return response
    else:
        _LOGGER.error(
            "OAuth provider '%s' did not return user information during callback.",
            provider,
        )
    return response


_ROUTES = {"login": _auth_login, "logout": _auth_logout, "callback": _auth_callback}


def handle(
    route: str, query: str, headers: list[tuple[str, str]]
) -> tuple[int, list[tuple[str, str]], bytes]:
    """Answers a request to an endpoint of `st.login`, as (status, headers,
    body)."""
    request = _Request(query, headers)
    base_url = _config.get_option("server.baseUrlPath") or ""
    try:
        response = asyncio.run(_ROUTES[route](request, base_url))
    except Exception:
        # As Starlette answers an error it does not handle.
        _LOGGER.exception("Exception in ASGI application")
        return (
            500,
            [("content-type", "text/plain; charset=utf-8")],
            b"Internal Server Error",
        )
    _save_session(request, response)
    if came_over_https(headers):
        response.headers = secure_cookies(response.headers)
    return response.status, response.headers, response.body


def came_over_https(headers: list[tuple[str, str]]) -> bool:
    """Whether a request came over HTTPS: to this server, with
    `server.sslCertFile`, or to the proxy before it, which says so with
    `X-Forwarded-Proto`, as the page's `Origin` does."""
    if _config.get_option("server.sslCertFile"):
        return True
    for header, value in headers:
        name = header.lower()
        if (
            name == "x-forwarded-proto"
            and value.split(",")[0].strip().lower() == "https"
        ):
            return True
        if name == "origin" and value.startswith("https://"):
            return True
    return False


def secure_cookies(headers: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """`headers`, with every cookie they set `Secure`: a cookie of a request
    that came over HTTPS must never go over plain HTTP."""
    return [
        (name, f"{value}; Secure")
        if name.lower() == "set-cookie"
        and "secure" not in (part.strip().lower() for part in value.split(";")[1:])
        else (name, value)
        for name, value in headers
    ]
