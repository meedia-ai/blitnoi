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
# Parts adapted from Streamlit 1.69's `auth_util_test.py` and
# `starlette_auth_routes_test.py` for Blitnoï.
"""What Streamlit 1.69 changed of `st.login` and `st.logout`: auth cookies
kept under the limits of the `Cookie` header (#17114), `logout_params`
(#18469) and Microsoft Entra's multi-tenant issuers (#18472)."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import random
import secrets
import time
import uuid
from collections.abc import Mapping
from datetime import date
from functools import cache
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, parse_qsl, urlparse

import httpx
import pytest
from joserfc import jwt
from joserfc.jwk import RSAKey

from blitnoi import _auth, _auth_routes, _config
from blitnoi._auth import (
    COOKIE_HEADER_SEPARATOR,
    MAX_COOKIE_BYTES,
    TOKENS_COOKIE_NAME,
    USER_COOKIE_NAME,
    _plan_cookie,
    create_signed_value,
    get_cookie_with_chunks,
    get_tokens_to_store,
    set_cookie_with_chunks,
    validate_auth_credentials,
)
from blitnoi._secrets import AttrDict
from blitnoi.errors import StreamlitAuthError

MOCK_SIGNING_OVERHEAD = 100


TEST_COOKIE_ATTR_SIZE = len("; Path=/; HttpOnly")


TEST_COOKIE_HEADER_LIMIT = 8192 - 512


def create_realistic_signed_value(name: str, value: str) -> bytes:
    """Mock that simulates realistic cookie signing behavior.

    Returns base64-encoded value plus a fixed overhead to simulate signing.
    """
    base64_value = base64.b64encode(value.encode()).decode()
    # Simulate: "2|1:0|10:timestamp|{name_len}:{name}|{val_len}:{base64_value}||{signature}" noqa: ERA001
    overhead = "x" * MOCK_SIGNING_OVERHEAD
    return f"{overhead}{base64_value}".encode()


@pytest.mark.parametrize(
    ("expose_tokens_config", "token_payload", "expected"),
    [
        (
            None,
            {"id_token": "test-id-token", "access_token": "test-access-token"},
            {"id_token": "test-id-token"},
        ),
        (
            ["access"],
            {"id_token": "test-id-token", "access_token": "test-access-token"},
            {"id_token": "test-id-token", "access_token": "test-access-token"},
        ),
        (
            None,
            {},
            {},
        ),
        (
            ["access"],
            {"access_token": "test-access-token"},
            {"access_token": "test-access-token"},
        ),
        (
            ["access"],
            {"id_token": None, "access_token": 12345},
            {},
        ),
    ],
    ids=[
        "default_keeps_only_id_token",
        "access_exposed_keeps_both",
        "empty_payload_returns_empty",
        "only_access_token_in_payload",
        "non_string_tokens_ignored",
    ],
)
def test_get_tokens_to_store(
    expose_tokens_config: list[str] | None,
    token_payload: dict[str, Any],
    expected: dict[str, str],
) -> None:
    """Verify tokens are stored based on expose_tokens configuration and payload."""
    secrets_config: dict[str, Any] = {
        "redirect_uri": "http://localhost:8501/oauth2callback",
        "cookie_secret": "test_cookie_secret",
    }
    if expose_tokens_config is not None:
        secrets_config["expose_tokens"] = expose_tokens_config

    with patch(
        "blitnoi._auth.secrets_singleton",
        MagicMock(
            load_if_toml_exists=MagicMock(return_value=True),
            get=MagicMock(return_value=secrets_config),
        ),
    ):
        result = get_tokens_to_store(token_payload)

    assert result == expected


def _jwt_like_token(groups: list[str], salt: str) -> str:
    """Build a JWT-shaped token with a full-size RS256 signature segment."""
    header = "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9"
    payload = {
        "iss": "https://authentik.example.com/application/o/streamlit/",
        "sub": "user-123",
        "aud": "streamlit",
        "email": "user@example.com",
        "groups": groups,
        "salt": salt,
    }
    payload_b64 = (
        base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    )
    # Distinct per-token signature bytes, so compression can't reuse one across tokens.
    signature_bytes = random.Random(salt).randbytes(256)
    signature = base64.urlsafe_b64encode(signature_bytes).decode().rstrip("=")
    return f"{header}.{payload_b64}.{signature}"


def test_compressible_oidc_tokens_stay_under_websocket_header_limit() -> None:
    """Large, compressible OIDC tokens are stored in one compressed cookie.

    Signing raw JSON slices separately would lose the redundancy between the two
    tokens, so the compressed cookie is what keeps the identity and tokens
    cookies together within the Cookie header limit.
    """
    secret = "test-cookie-secret"
    cookie_name = "_streamlit_user_tokens"
    cookie_attr_size = len("; Path=/; HttpOnly; SameSite=lax; Max-Age=2592000")
    groups = [f"authentik-group-{i:03d}-aaaaaaaaaaaaaaaa" for i in range(580)]
    tokens = {
        "id_token": _jwt_like_token(groups, "id"),
        "access_token": _jwt_like_token(groups, "access"),
    }

    cookies: dict[str, str] = {}

    def set_cookie(name: str, value: str) -> None:
        cookies[name] = value

    def sign(name: str, value: str) -> bytes:
        return create_signed_value(secret, name, value)

    plain_cookie = _plan_cookie(sign, cookie_name, json.dumps(tokens))
    assert plain_cookie.size + cookie_attr_size > MAX_COOKIE_BYTES

    user_bytes = set_cookie_with_chunks(
        set_cookie,
        sign,
        "_streamlit_user",
        {
            "email": "user@example.com",
            "name": "User",
            "origin": "http://localhost:8501",
            "is_logged_in": True,
            "provider": "default",
        },
        cookie_attr_size=cookie_attr_size,
        max_header_bytes=TEST_COOKIE_HEADER_LIMIT,
    )
    separator_bytes = len(COOKIE_HEADER_SEPARATOR)
    tokens_bytes = set_cookie_with_chunks(
        set_cookie,
        sign,
        cookie_name,
        tokens,
        cookie_attr_size=cookie_attr_size,
        max_header_bytes=TEST_COOKIE_HEADER_LIMIT - user_bytes - separator_bytes,
    )

    cookie_header = COOKIE_HEADER_SEPARATOR.join(
        f"{name}={sign(name, raw).decode()}" for name, raw in cookies.items()
    )
    assert len(cookie_header) == user_bytes + separator_bytes + tokens_bytes
    assert len(cookie_header) <= TEST_COOKIE_HEADER_LIMIT
    assert cookies[cookie_name].startswith("z:")
    assert set(cookies) == {"_streamlit_user", cookie_name}

    def get_unsigned(name: str) -> bytes | None:
        raw = cookies.get(name)
        return None if raw is None else raw.encode()

    result = get_cookie_with_chunks(get_unsigned, cookie_name)
    assert result is not None
    assert json.loads(result) == tokens


def test_incompressible_payload_is_compressed_and_chunked() -> None:
    """A random payload that stays over 4KiB after compression is split and round-trips."""
    cookies: dict[str, str] = {}

    def mock_set_cookie(name: str, value: str) -> None:
        cookies[name] = value

    def mock_get_cookie(name: str) -> bytes | None:
        raw = cookies.get(name)
        return None if raw is None else raw.encode()

    data = {"token": secrets.token_urlsafe(3000)}
    header_bytes = set_cookie_with_chunks(
        mock_set_cookie,
        create_realistic_signed_value,
        "test_cookie",
        data,
        cookie_attr_size=TEST_COOKIE_ATTR_SIZE,
        max_header_bytes=TEST_COOKIE_HEADER_LIMIT,
    )

    assert set(cookies) == {"test_cookie", "test_cookie_1", "test_cookie_2"}
    assert cookies["test_cookie"] == "chunks-2"
    assert cookies["test_cookie_1"].startswith("z:")
    assert header_bytes == len(
        "; ".join(
            f"{name}={create_realistic_signed_value(name, value).decode()}"
            for name, value in cookies.items()
        )
    )
    result = get_cookie_with_chunks(mock_get_cookie, "test_cookie")
    assert result is not None
    assert json.loads(result) == data


def test_invalid_compressed_cookie_returns_none() -> None:
    """A corrupted compressed cookie payload is treated as missing."""

    def mock_get_cookie(_name: str) -> bytes | None:
        return b"z:not-valid-base64!!!"

    assert get_cookie_with_chunks(mock_get_cookie, "c") is None


@pytest.mark.parametrize(
    ("auth_section", "provider", "expected"),
    [
        pytest.param(AttrDict({"client_id": "cid"}), "default", {}, id="not_set"),
        pytest.param(
            AttrDict(
                {"client_id": "cid", "logout_params": {"logout_hint": "{login_hint}"}}
            ),
            "default",
            {"logout_hint": "{login_hint}"},
            id="default_provider_uses_auth_table",
        ),
        pytest.param(
            AttrDict(
                {"logout_params": {"federated": "true"}, "okta": {"client_id": "cid"}}
            ),
            "okta",
            {"federated": "true"},
            id="named_provider_falls_back_to_auth_table",
        ),
        pytest.param(
            AttrDict(
                {
                    "logout_params": {"federated": "true"},
                    "cognito": {"logout_params": {"logout_uri": "{client_id}"}},
                }
            ),
            "cognito",
            {"logout_uri": "{client_id}"},
            id="provider_table_replaces_auth_table",
        ),
        pytest.param(
            AttrDict(
                {
                    "logout_params": {"federated": "true"},
                    "cognito": {"logout_params": {}},
                }
            ),
            "cognito",
            {},
            id="empty_provider_table_disables_fallback",
        ),
        pytest.param(
            AttrDict(
                {
                    "logout_params": ["not", "a", "table"],
                    "cognito": {"logout_params": {"federated": "true"}},
                }
            ),
            "cognito",
            {"federated": "true"},
            id="inapplicable_invalid_auth_table_is_ignored",
        ),
        pytest.param(
            AttrDict(
                {
                    "logout_params": {
                        "federated": True,
                        "legacy": False,
                        "max_age": 3,
                        "ratio": 1.5,
                        "id_token_hint": "",
                    }
                }
            ),
            "default",
            {
                "federated": "true",
                "legacy": "false",
                "max_age": "3",
                "ratio": "1.5",
                "id_token_hint": "",
            },
            id="scalars_become_text",
        ),
        pytest.param(
            {"logout_params": {"federated": "true"}},
            "default",
            {"federated": "true"},
            id="plain_dict_section",
        ),
    ],
)
def test_get_logout_params(
    auth_section: Mapping[str, Any], provider: str, expected: dict[str, str]
) -> None:
    """Resolve the ``logout_params`` table that applies to a provider."""
    assert _auth.get_logout_params(auth_section, provider) == expected


@pytest.mark.parametrize(
    ("auth_section", "provider", "expected_fragments"),
    [
        pytest.param(
            AttrDict({"logout_params": "secret-like"}),
            "default",
            ["in the [auth] section", "it is not a table"],
            id="table_is_string",
        ),
        pytest.param(
            AttrDict({"logout_params": ["secret-like"]}),
            "default",
            ["in the [auth] section", "it is not a table"],
            id="table_is_array",
        ),
        pytest.param(
            AttrDict({"cognito": {"logout_params": {"scopes": ["secret-like"]}}}),
            "cognito",
            ["in the [auth.cognito] section", '"scopes"'],
            id="value_is_array",
        ),
        pytest.param(
            AttrDict(
                {"cognito": {"logout_params": {"extra": {"inner": "secret-like"}}}}
            ),
            "cognito",
            ["in the [auth.cognito] section", '"extra"'],
            id="value_is_nested_table",
        ),
        pytest.param(
            AttrDict({"logout_params": {"since": date(2026, 1, 1)}}),
            "default",
            ["in the [auth] section", '"since"'],
            id="value_is_date",
        ),
    ],
)
def test_get_logout_params_rejects_invalid_table(
    auth_section: AttrDict, provider: str, expected_fragments: list[str]
) -> None:
    """Raise a ``StreamlitAuthError`` that names the section and key, not the value."""
    with pytest.raises(StreamlitAuthError) as exc_info:
        _auth.get_logout_params(auth_section, provider)

    message = str(exc_info.value)
    assert '"logout_params"' in message
    assert 'logout_params = { logout_hint = "{login_hint}" }' in message
    for fragment in expected_fragments:
        assert fragment in message
    assert "secret-like" not in message
    assert "2026" not in message


@pytest.mark.parametrize(
    ("value", "field_values", "expected_text", "expected_missing"),
    [
        pytest.param(
            "https://x.com/a?b=1", {}, "https://x.com/a?b=1", [], id="literal"
        ),
        pytest.param(
            "user-{sub}/{email}",
            {"sub": "123", "email": "a@b.com"},
            "user-123/a@b.com",
            [],
            id="text_and_fields",
        ),
        pytest.param(
            "{verified}-{admin}-{count}-{ratio}",
            {"verified": True, "admin": False, "count": 0, "ratio": 1.5},
            "true-false-0-1.5",
            [],
            id="booleans_and_numbers",
        ),
        pytest.param(
            "{email}-{tenant}-{groups}-{address}-{nickname}-{email}",
            {"email": "", "groups": ["a"], "address": {"city": "x"}, "nickname": None},
            "-----",
            ["email", "tenant", "groups", "address", "nickname"],
            id="missing_fields_listed_once_in_order",
        ),
        pytest.param(
            "{0.__class__}{email.__class__}{email!r}{email:>20}{weird-key}{}{émail}",
            {"email": "a@b.com", "émail": "x"},
            "{0.__class__}{email.__class__}{email!r}{email:>20}{weird-key}{}{émail}",
            [],
            id="non_placeholders_stay_literal",
        ),
        pytest.param(
            "{{email}}-{cognito:username}",
            {"email": "a@b.com", "cognito:username": "x"},
            "{a@b.com}-{cognito:username}",
            [],
            id="no_escape_syntax_and_colon_names_stay_literal",
        ),
        pytest.param(
            "{name}",
            {"name": "{client_id}", "client_id": "cid"},
            "{client_id}",
            [],
            id="substituted_text_not_expanded",
        ),
    ],
)
def test_resolve_logout_param_template(
    value: str,
    field_values: dict[str, Any],
    expected_text: str,
    expected_missing: list[str],
) -> None:
    """Substitute plain-name placeholders and report the missing fields."""
    assert _auth._resolve_logout_param_template(value, field_values) == (
        expected_text,
        expected_missing,
    )


_LOGOUT_ENDPOINT = "https://provider.com/logout"


_LOGOUT_CLIENT_ID = "test-client-id"


_LOGOUT_REDIRECT_URI = "https://myapp.com/oauth2callback"


_LOGOUT_DEFAULTS = {
    "client_id": _LOGOUT_CLIENT_ID,
    "post_logout_redirect_uri": _LOGOUT_REDIRECT_URI,
}


@pytest.mark.parametrize(
    ("end_session_endpoint", "id_token", "logout_params", "user_claims", "expected"),
    [
        pytest.param(
            _LOGOUT_ENDPOINT,
            "test-id-token",
            {
                "post_logout_redirect_uri": "",
                "id_token_hint": "",
                "logout_uri": "{post_logout_redirect_uri}",
            },
            None,
            {"client_id": _LOGOUT_CLIENT_ID, "logout_uri": _LOGOUT_REDIRECT_URI},
            id="cognito_rename",
        ),
        pytest.param(
            _LOGOUT_ENDPOINT,
            None,
            {"logout_hint": "{login_hint}"},
            {"login_hint": "hint-123", "email": "a@b.com"},
            {**_LOGOUT_DEFAULTS, "logout_hint": "hint-123"},
            id="entra_logout_hint_from_claim",
        ),
        pytest.param(
            _LOGOUT_ENDPOINT,
            None,
            {"federated": "true", "client_id": "other-client"},
            None,
            {**_LOGOUT_DEFAULTS, "client_id": "other-client", "federated": "true"},
            id="static_param_and_override",
        ),
        pytest.param(
            _LOGOUT_ENDPOINT,
            None,
            {"client_id": ""},
            None,
            {"post_logout_redirect_uri": _LOGOUT_REDIRECT_URI},
            id="remove_default",
        ),
        pytest.param(
            _LOGOUT_ENDPOINT,
            None,
            {"client_id": "{tenant}", "audience": "{tenant}"},
            {"email": "a@b.com"},
            _LOGOUT_DEFAULTS,
            id="skipped_entries_keep_defaults_and_add_nothing",
        ),
        pytest.param(
            _LOGOUT_ENDPOINT,
            None,
            {"x": "{client_id}", "y": "{id_token_hint}"},
            {"client_id": "evil", "id_token_hint": "leaked"},
            {**_LOGOUT_DEFAULTS, "x": _LOGOUT_CLIENT_ID},
            id="default_values_shadow_claims",
        ),
        pytest.param(
            f"{_LOGOUT_ENDPOINT}?id_token_hint=stale&keep=1",
            None,
            {"id_token_hint": ""},
            None,
            {"keep": "1", **_LOGOUT_DEFAULTS},
            id="removal_clears_endpoint_param",
        ),
        pytest.param(
            f"{_LOGOUT_ENDPOINT}?audience=api",
            None,
            {"audience": "{tenant}"},
            None,
            {"audience": "api", **_LOGOUT_DEFAULTS},
            id="skipped_entry_keeps_endpoint_param",
        ),
        pytest.param(
            _LOGOUT_ENDPOINT,
            None,
            {"x": "{0.__class__}{email!r}"},
            {"email": "a@b.com"},
            {**_LOGOUT_DEFAULTS, "x": "{0.__class__}{email!r}"},
            id="format_string_sent_literally",
        ),
    ],
)
def test_build_logout_url_with_logout_params(
    end_session_endpoint: str,
    id_token: str | None,
    logout_params: dict[str, str],
    user_claims: dict[str, Any] | None,
    expected: dict[str, str],
) -> None:
    """Apply ``logout_params`` on top of the default logout query parameters."""
    result = _auth.build_logout_url(
        end_session_endpoint=end_session_endpoint,
        client_id=_LOGOUT_CLIENT_ID,
        post_logout_redirect_uri=_LOGOUT_REDIRECT_URI,
        id_token=id_token,
        logout_params=logout_params,
        user_claims=user_claims,
    )

    parsed = urlparse(result)
    assert parsed._replace(query="").geturl() == _LOGOUT_ENDPOINT
    assert dict(parse_qsl(parsed.query, keep_blank_values=True)) == expected


def test_build_logout_url_warns_on_skipped_entry() -> None:
    """Log one warning per skipped entry, naming fields but no claim values."""
    with patch.object(_auth._LOGGER, "warning") as mock_warning:
        result = _auth.build_logout_url(
            end_session_endpoint=_LOGOUT_ENDPOINT,
            client_id=_LOGOUT_CLIENT_ID,
            post_logout_redirect_uri=_LOGOUT_REDIRECT_URI,
            id_token="test-id-token",
            logout_params={
                "logout_hint": "{email}-{tenant}-{groups}",
                "federated": "true",
            },
            user_claims={"email": "user@example.com", "groups": ["a"]},
        )

    mock_warning.assert_called_once()
    message = mock_warning.call_args.args[0] % mock_warning.call_args.args[1:]
    assert '"logout_hint"' in message
    assert '"tenant", "groups"' in message
    assert "user@example.com" not in message
    assert "test-id-token" not in message

    query = dict(parse_qsl(urlparse(result).query, keep_blank_values=True))
    assert query["federated"] == "true"
    assert "logout_hint" not in query


def test_set_cookie_with_chunks_rejects_unsplit_cookie_over_budget() -> None:
    """A cookie that needs no splitting still raises when it exceeds the budget."""
    set_calls: list[tuple[str, str]] = []

    def mock_set(name: str, value: str) -> None:
        set_calls.append((name, value))

    value = {"email": "user@example.com"}
    needed = len("c=") + len(create_realistic_signed_value("c", json.dumps(value)))

    with pytest.raises(StreamlitAuthError) as exc_info:
        set_cookie_with_chunks(
            mock_set,
            create_realistic_signed_value,
            "c",
            value,
            cookie_attr_size=0,
            max_header_bytes=needed - 1,
        )

    assert str(exc_info.value) == (
        f"Cookie 'c' needs {needed} bytes of the Cookie request header, but only "
        f"{needed - 1} bytes are available."
    )
    assert set_calls == []


def test_set_cookie_with_chunks_compresses_plain_cookie_over_budget() -> None:
    """A plain cookie under the browser limit but over the budget is compressed to fit."""
    cookies: dict[str, str] = {}

    def mock_set(name: str, value: str) -> None:
        cookies[name] = value

    value = {"token": "x" * 2000}
    plain_bytes = len("c=") + len(create_realistic_signed_value("c", json.dumps(value)))

    header_bytes = set_cookie_with_chunks(
        mock_set,
        create_realistic_signed_value,
        "c",
        value,
        cookie_attr_size=0,
        max_header_bytes=plain_bytes - 1,
    )

    assert set(cookies) == {"c"}
    assert cookies["c"].startswith("z:")
    assert header_bytes < plain_bytes


def test_set_cookie_with_chunks_does_not_split_compressed_cookie_over_budget() -> None:
    """A compressed cookie over the budget raises before any chunk is signed."""
    signed_names: list[str] = []

    def recording_sign(name: str, value: str) -> bytes:
        signed_names.append(name)
        return create_realistic_signed_value(name, value)

    def mock_set(_name: str, _value: str) -> None:
        raise AssertionError("No cookie should be written")

    with pytest.raises(StreamlitAuthError, match="bytes are available"):
        set_cookie_with_chunks(
            mock_set,
            recording_sign,
            "c",
            {"token": secrets.token_urlsafe(10_000)},
            cookie_attr_size=0,
            max_header_bytes=TEST_COOKIE_HEADER_LIMIT,
        )

    # Only the JSON and the compressed form were measured, no chunks.
    assert signed_names == ["c", "c"]


def test_set_cookie_with_chunks_rejects_split_cookie_over_budget() -> None:
    """A split cookie over the budget raises, and nothing is written."""
    cookies: dict[str, str] = {}

    def mock_set(name: str, value: str) -> None:
        cookies[name] = value

    value = {"token": secrets.token_urlsafe(3500)}
    header_bytes = set_cookie_with_chunks(
        mock_set,
        create_realistic_signed_value,
        "c",
        value,
        cookie_attr_size=0,
        max_header_bytes=TEST_COOKIE_HEADER_LIMIT,
    )
    assert cookies["c"] == "chunks-2"

    cookies.clear()
    with pytest.raises(
        StreamlitAuthError,
        match=rf"needs {header_bytes} bytes .* only {header_bytes - 1} bytes",
    ):
        set_cookie_with_chunks(
            mock_set,
            create_realistic_signed_value,
            "c",
            value,
            cookie_attr_size=0,
            max_header_bytes=header_bytes - 1,
        )
    assert cookies == {}


def test_validate_auth_credentials_accepts_logout_params() -> None:
    """``validate_auth_credentials`` accepts valid ``logout_params`` tables."""
    provider_section = {
        "client_id": "id",
        "client_secret": "secret",
        "server_metadata_url": "https://example.com/.well-known",
    }
    secrets_mock = MagicMock(
        load_if_toml_exists=MagicMock(return_value=True),
        get=MagicMock(
            return_value=AttrDict(
                {
                    "redirect_uri": "http://localhost:8501/oauth2callback",
                    "cookie_secret": "s",
                    "logout_params": {"federated": True},
                    "google": provider_section,
                    "cognito": {
                        **provider_section,
                        "logout_params": {"id_token_hint": "", "max_age": 3},
                    },
                }
            )
        ),
    )
    with patch("blitnoi._auth.secrets_singleton", secrets_mock):
        validate_auth_credentials("google")
        validate_auth_credentials("cognito")


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _entra_like_token_response(
    *, group_count: int, role_count: int = 0
) -> dict[str, Any]:
    """Return a token response shaped like one from Microsoft Entra ID.

    The ID token carries one GUID per group, and authlib copies its claims into
    ``userinfo``, which the identity cookie stores. The access token adds
    ``role_count`` GUID roles. A fixed seed keeps the cookie sizes stable.
    """
    rng = random.Random(14290)

    def guid() -> str:
        return str(uuid.UUID(int=rng.getrandbits(128)))

    def jwt(claims: dict[str, Any]) -> str:
        header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
        payload = _b64url(json.dumps(claims).encode())
        return f"{header}.{payload}.{_b64url(rng.randbytes(256))}"

    tenant = guid()
    claims = {
        "aud": guid(),
        "iss": f"https://login.microsoftonline.com/{tenant}/v2.0",
        "iat": 1_797_000_000,
        "exp": 1_797_003_600,
        "email": "jane.doe@contoso.com",
        "groups": [guid() for _ in range(group_count)],
        "name": "Jane Doe",
        "oid": guid(),
        "tid": tenant,
    }
    access_claims = dict(claims, roles=[guid() for _ in range(role_count)])
    return {
        "userinfo": claims,
        "id_token": jwt(claims),
        "access_token": jwt(access_claims),
    }


_ENTRA_ISSUER_TEMPLATE = "https://login.microsoftonline.com/{tenantid}/v2.0"


_ENTRA_TENANT_ID = "aaaabbbb-0000-cccc-1111-dddd2222eeee"


_OTHER_ENTRA_TENANT_ID = "bbbbcccc-1111-dddd-2222-eeee3333ffff"


@cache
def _rsa_signing_key() -> RSAKey:
    """Return one RSA key shared by the tests, because generating it is slow."""
    return RSAKey.generate_key(2048)


def _entra_issuer(tenant_id: str) -> str:
    return _ENTRA_ISSUER_TEMPLATE.replace("{tenantid}", tenant_id)


ORIGIN = "http://testserver"
SECRET = "a-test-secret-of-some-length"


@pytest.fixture
def provider(monkeypatch):
    """A provider whose answers a test gives, behind the real endpoints."""
    section = {"redirect_uri": f"{ORIGIN}/oauth2callback", "cookie_secret": SECRET}
    answers: list[dict[str, Any]] = []

    class Client:
        client_id = "test-client-id"

        async def authorize_access_token(self, _request) -> dict[str, Any]:
            return answers.pop(0)

        async def load_server_metadata(self) -> dict[str, Any]:
            return {"end_session_endpoint": "https://provider.example/logout"}

    monkeypatch.setattr(
        _auth,
        "secrets_singleton",
        SimpleNamespace(
            load_if_toml_exists=lambda: True,
            get=lambda key, default=None: (
                AttrDict(section) if key == "auth" else default
            ),
        ),
    )
    monkeypatch.setattr(
        _auth_routes, "_create_oauth_client", lambda _provider: (Client(), "/")
    )
    monkeypatch.setattr(
        _auth_routes, "_get_provider_by_state", lambda _request, _state: "default"
    )
    monkeypatch.delenv("WEBSOCKETS_MAX_LINE_LENGTH", raising=False)
    _config._reset()
    yield SimpleNamespace(section=section, answers=answers)
    _config._reset()


class Browser:
    """The cookies of a browser, which takes `Set-Cookie` headers in order."""

    def __init__(self) -> None:
        self.cookies: dict[str, str] = {}
        self.set_cookies: list[str] = []

    def header(self) -> str:
        return "; ".join(f"{name}={value}" for name, value in self.cookies.items())

    def get(self, route: str, query: str = "") -> str:
        """Asks for an endpoint; returns where it sends the browser."""
        status, headers, _ = _auth_routes.handle(
            route, query, [("cookie", self.header())] if self.cookies else []
        )
        assert status == 302
        self.set_cookies = [v for k, v in headers if k == "set-cookie"]
        for header in self.set_cookies:
            name, _, value = header.partition(";")[0].partition("=")
            if "Max-Age=0" in header or value == "null":
                self.cookies.pop(name, None)
            else:
                self.cookies[name] = value
        return dict(headers)["location"]

    def deleted(self) -> set[str]:
        return {
            header.partition("=")[0]
            for header in self.set_cookies
            if "Max-Age=0" in header
        }

    def user(self) -> dict[str, Any]:
        """`st.user`, as a WebSocket of this browser's page gets it."""
        return json.loads(
            _auth.user_info_for_connection(
                [("cookie", self.header()), ("origin", ORIGIN)], cookie_trusted=True
            )
        )

    def stored_tokens(self) -> set[str]:
        raw = _auth._get_signed_cookie_with_chunks(self.cookies, TOKENS_COOKIE_NAME)
        return set(json.loads(raw)) if raw else set()


