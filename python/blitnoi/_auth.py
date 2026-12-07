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
# Adapted from Streamlit 1.66's `streamlit.auth_util` for Blitnoï.
"""Authentication as Streamlit 1.66 has it: the helpers of its `auth_util`,
the signed cookies of its Starlette server, and how its WebSocket tells who
the viewer of a new connection is, which `st.user` shows."""

from __future__ import annotations

import functools
import logging
import re
import warnings
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from urllib.parse import parse_qsl, urlencode, urlparse

from blitnoi import _config, _json
from blitnoi._context import _parse_cookies
from blitnoi._secrets import AttrDict, secrets_singleton
from blitnoi.errors import StreamlitAuthError, StreamlitMissingAuthlibError

_LOGGER = logging.getLogger(__name__)

USER_COOKIE_NAME = "_streamlit_user"
TOKENS_COOKIE_NAME = "_streamlit_user_tokens"
SESSION_COOKIE_NAME = "_streamlit_session"
AUTH_COOKIE_MAX_AGE_SECONDS = 30 * 24 * 60 * 60
_AUTH_COOKIE_GRACE_PERIOD_SECONDS = 24 * 60 * 60
_DEFAULT_SIGNED_VALUE_MAX_AGE_DAYS = (
    AUTH_COOKIE_MAX_AGE_SECONDS + _AUTH_COOKIE_GRACE_PERIOD_SECONDS
) / 86400

MAX_COOKIE_BYTES = 4096
# Room for the signature, which varies a little.
SIGNING_OVERHEAD_SAFETY_BUFFER = 50
# Base64 encoding of 1 byte = 4 bytes, so overhead = total - 4.
SINGLE_BYTE_BASE64_SIZE = 4
_PROVIDER_TOKEN_ALGORITHM = "HS256"  # noqa: S105
# joserfc warns about symmetric keys shorter than 112 bits.
_JOSERFC_MIN_KEY_BYTES = 14


def is_authlib_installed() -> bool:
    """Whether Authlib 1.3.2 or later is installed."""
    try:
        import authlib  # noqa: PLC0415
        from packaging.version import InvalidVersion, Version  # noqa: PLC0415
    except ImportError:
        return False
    try:
        return Version(authlib.__version__) >= Version("1.3.2")
    except InvalidVersion:
        return False


def _generated_cookie_secret() -> str:
    """Streamlit's default `server.cookieSecret`: random, once per process,
    even when sessions ask for it at once; the one `st.get_option` gives."""
    return _config.generated_cookie_secret()


def _cookie_secret_option() -> str:
    return _config.get_option("server.cookieSecret") or _generated_cookie_secret()


def get_cookie_secret() -> str:
    """The secret that signs cookies: `server.cookieSecret`, or the
    `cookie_secret` of the `[auth]` secrets."""
    cookie_secret = _cookie_secret_option()
    if secrets_singleton.load_if_toml_exists():
        auth_section = secrets_singleton.get("auth")
        if auth_section:
            cookie_secret = auth_section.get("cookie_secret", cookie_secret)
    return cookie_secret


def get_signing_secret() -> str:
    """The secret that signs provider tokens, as `get_cookie_secret`."""
    return get_cookie_secret()


def get_secrets_auth_section() -> AttrDict:
    """The `[auth]` section of the secrets, empty when there is none."""
    auth_section = AttrDict({})
    if secrets_singleton.load_if_toml_exists():
        auth_section = cast("AttrDict", secrets_singleton.get("auth", AttrDict({})))
    return auth_section


def get_expose_tokens_config() -> list[str]:
    """The tokens `expose_tokens` exposes in `st.user.tokens`: "id",
    "access", both, or none."""
    expose_tokens = get_secrets_auth_section().get("expose_tokens")
    if isinstance(expose_tokens, str):
        result = [expose_tokens]
    elif isinstance(expose_tokens, list):
        result = [str(token) for token in expose_tokens]
    else:
        return []
    if set(result) - {"id", "access"}:
        raise StreamlitAuthError(
            "Invalid expose_tokens configuration. Only 'id' and 'access' are allowed."
        )
    return result


