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
# Parts adapted from Streamlit 1.66's `streamlit.user_info` for Blitnoï.
"""`st.user`, `st.login` and `st.logout`, as in Streamlit 1.66."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from typing import Any, NoReturn, cast

from blitnoi import _auth, _blitnoi, _config, _gateway
from blitnoi._state import current
from blitnoi.errors import StreamlitAPIException, StreamlitMissingAuthlibError

_LOGGER = logging.getLogger(__name__)

AUTH_LOGIN_ENDPOINT = "/auth/login"
AUTH_LOGOUT_ENDPOINT = "/auth/logout"


def make_url_path(base_url: str, path: str) -> str:
    """Streamlit's `url_util.make_url_path`: `path` under `base_url`."""
    base_url = base_url.strip("/")
    if base_url:
        base_url = "/" + base_url
    path = path.lstrip("/")
    return f"{base_url}/{path}"


def _managed_providers() -> bool:
    """Whether `blitnoi.auth.providers` is set, a Blitnoï extension
    (docs/specs/speci_issue_8518.md)."""
    return bool(_config.get_option("blitnoi.auth.providers"))


def _has_default_provider() -> bool:
    """Whether `[auth]` configures the provider `st.login()` means: its own
    keys, or an `[auth.default]` table."""
    auth_section = _auth.get_secrets_auth_section()
    return bool(
        auth_section.get("default")
        or _auth.generate_default_provider_section(auth_section).get("client_id")
    )


def login(provider: str | None = None) -> None:
    """Initiate the login flow for the given provider."""
    if _gateway.LOGIN_URL:
        # Blitnoï extension: behind a gateway, its sign-in, whatever the
        # provider (docs/specs/gateway_contract.md, FR-9).
        if current() is not None:
            _blitnoi.auth_redirect(_gateway.login_location())
        return
    if provider is None:
        if _managed_providers() and not _has_default_provider():
            # Blitnoï extension (FR-5): with no default provider in [auth],
            # where Streamlit raises, Blitnoï's sign-in page.
            from blitnoi.ext import auth as ext_auth  # noqa: PLC0415

            ext_auth.login()
            return
        provider = "default"
    context = current()
    if context is not None:
        if not _auth.is_authlib_installed():
            raise StreamlitMissingAuthlibError
        _auth.validate_auth_credentials(provider)
        _blitnoi.auth_redirect(generate_login_redirect_url(provider))


def logout() -> None:
    """Logout the current user."""
    context = current()
    if context is not None:
        context.user_info.clear()
        _blitnoi.clear_user_info()
        if _gateway.LOGOUT_URL:
            # Blitnoï extension: the gateway holds the sign-in, and only it
            # can end it (docs/specs/gateway_contract.md, FR-9).
            _blitnoi.auth_redirect(_gateway.LOGOUT_URL)
            return
        base_path = _config.get_option("server.baseUrlPath")
        _blitnoi.auth_redirect(make_url_path(base_path, AUTH_LOGOUT_ENDPOINT))


def generate_login_redirect_url(provider: str) -> str:
    """The login redirect URL for the given provider."""
    provider_token = _auth.encode_provider_token(provider)
    base_path = _config.get_option("server.baseUrlPath")
    login_path = make_url_path(base_path, AUTH_LOGIN_ENDPOINT)
    return f"{login_path}?provider={provider_token}"


def _get_user_info() -> dict[str, Any]:
    context = current()
    if context is None:
        _LOGGER.warning(
            "No script run context available. st.user will return an empty dictionary."
        )
        return {}
    context_user_info = context.user_info.copy()
    # The key that names a sign-in is the server's (FR-20), not st.user's.
    context_user_info.pop("_sign_in", None)
    if "is_logged_in" not in context_user_info and (
        _auth.get_secrets_auth_section()
        or _managed_providers()
        or _gateway.CHECKS_IDENTITY
    ):
        context_user_info["is_logged_in"] = False
    return context_user_info


class TokensProxy(Mapping[str, str]):
    """A read-only, dict-like object for accessing exposed tokens from the
    identity provider."""

    id: str
    access: str

    def __init__(self, tokens: dict[str, str]) -> None:
        self._tokens = tokens

    def __getitem__(self, key: str) -> str:
        return self._tokens[key]

    def __getattr__(self, key: str) -> str:
        try:
            return self._tokens[key]
        except KeyError:
            raise AttributeError(
                f'Token "{key}" is not exposed or does not exist.'
            ) from None

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_"):
            super().__setattr__(name, value)
        else:
            raise StreamlitAPIException(
                "st.user.tokens cannot be modified",
                error_id="user-tokens-cannot-be-modified",
            )

    def __setitem__(self, name: str, value: Any) -> None:
        raise StreamlitAPIException(
            "st.user.tokens cannot be modified",
            error_id="user-tokens-cannot-be-modified",
        )

    def __iter__(self) -> Iterator[str]:
        return iter(self._tokens)

    def __len__(self) -> int:
        return len(self._tokens)

    def to_dict(self) -> dict[str, str]:
        """Return the token mapping as a standard dictionary."""
        return dict(self._tokens)


class UserInfoProxy(Mapping[str, "str | bool | TokensProxy | None"]):
    """A read-only, dict-like object for accessing information about the
    current user."""

    is_logged_in: bool

    def __getitem__(self, key: str) -> str | bool | TokensProxy | None:
        if key == "tokens":
            return self.tokens
        try:
            return cast("str | bool | None", _get_user_info()[key])
        except KeyError:
            raise KeyError(f'st.user has no key "{key}".') from None

    def __getattr__(self, key: str) -> str | bool | TokensProxy | None:
        if key == "tokens":
            return self.tokens
        try:
            return cast("str | bool | None", _get_user_info()[key])
        except KeyError:
            raise AttributeError(f'st.user has no attribute "{key}".') from None

    def __setattr__(self, name: str, value: str | None) -> NoReturn:
        raise StreamlitAPIException(
            "st.user cannot be modified",
            error_id="user-cannot-be-modified",
        )

    def __setitem__(self, name: str, value: str | None) -> NoReturn:
        raise StreamlitAPIException(
            "st.user cannot be modified",
            error_id="user-cannot-be-modified",
        )

    def __iter__(self) -> Iterator[str]:
        return iter(_get_user_info())

    def __len__(self) -> int:
        return len(_get_user_info())

    def to_dict(self) -> dict[str, Any]:
        """Get user info as a dictionary."""
        return _get_user_info()

    @property
    def tokens(self) -> TokensProxy:
        """Access exposed tokens via a dict-like object."""
        user_info = _get_user_info()
        return TokensProxy(cast("dict[str, str]", user_info.get("tokens", {})))