def test_the_access_token_is_kept_only_when_it_is_exposed(provider):
    answer = {
        "userinfo": {"email": "user@example.com"},
        "id_token": "id-tok",
        "access_token": "access-tok",
    }
    provider.answers += [answer, answer]
    browser = Browser()

    browser.get("callback", "state=abc")
    assert browser.stored_tokens() == {"id_token"}
    assert browser.user()["tokens"] == {}

    provider.section["expose_tokens"] = ["id", "access"]
    browser.get("callback", "state=abc")
    assert browser.user()["tokens"] == {"id": "id-tok", "access": "access-tok"}


def test_an_identity_that_cannot_be_kept_sends_back_to_the_app(provider, caplog):
    provider.answers.append(_entra_like_token_response(group_count=300))
    browser = Browser()

    assert browser.get("callback", "state=abc") == "/"

    assert browser.cookies == {}
    assert {USER_COOKIE_NAME, TOKENS_COOKIE_NAME} <= browser.deleted()
    [record] = caplog.records
    assert record.getMessage().startswith("Login with provider 'default' failed: ")
    assert "bytes are available" in record.getMessage()
    assert _auth_routes._COOKIE_LIMIT_REMEDY in record.getMessage()


def test_a_smaller_login_leaves_no_cookie_of_a_larger_one(provider, monkeypatch):
    monkeypatch.setenv("WEBSOCKETS_MAX_LINE_LENGTH", "16384")
    provider.answers += [
        {
            "userinfo": {
                "email": "first@example.com",
                "groups": [secrets.token_hex(32) for _ in range(90)],
            },
            "id_token": secrets.token_hex(3000),
        },
        {"userinfo": {"email": "second@example.com"}, "id_token": "id-tok"},
        {"userinfo": {"email": "third@example.com"}},
    ]
    browser = Browser()

    browser.get("callback", "state=abc")
    assert {f"{USER_COOKIE_NAME}_1", f"{TOKENS_COOKIE_NAME}_1"} <= set(browser.cookies)
    assert browser.user()["email"] == "first@example.com"

    browser.get("callback", "state=abc")
    assert set(browser.cookies) == {USER_COOKIE_NAME, TOKENS_COOKIE_NAME}
    assert browser.user()["email"] == "second@example.com"

    # Without tokens, those of the login before go.
    browser.get("callback", "state=abc")
    assert set(browser.cookies) == {USER_COOKIE_NAME}