def get_redirect_uri(auth_section: AttrDict) -> str | None:
    """The `redirect_uri` of the section, with `{port}` filled in."""
    if "redirect_uri" not in auth_section:
        return None
    redirect_uri: str = auth_section["redirect_uri"]
    if "{port}" in redirect_uri:
        redirect_uri = redirect_uri.replace(
            "{port}", str(_config.get_option("server.port"))
        )
    try:
        redirect_uri_parsed = urlparse(redirect_uri)
    except ValueError:
        raise StreamlitAuthError(
            f"Invalid redirect_uri: {redirect_uri}. Please check your configuration."
        ) from None
    return redirect_uri_parsed.geturl()


def get_validated_redirect_uri() -> str | None:
    """The `redirect_uri` of the secrets, when it ends with /oauth2callback."""
    auth_section = get_secrets_auth_section()
    if not auth_section:
        return None
    redirect_uri = get_redirect_uri(auth_section)
    if not redirect_uri:
        return None
    if not redirect_uri.endswith("/oauth2callback"):
        _LOGGER.warning("Redirect URI does not end with /oauth2callback")
        return None
    return redirect_uri


def get_origin_from_redirect_uri() -> str | None:
    """The scheme and host of the `redirect_uri` of the secrets."""
    auth_section = get_secrets_auth_section()
    if not auth_section:
        return None
    redirect_uri = get_redirect_uri(auth_section)
    if not redirect_uri:
        return None
    parsed = urlparse(redirect_uri)
    return f"{parsed.scheme}://{parsed.netloc}"


def build_logout_url(
    end_session_endpoint: str,
    client_id: str,
    post_logout_redirect_uri: str,
    id_token: str | None = None,
) -> str:
    """The provider's logout URL, with the parameters OIDC wants."""
    logout_params: dict[str, str] = {
        "client_id": client_id,
        "post_logout_redirect_uri": post_logout_redirect_uri,
    }
    if id_token:
        logout_params["id_token_hint"] = id_token
    parsed = urlparse(end_session_endpoint)
    merged_params = {**dict(parse_qsl(parsed.query)), **logout_params}
    return parsed._replace(query=urlencode(merged_params)).geturl()


def _get_provider_token_expiration_timestamp() -> int:
    return int((datetime.now(UTC) + timedelta(minutes=2)).timestamp())


def _ensure_joserfc_security_warning_suppressed() -> None:
    from joserfc.errors import SecurityWarning  # noqa: PLC0415

    for action, _msg, category, _module, _lineno in warnings.filters:
        if action == "ignore" and category is SecurityWarning:
            return
    warnings.filterwarnings("ignore", category=SecurityWarning)


@functools.cache
def _warn_short_signing_secret_once() -> None:
    _LOGGER.warning(
        "auth.cookie_secret / server.cookieSecret is shorter than %d bytes "
        "(112 bits). Use a longer, randomly generated secret to ensure "
        "adequate cryptographic strength.",
        _JOSERFC_MIN_KEY_BYTES,
    )


def _get_joserfc_signing_key() -> Any:
    from joserfc.jwk import OctKey  # noqa: PLC0415

    _ensure_joserfc_security_warning_suppressed()
    secret = get_signing_secret()
    if len(secret) < _JOSERFC_MIN_KEY_BYTES:
        _warn_short_signing_secret_once()
    return OctKey.import_key(secret)


def _encode_provider_token_with_joserfc(provider: str) -> str:
    from joserfc import jwt  # noqa: PLC0415

    header = {"alg": _PROVIDER_TOKEN_ALGORITHM}
    payload = {"provider": provider, "exp": _get_provider_token_expiration_timestamp()}
    return jwt.encode(header, payload, _get_joserfc_signing_key())


def _encode_provider_token_with_authlib(provider: str) -> str:
    from authlib.jose import jwt  # noqa: PLC0415

    header = {"alg": _PROVIDER_TOKEN_ALGORITHM}
    payload = {"provider": provider, "exp": _get_provider_token_expiration_timestamp()}
    provider_token = cast(
        "str | bytes", jwt.encode(header, payload, get_signing_secret())
    )
    if isinstance(provider_token, bytes):
        return provider_token.decode("latin-1")
    return provider_token