def test_a_chunk_written_again_is_deleted_first(provider):
    provider.answers += [
        {"userinfo": {"email": "a@example.com"}, "id_token": secrets.token_hex(3000)}
        for _ in range(2)
    ]
    browser = Browser()
    browser.get("callback", "state=abc")
    chunk = f"{TOKENS_COOKIE_NAME}_1"
    assert chunk in browser.cookies

    browser.get("callback", "state=abc")

    written = [h for h in browser.set_cookies if h.startswith(f"{chunk}=")]
    assert "Max-Age=0" in written[0]
    assert f"Max-Age={_auth.AUTH_COOKIE_MAX_AGE_SECONDS}" in written[-1]


@pytest.mark.parametrize(
    ("groups", "roles", "expose", "stored", "warnings"),
    [
        (100, 0, [], set(), ["No tokens are stored"]),
        (
            25,
            110,
            ["id", "access"],
            {"id_token"},
            ["access token isn't stored"],
        ),
        (
            100,
            0,
            ["id", "access"],
            set(),
            ["access token isn't stored", "No tokens are stored"],
        ),
    ],
)
def test_tokens_that_do_not_fit_beside_the_identity_are_dropped(
    provider, caplog, groups, roles, expose, stored, warnings
):
    provider.section["expose_tokens"] = expose
    answer = _entra_like_token_response(group_count=groups, role_count=roles)
    # A claim of this name must not pass for the exposed tokens.
    answer["userinfo"] = {**answer["userinfo"], "tokens": "a claim"}
    provider.answers.append(answer)
    browser = Browser()

    browser.get("callback", "state=abc")

    assert len(f"Cookie: {browser.header()}\r\n") <= 8192
    user = browser.user()
    assert user["email"] == "jane.doe@contoso.com"
    assert set(user["tokens"]) == {name.removesuffix("_token") for name in stored}
    assert browser.stored_tokens() == stored
    messages = [record.getMessage() for record in caplog.records]
    for message, expected in zip(messages, warnings, strict=True):
        assert expected in message
        assert "bytes are available" in message


def test_the_header_s_limit_is_the_websocket_server_s(provider, monkeypatch):
    monkeypatch.setenv("WEBSOCKETS_MAX_LINE_LENGTH", "16384")
    provider.answers.append(_entra_like_token_response(group_count=100))
    browser = Browser()

    browser.get("callback", "state=abc")

    assert browser.stored_tokens() == {"id_token"}


def signed_in(provider) -> Browser:
    provider.answers.append(
        {
            "userinfo": {
                "email": "user@example.com",
                "login_hint": "hint-123",
                "tokens": "a claim",
            },
            "id_token": "test-id-token",
        }
    )
    browser = Browser()
    browser.get("callback", "state=abc")
    return browser


def test_logging_out_applies_the_provider_s_logout_params(provider):
    browser = signed_in(provider)
    provider.section["logout_params"] = {"federated": "true"}
    provider.section["default"] = {
        "logout_params": {
            "logout_hint": "{login_hint}",
            "id_token_hint": "",
            "app_origin": "{origin}",
            "app_tokens": "{tokens}",
        }
    }

    location = browser.get("logout")

    assert location.startswith("https://provider.example/logout?")
    assert parse_qs(urlparse(location).query, keep_blank_values=True) == {
        "client_id": ["test-client-id"],
        "post_logout_redirect_uri": [f"{ORIGIN}/oauth2callback"],
        "logout_hint": ["hint-123"],
    }
    assert browser.cookies == {}