def _validate_provider_token_claims(claims: Mapping[str, Any]) -> dict[str, Any]:
    provider = claims.get("provider")
    if provider is None:
        raise ValueError("provider claim is missing")
    if not isinstance(provider, str):
        raise TypeError("provider claim is invalid")
    if provider == "":
        raise ValueError("provider claim is empty")
    exp = claims.get("exp")
    if exp is None:
        raise ValueError("exp claim is missing")
    if isinstance(exp, bool) or not isinstance(exp, (int, float)):
        raise TypeError("exp claim is invalid")
    if exp <= datetime.now(UTC).timestamp():
        raise ValueError("token has expired")
    return {"provider": provider, "exp": int(exp)}


def _decode_provider_token_with_joserfc(provider_token: str) -> dict[str, Any]:
    from joserfc import jwt  # noqa: PLC0415
    from joserfc.errors import JoseError  # noqa: PLC0415

    try:
        decoded_token = jwt.decode(
            provider_token,
            _get_joserfc_signing_key(),
            algorithms=[_PROVIDER_TOKEN_ALGORITHM],
        )
        return _validate_provider_token_claims(decoded_token.claims)
    except (JoseError, TypeError, ValueError) as e:
        raise StreamlitAuthError(f"Error decoding provider token: {e}") from None


def _decode_provider_token_with_authlib(provider_token: str) -> dict[str, Any]:
    from authlib.jose import JoseError, jwt  # noqa: PLC0415

    claim_options = {"exp": {"essential": True}, "provider": {"essential": True}}
    try:
        payload = jwt.decode(
            provider_token, get_signing_secret(), claims_options=claim_options
        )
        payload.validate()
    except (JoseError, TypeError, ValueError) as e:
        raise StreamlitAuthError(f"Error decoding provider token: {e}") from None
    return cast("dict[str, Any]", payload)


def encode_provider_token(provider: str) -> str:
    """A signed JWT naming the provider, which expires in 2 minutes."""
    try:
        return _encode_provider_token_with_joserfc(provider)
    except ImportError:
        try:
            return _encode_provider_token_with_authlib(provider)
        except ImportError:
            raise StreamlitMissingAuthlibError from None


def decode_provider_token(provider_token: str) -> dict[str, Any]:
    """The claims of a provider token, validated."""
    try:
        return _decode_provider_token_with_joserfc(provider_token)
    except ImportError:
        try:
            return _decode_provider_token_with_authlib(provider_token)
        except ImportError:
            raise StreamlitMissingAuthlibError from None


def generate_default_provider_section(auth_section: AttrDict) -> dict[str, Any]:
    """The provider settings of an `[auth]` section without named providers."""
    default_provider_section = {}
    if auth_section.get("client_id"):
        default_provider_section["client_id"] = auth_section.get("client_id")
    if auth_section.get("client_secret"):
        default_provider_section["client_secret"] = auth_section.get("client_secret")
    if auth_section.get("server_metadata_url"):
        default_provider_section["server_metadata_url"] = auth_section.get(
            "server_metadata_url"
        )
    if auth_section.get("client_kwargs"):
        default_provider_section["client_kwargs"] = cast(
            "AttrDict", auth_section.get("client_kwargs", AttrDict({}))
        ).to_dict()
    if auth_section.get("expose_tokens"):
        default_provider_section["expose_tokens"] = auth_section.get("expose_tokens")
    return default_provider_section


def set_cookie_with_chunks(
    set_single_cookie_fn: Callable[[str, str], None],
    create_signed_value_fn: Callable[[str, str], bytes],
    cookie_name: str,
    value: dict[str, Any],
    *,
    cookie_attr_size: int,
) -> None:
    """Sets a cookie, split in several when browsers would refuse it."""
    serialized_cookie_value = _json.dumps(value)
    signed_value = create_signed_value_fn(cookie_name, serialized_cookie_value)
    actual_cookie_size = len(cookie_name) + 1 + len(signed_value) + cookie_attr_size
    if actual_cookie_size > MAX_COOKIE_BYTES:
        _LOGGER.debug(
            "Cookie size (%d bytes) exceeds browser limit. Splitting into multiple cookies.",
            actual_cookie_size,
        )
        _set_split_cookie(
            set_single_cookie_fn,
            create_signed_value_fn,
            cookie_name,
            serialized_cookie_value,
            cookie_attr_size=cookie_attr_size,
        )
    else:
        set_single_cookie_fn(cookie_name, serialized_cookie_value)


def _calculate_signing_overhead(
    create_signed_value_fn: Callable[[str, str], bytes], cookie_name: str
) -> int:
    signed = create_signed_value_fn(cookie_name, "x")
    return len(signed) - SINGLE_BYTE_BASE64_SIZE


def _set_split_cookie(
    set_single_cookie_fn: Callable[[str, str], None],
    create_signed_value_fn: Callable[[str, str], bytes],
    cookie_name: str,
    value: str,
    *,
    cookie_attr_size: int,
) -> None:
    signing_overhead = (
        _calculate_signing_overhead(create_signed_value_fn, cookie_name)
        + SIGNING_OVERHEAD_SAFETY_BUFFER
    )
    available_for_signed_value = (
        MAX_COOKIE_BYTES - len(cookie_name) - 1 - cookie_attr_size
    )
    available_for_base64_value = available_for_signed_value - signing_overhead
    if available_for_base64_value < SINGLE_BYTE_BASE64_SIZE:
        raise StreamlitAuthError("Not enough space available for the signed value.")
    chunk_size = (available_for_base64_value * 3) // 4
    chunks = [value[i : i + chunk_size] for i in range(0, len(value), chunk_size)]
    if len(chunks) == 1:
        set_single_cookie_fn(cookie_name, chunks[0])
        return
    set_single_cookie_fn(cookie_name, f"chunks-{len(chunks)}")
    for i, chunk in enumerate(chunks):
        set_single_cookie_fn(f"{cookie_name}_{i + 1}", chunk)
    _LOGGER.info("Split cookie '%s' into %d chunks", cookie_name, len(chunks))


_chunks_regex = re.compile(rb"chunks-(\d+)")


def get_cookie_with_chunks(
    get_single_cookie_fn: Callable[[str], bytes | None], cookie_name: str
) -> bytes | None:
    """A cookie, put back together when it was split."""
    cookie_value = get_single_cookie_fn(cookie_name)
    if cookie_value is None:
        return cookie_value
    match = _chunks_regex.match(cookie_value)
    if match is None:
        return cookie_value
    try:
        chunk_count = int(match.group(1))
    except (ValueError, TypeError):
        _LOGGER.exception("Invalid chunk count for cookie '%s'", cookie_name)
        return None
    chunks = []
    for i in range(chunk_count):
        chunk_value = get_single_cookie_fn(f"{cookie_name}_{i + 1}")
        if chunk_value is None:
            _LOGGER.error("Missing chunk %d for cookie '%s'", i + 1, cookie_name)
            return None
        chunks.append(chunk_value)
    return b"".join(chunks)


def validate_auth_credentials(provider: str) -> None:
    """Checks the `[auth]` secrets for `provider`, as `st.login` does."""
    if not secrets_singleton.load_if_toml_exists():
        raise StreamlitAuthError(
            """To use authentication features you need to configure credentials for at
            least one authentication provider in `.streamlit/secrets.toml`."""
        )
    auth_section = secrets_singleton.get("auth")
    if auth_section is None:
        raise StreamlitAuthError(
            """To use authentication features you need to configure credentials for at
            least one authentication provider in `.streamlit/secrets.toml`."""
        )
    if "redirect_uri" not in auth_section:
        raise StreamlitAuthError(
            """Authentication credentials in `.streamlit/secrets.toml` are missing the
            "redirect_uri" key. Please check your configuration."""
        )
    if "cookie_secret" not in auth_section:
        raise StreamlitAuthError(
            """Authentication credentials in `.streamlit/secrets.toml` are missing the
            "cookie_secret" key. Please check your configuration."""
        )
    provider_section = auth_section.get(provider)
    if "_" in provider:
        raise StreamlitAuthError(
            f'Auth provider name "{provider}" contains an underscore. '
            f"Please use a provider name without underscores."
        )
    if provider_section is None and provider == "default":
        provider_section = generate_default_provider_section(auth_section)
    if provider_section is None:
        if provider == "default":
            raise StreamlitAuthError(
                """Authentication credentials in `.streamlit/secrets.toml` are missing for
                the default authentication provider. Please check your configuration."""
            )
        raise StreamlitAuthError(
            f"Authentication credentials in `.streamlit/secrets.toml` are missing for "
            f'the authentication provider "{provider}". Please check your '
            f"configuration."
        )
    if not isinstance(provider_section, Mapping):
        raise StreamlitAuthError(
            f"Authentication credentials in `.streamlit/secrets.toml` for the "
            f'authentication provider "{provider}" must be valid TOML. Please check '
            f"your configuration."
        )
    required_keys = ["client_id", "client_secret", "server_metadata_url"]
    missing_keys = [key for key in required_keys if key not in provider_section]
    if missing_keys:
        if provider == "default":
            raise StreamlitAuthError(
                "Authentication credentials in `.streamlit/secrets.toml` for the "
                f"default authentication provider are missing the following keys: "
                f"{missing_keys}. Please check your configuration."
            )
        raise StreamlitAuthError(
            "Authentication credentials in `.streamlit/secrets.toml` for the "
            f'authentication provider "{provider}" are missing the following keys: '
            f"{missing_keys}. Please check your configuration."
        )