def test_wrong_logout_params_log_out_of_the_app_alone(provider, caplog):
    browser = signed_in(provider)
    provider.section["default"] = {"logout_params": {"logout_hint": ["a"]}}

    assert browser.get("logout") == "/"

    assert browser.cookies == {}
    [record] = caplog.records
    assert record.levelno == logging.ERROR
    assert "[auth.default]" in record.getMessage()


def parse_id_token(
    metadata_issuer: str, claims: dict[str, Any], key_issuer: str | None = None
) -> Any:
    """The claims of an ID token signed here, as the OAuth client reads it."""
    signing_key = _rsa_signing_key()
    public_jwk = {**signing_key.as_dict(private=False), "kid": "key-1"}
    if key_issuer is not None:
        public_jwk["issuer"] = key_issuer
    now = int(time.time())
    id_token = jwt.encode(
        {"alg": "RS256", "kid": "key-1"},
        {
            "sub": "user",
            "aud": "client-id",
            "iat": now,
            "exp": now + 300,
            "nonce": "nonce",
            **claims,
        },
        signing_key,
    )
    client = _auth_routes._oauth_class().oauth2_client_cls(
        MagicMock(),
        "default",
        client_id="client-id",
        issuer=metadata_issuer,
        jwks_uri="https://provider.example/keys",
        client_kwargs={
            "transport": httpx.MockTransport(
                lambda _request: httpx.Response(200, json={"keys": [public_jwk]})
            )
        },
    )
    # As `authorize_access_token` calls it.
    return asyncio.run(
        client.parse_id_token(
            {"id_token": id_token, "access_token": "access-token"},
            nonce="nonce",
        )
    )