# Signed cookies, as Streamlit's Starlette server signs them.


def create_signed_value(secret: str, name: str, value: str | bytes) -> bytes:
    """`value`, signed with itsdangerous, with the cookie's name as salt."""
    from itsdangerous import URLSafeTimedSerializer  # noqa: PLC0415

    serializer = URLSafeTimedSerializer(secret, salt=name)
    if isinstance(value, bytes):
        value = value.decode("utf-8")
    return serializer.dumps(value).encode("utf-8")


def decode_signed_value(
    secret: str,
    name: str,
    value: str | bytes,
    max_age_days: float = _DEFAULT_SIGNED_VALUE_MAX_AGE_DAYS,
) -> bytes | None:
    """The value of a signed cookie; None when it is invalid or too old."""
    try:
        from itsdangerous import (  # noqa: PLC0415
            BadSignature,
            URLSafeTimedSerializer,
        )
    except ImportError:
        return None
    if not value:
        return None
    try:
        if isinstance(value, bytes):
            value = value.decode("utf-8")
        serializer = URLSafeTimedSerializer(secret, salt=name)
        decoded = serializer.loads(value, max_age=int(max_age_days * 86400))
    # A value too old raises SignatureExpired, a BadSignature.
    except (BadSignature, UnicodeDecodeError):
        return None
    if isinstance(decoded, str):
        return decoded.encode("utf-8")
    if isinstance(decoded, bytes):
        return decoded
    return None


# Who the viewer of a connection is.


def _header(headers: list[tuple[str, str]], name: str) -> str | None:
    """The first value of a header, as Starlette reads it."""
    return next((value for key, value in headers if key.lower() == name), None)


def _get_signed_cookie_with_chunks(
    cookies: dict[str, str], cookie_name: str
) -> bytes | None:
    secret = get_cookie_secret()

    def get_single_cookie(name: str) -> bytes | None:
        raw_value = cookies.get(name)
        if raw_value is None:
            return None
        return decode_signed_value(secret, name, raw_value.encode("latin-1"))

    return get_cookie_with_chunks(get_single_cookie, cookie_name)


def _parse_decoded_user_cookie(decoded_cookie: bytes, origin: str) -> dict[str, Any]:
    """The identity of the auth cookie, when it was made for this origin."""
    try:
        payload = _json.loads(decoded_cookie.decode("utf-8"))
    except (UnicodeDecodeError, _json.JSONDecodeError):
        _LOGGER.exception("Error decoding auth cookie payload")
        return {}
    parsed_origin = urlparse(origin)
    if not parsed_origin.scheme or not parsed_origin.netloc:
        return {}
    expected_origin = f"{parsed_origin.scheme}://{parsed_origin.netloc}"
    if payload.get("origin") != expected_origin:
        _LOGGER.error(
            "Origin mismatch, the origin of websocket request is not the "
            "same origin of redirect_uri in secrets.toml",
        )
        return {}
    user_info: dict[str, Any] = {"is_logged_in": payload.get("is_logged_in", False)}
    payload.pop("origin", None)
    payload.pop("is_logged_in", None)
    user_info.update(payload)
    return user_info


def _is_managed_sign_in(payload: Mapping[str, Any]) -> bool:
    """Whether an identity is a sign-in with a managed password or the
    directory, a Blitnoï extension (docs/specs/speci_issue_8518.md, FR-3),
    rather than one of `st.login`'s."""
    return payload.get("provider") in {"password", "ldap"} and "sid" in payload