@pytest.mark.parametrize(
    "key_issuer", [_ENTRA_ISSUER_TEMPLATE, _entra_issuer(_ENTRA_TENANT_ID), None]
)
def test_entra_s_issuer_is_the_one_of_the_token_s_tenant(key_issuer):
    claims = parse_id_token(
        _ENTRA_ISSUER_TEMPLATE,
        {"iss": _entra_issuer(_ENTRA_TENANT_ID), "tid": _ENTRA_TENANT_ID},
        key_issuer,
    )

    assert claims["tid"] == _ENTRA_TENANT_ID


@pytest.mark.parametrize(
    ("iss", "tid", "key_issuer"),
    [
        (
            _entra_issuer(_OTHER_ENTRA_TENANT_ID),
            _ENTRA_TENANT_ID,
            _ENTRA_ISSUER_TEMPLATE,
        ),
        (_entra_issuer("contoso"), "contoso", _ENTRA_ISSUER_TEMPLATE),
        (
            _entra_issuer(_ENTRA_TENANT_ID),
            _ENTRA_TENANT_ID,
            _entra_issuer(_OTHER_ENTRA_TENANT_ID),
        ),
    ],
    ids=["another-tenant", "not-a-guid", "a-key-of-another-tenant"],
)
def test_a_wrong_entra_issuer_is_refused(iss, tid, key_issuer):
    with pytest.raises(Exception, match=r"Invalid claim.*iss"):
        parse_id_token(_ENTRA_ISSUER_TEMPLATE, {"iss": iss, "tid": tid}, key_issuer)


def test_an_unknown_signing_key_is_refused():
    claims = MagicMock(header={"kid": "unknown-key"})
    claims.get.return_value = _ENTRA_TENANT_ID

    assert not _auth_routes._is_valid_entra_tenant_issuer(
        claims,
        _entra_issuer(_ENTRA_TENANT_ID),
        _ENTRA_ISSUER_TEMPLATE,
        {"keys": [{"kid": "key-1", "issuer": _ENTRA_ISSUER_TEMPLATE}]},
    )


def test_other_issuers_match_exactly():
    issuer = "https://provider.example"
    assert parse_id_token(issuer, {"iss": issuer})["iss"] == issuer
    with pytest.raises(Exception, match=r"Invalid claim.*iss"):
        parse_id_token(issuer, {"iss": "https://other.example"})


def test_sign_ins_of_several_tabs_can_all_end(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(time, "time", lambda: now[0])
    integration = _auth_routes._oauth_class().framework_integration_cls("default")
    session: dict[str, Any] = {}

    async def begin(state: str) -> None:
        now[0] += 1
        await integration.set_state_data(session, state, {"nonce": state})

    async def pending(states: str) -> str:
        found = [await integration.get_state_data(session, state) for state in states]
        return "".join(data["nonce"] for data in found if data)

    async def scenario() -> None:
        for state in "abcdef":
            await begin(state)
        # The oldest made room for the sixth.
        assert await pending("abcdef") == "bcdef"
        await integration.clear_state_data(session, "c")
        assert await pending("abcdef") == "bdef"
        now[0] += integration.expires_in + 1
        assert await pending("abcdef") == ""
        await begin("g")
        assert list(session) == ["_state_default_g"]

    asyncio.run(scenario())


def test_the_state_of_a_sign_in_names_its_flow():
    # Authlib refuses the return from the provider without it, from 1.10 on.
    client = _auth_routes._oauth_class().oauth2_client_cls(
        _auth_routes._oauth_class().framework_integration_cls("default"),
        "default",
        client_id="client-id",
        authorize_url="https://provider.example/authorize",
    )
    request = MagicMock(session={})
    asyncio.run(client.authorize_redirect(request, "http://localhost/oauth2callback"))

    [state] = request.session.values()
    assert state["data"]["flow"] == "authorize"
    assert "url" not in state["data"]