def _checked_sign_in(user_info: dict[str, Any]) -> dict[str, Any]:
    """The identity of a cookie, once the server has checked the sign-in it
    names (FR-4, FR-20): the account's name, e-mail address and roles come
    from the store, and a sign-in that ended is no identity. An identity of
    `st.login` is left as it is."""
    if not _is_managed_sign_in(user_info):
        return user_info
    from blitnoi import _auth_local  # noqa: PLC0415

    return (_auth_local.identity(user_info) or {}) if _auth_local.in_use() else {}


def has_identity(headers: list[tuple[str, str]]) -> bool:
    """Whether the cookies of a request name a viewer who signed in, which
    the gate of `blitnoi.auth.required` asks (FR-24). An identity from
    `server.trustedUserHeaders` does not open the gate."""
    cookie_header = _header(headers, "cookie")
    if not cookie_header:
        return False
    try:
        raw = _get_signed_cookie_with_chunks(
            _parse_cookies(cookie_header), USER_COOKIE_NAME
        )
        payload = _json.loads(raw.decode("utf-8")) if raw else None
    except Exception:  # noqa: BLE001 (a cookie that does not read is no identity)
        return False
    if not isinstance(payload, dict) or not payload.get("is_logged_in"):
        return False
    return bool(_checked_sign_in(payload))


def _gather_user_info(headers: list[tuple[str, str]]) -> dict[str, str | None]:
    """The identity of `server.trustedUserHeaders`: each header's first
    value, under its key."""
    user_info: dict[str, str | None] = {}
    mapping = _config.get_option("server.trustedUserHeaders")
    if isinstance(mapping, str):
        # Set by an environment variable or a flag: a JSON object, as
        # Streamlit reads it.
        try:
            mapping = _json.loads(mapping)
        except ValueError:
            return user_info
    if not isinstance(mapping, dict):
        return user_info
    for header_name, user_key in mapping.items():
        user_info[user_key] = _header(headers, str(header_name).lower())
    return user_info


def user_info_for_connection(
    headers: list[tuple[str, str]], cookie_trusted: bool
) -> str:
    """Who the viewer of a new connection is, as Streamlit's WebSocket tells
    it, as a JSON object: the identity of the auth cookie when the
    connection carried the XSRF token, then the trusted headers."""
    user_info: dict[str, Any] = {}
    if cookie_trusted:
        origin = _header(headers, "origin") or ""
        cookie_header = _header(headers, "cookie")
        cookies = _parse_cookies(cookie_header) if cookie_header else {}
        expose_tokens = get_expose_tokens_config()
        try:
            raw_auth_cookie = _get_signed_cookie_with_chunks(cookies, USER_COOKIE_NAME)
            if raw_auth_cookie:
                user_info.update(_parse_decoded_user_cookie(raw_auth_cookie, origin))
                user_info = _checked_sign_in(user_info)
                raw_token_cookie = _get_signed_cookie_with_chunks(
                    cookies, TOKENS_COOKIE_NAME
                )
                if raw_token_cookie:
                    all_tokens = _json.loads(raw_token_cookie)
                    user_info["tokens"] = {
                        token_type: all_tokens[f"{token_type}_token"]
                        for token_type in expose_tokens
                        if f"{token_type}_token" in all_tokens
                    }
        except Exception:
            _LOGGER.exception("Error parsing auth cookie for websocket")
    # Trusted headers override the auth cookie.
    user_info.update(_gather_user_info(headers))
    return _json.dumps(user_info)


def user_info_for_request(headers: list[tuple[str, str]]) -> str:
    """Who sent a request of the page, such as one for a media file, as
    `user_info_for_connection` tells it of the WebSocket. An image or a
    video names no origin: its request is taken as one of the cookie's,
    whose `SameSite` keeps it from other sites' pages; a proxy may have
    changed the `Host` the page's origin would be made of."""
    if not _header(headers, "origin"):
        cookie_header = _header(headers, "cookie")
        try:
            raw = _get_signed_cookie_with_chunks(
                _parse_cookies(cookie_header) if cookie_header else {},
                USER_COOKIE_NAME,
            )
            payload = _json.loads(raw.decode("utf-8")) if raw else None
        except Exception:  # noqa: BLE001 (a cookie that does not read is no one)
            payload = None
        origin = payload.get("origin") if isinstance(payload, dict) else None
        if isinstance(origin, str):
            headers = [*headers, ("origin", origin)]
    return user_info_for_connection(headers, True)
