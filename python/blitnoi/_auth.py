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
# Adapted from Streamlit 1.69's `streamlit.auth_util` for Blitnoï.
"""Authentication as Streamlit 1.69 has it: the helpers of its `auth_util`,
the signed cookies of its Starlette server, and how its WebSocket tells who
the viewer of a new connection is, which `st.user` shows."""

from __future__ import annotations

import base64
import functools
import logging
import re
import warnings
import zlib
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple, cast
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
# What marks a cookie's value as compressed. JSON never starts with it.
_COMPRESSED_COOKIE_PREFIX = "z:"
# What separates the cookies of a request's `Cookie` header.
COOKIE_HEADER_SEPARATOR = "; "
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


_LOGOUT_PARAMS_EXAMPLE = 'logout_params = { logout_hint = "{login_hint}" }'


def _to_query_text(value: object) -> str | None:
    """Return the query text for a string, number, or boolean, else ``None``.

    Booleans become ``true`` or ``false``, the form providers expect.
    """
    # Check bool first, because bool is a subclass of int.
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (str, int, float)):
        return str(value)
    return None


def _invalid_logout_params_error(section_name: str, problem: str) -> StreamlitAuthError:
    """Build the error for an invalid ``logout_params`` table."""
    return StreamlitAuthError(
        f'Invalid "logout_params" in the {section_name} section of '
        f"`.streamlit/secrets.toml`: {problem}. Expected a table that maps query "
        f"parameter names to strings, numbers, or booleans, for example: "
        f"`{_LOGOUT_PARAMS_EXAMPLE}`"
    )


def get_logout_params(auth_section: Mapping[str, Any], provider: str) -> dict[str, str]:
    """The `logout_params` table that applies to a provider, validated, as
    text: a provider section's own replaces the one of `[auth]`; the two are
    not merged."""
    provider_section = auth_section.get(provider)
    if isinstance(provider_section, Mapping) and "logout_params" in provider_section:
        logout_params = provider_section["logout_params"]
        section_name = f"[auth.{provider}]"
    else:
        logout_params = auth_section.get("logout_params")
        section_name = "[auth]"

    if logout_params is None:
        return {}
    if not isinstance(logout_params, Mapping):
        raise _invalid_logout_params_error(section_name, "it is not a table")

    params: dict[str, str] = {}
    for key, value in logout_params.items():
        text = _to_query_text(value)
        if text is None:
            # Name the key but never the value, which could be sensitive.
            raise _invalid_logout_params_error(
                section_name,
                f'the value of "{key}" is not a string, number, or boolean',
            )
        params[key] = text
    return params


def get_tokens_to_store(token_payload: Mapping[str, Any]) -> dict[str, str]:
    """The tokens to try and keep in the auth cookies: the ID token, which
    logout sends as `id_token_hint`, and the access token only when
    `expose_tokens` asks for it."""
    stored_tokens: dict[str, str] = {}

    id_token = token_payload.get("id_token")
    if isinstance(id_token, str):
        stored_tokens["id_token"] = id_token

    if "access" in get_expose_tokens_config():
        access_token = token_payload.get("access_token")
        if isinstance(access_token, str):
            stored_tokens["access_token"] = access_token

    return stored_tokens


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


# Match only plain names instead of calling str.format, so format specs,
# attribute access, and indexing stay literal text.
_LOGOUT_PARAM_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _resolve_logout_param_template(
    value: str, field_values: Mapping[str, Any]
) -> tuple[str, list[str]]:
    """Substitute ``{field}`` placeholders in a logout parameter value.

    Returns the substituted value and the referenced fields that are missing
    (absent, empty, or not a string, number, or boolean). Text that isn't a
    placeholder stays as-is, and substituted text is never expanded again.
    """
    missing_fields: list[str] = []

    def substitute(match: re.Match[str]) -> str:
        field = match.group(1)
        text = _to_query_text(field_values.get(field))
        if not text:
            if field not in missing_fields:
                missing_fields.append(field)
            return ""
        return text

    return _LOGOUT_PARAM_PLACEHOLDER_RE.sub(substitute, value), missing_fields


def build_logout_url(
    end_session_endpoint: str,
    client_id: str,
    post_logout_redirect_uri: str,
    id_token: str | None = None,
    *,
    logout_params: Mapping[str, str] | None = None,
    user_claims: Mapping[str, Any] | None = None,
) -> str:
    """The provider's logout URL: the parameters OIDC wants, then
    `logout_params` over them.

    A value adds or replaces a parameter, with its `{field}` placeholders
    filled from the defaults, then from `user_claims`; an empty string
    removes one, even one of the endpoint's own query; an entry that names a
    missing field is skipped, with a warning."""
    default_params: dict[str, str] = {
        "client_id": client_id,
        "post_logout_redirect_uri": post_logout_redirect_uri,
    }

    if id_token:
        default_params["id_token_hint"] = id_token

    # Resolve templates from the defaults rather than merged_params, so an
    # override can rename a parameter that it also removes. Default values
    # take precedence over same-named claims. Without an ID token,
    # {id_token_hint} counts as missing instead of resolving to a claim.
    field_values: dict[str, Any] = {
        **(user_claims or {}),
        **default_params,
        "id_token_hint": id_token or "",
    }

    # The OIDC spec allows query parameters in end_session_endpoint. Apply the
    # default parameters and configured overrides on top of them.
    parsed = urlparse(end_session_endpoint)
    merged_params = dict(parse_qsl(parsed.query)) | default_params

    for key, raw_value in (logout_params or {}).items():
        if raw_value == "":
            merged_params.pop(key, None)
            continue

        value, missing_fields = _resolve_logout_param_template(raw_value, field_values)
        if missing_fields:
            # Log names only: claim values and tokens must stay out of logs.
            _LOGGER.warning(
                'Skipped logout parameter "%s" because these fields are missing '
                "for the current user: %s. A field is missing when it is absent "
                "or its value is empty, a list, or a dictionary. Check which claims "
                "your identity provider includes in the ID token.",
                key,
                ", ".join(f'"{field}"' for field in missing_fields),
            )
            continue
        merged_params[key] = value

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

    encode: Any = jwt.encode  # Untyped in Authlib.

    header = {"alg": _PROVIDER_TOKEN_ALGORITHM}
    payload = {"provider": provider, "exp": _get_provider_token_expiration_timestamp()}
    provider_token = cast("str | bytes", encode(header, payload, get_signing_secret()))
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

    decode: Any = jwt.decode  # Untyped in Authlib.

    claim_options = {"exp": {"essential": True}, "provider": {"essential": True}}
    try:
        payload = decode(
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


class _PlannedCookie(NamedTuple):
    """A cookie to write, with its ``name=signed_value`` size in the Cookie request header."""

    name: str
    value: str
    size: int


def _plan_cookie(
    create_signed_value_fn: Callable[[str, str], bytes],
    cookie_name: str,
    value: str,
) -> _PlannedCookie:
    """Sign ``value`` to measure the cookie's ``name=signed_value`` size in the Cookie header."""
    size = len(cookie_name) + 1 + len(create_signed_value_fn(cookie_name, value))
    return _PlannedCookie(cookie_name, value, size)


def _cookie_header_size(cookies: list[_PlannedCookie]) -> int:
    """Return the Cookie request-header bytes of these cookies."""
    separators = len(COOKIE_HEADER_SEPARATOR) * (len(cookies) - 1)
    return sum(cookie.size for cookie in cookies) + separators


def _compress_cookie_payload(serialized: str) -> str:
    """Return a ``z:``-prefixed, zlib-compressed base64 form of ``serialized``.

    Compressing before splitting keeps chunks small: itsdangerous compresses
    each signed slice on its own, so slicing raw JSON loses the redundancy
    between slices.
    """
    compressed = zlib.compress(serialized.encode("utf-8"))
    encoded = base64.urlsafe_b64encode(compressed).decode("ascii")
    return f"{_COMPRESSED_COOKIE_PREFIX}{encoded}"


def _decompress_cookie_payload(payload: bytes, cookie_name: str) -> bytes | None:
    """Return the original bytes, or ``None`` if a ``z:`` payload is corrupt.

    Payloads that do not start with ``z:`` are returned unchanged, so
    uncompressed JSON cookies keep working.
    """
    prefix = _COMPRESSED_COOKIE_PREFIX.encode("ascii")
    if not payload.startswith(prefix):
        return payload

    try:
        return zlib.decompress(base64.urlsafe_b64decode(payload[len(prefix) :]))
    except (ValueError, zlib.error):
        _LOGGER.warning("Failed to decompress payload for cookie '%s'", cookie_name)
        return None


def set_cookie_with_chunks(
    set_single_cookie_fn: Callable[[str, str], None],
    create_signed_value_fn: Callable[[str, str], bytes],
    cookie_name: str,
    value: dict[str, Any],
    *,
    cookie_attr_size: int,
    max_header_bytes: int,
) -> int:
    """Writes a signed cookie within `max_header_bytes` of the `Cookie`
    header, and returns the bytes it takes there.

    It is plain JSON when that fits, else compressed (`z:`), in one cookie
    or, past what browsers take, in a `chunks-N` cookie and its
    `{cookie_name}_1` to `{cookie_name}_N`. When it cannot fit, it writes
    nothing and raises StreamlitAuthError."""
    cookies = _plan_cookies(
        create_signed_value_fn,
        cookie_name,
        _json.dumps(value),
        max_cookie_size=MAX_COOKIE_BYTES - cookie_attr_size,
        max_header_bytes=max_header_bytes,
    )
    header_size = _cookie_header_size(cookies)
    if header_size > max_header_bytes:
        raise StreamlitAuthError(
            f"Cookie '{cookie_name}' needs {header_size} bytes of the Cookie "
            f"request header, but only {max(max_header_bytes, 0)} bytes are "
            "available."
        )

    for cookie in cookies:
        set_single_cookie_fn(cookie.name, cookie.value)
    if len(cookies) > 1:
        _LOGGER.debug("Split cookie '%s' into %d chunks", cookie_name, len(cookies) - 1)
    return header_size


def _plan_cookies(
    create_signed_value_fn: Callable[[str, str], bytes],
    cookie_name: str,
    serialized: str,
    *,
    max_cookie_size: int,
    max_header_bytes: int,
) -> list[_PlannedCookie]:
    """Return the first form of ``serialized`` whose cookies each fit ``max_cookie_size``.

    Tries plain JSON, which must also fit ``max_header_bytes``, then one
    compressed cookie, then compressed chunks. The result can exceed
    ``max_header_bytes``; ``set_cookie_with_chunks`` then rejects it.
    """
    plain = _plan_cookie(create_signed_value_fn, cookie_name, serialized)
    # A plain cookie within the browser limit can still exceed a tight header
    # budget that its compressed form fits.
    if plain.size <= min(max_cookie_size, max_header_bytes):
        return [plain]

    _LOGGER.debug(
        "Signed cookie '%s' (%d bytes) exceeds the browser or header limit; "
        "compressing the payload.",
        cookie_name,
        plain.size,
    )
    compressed = _plan_cookie(
        create_signed_value_fn, cookie_name, _compress_cookie_payload(serialized)
    )
    if plain.size <= max_cookie_size and plain.size <= compressed.size:
        # Compression doesn't help, so the caller reports the plain cookie's size.
        return [plain]
    if compressed.size <= max_cookie_size:
        return [compressed]
    if compressed.size > max_header_bytes:
        # Splitting only adds per-cookie overhead, so chunks could not fit either.
        return [compressed]
    return _plan_split_cookies(
        create_signed_value_fn,
        cookie_name,
        compressed.value,
        max_cookie_size=max_cookie_size,
        max_header_bytes=max_header_bytes,
    )


def _plan_split_cookies(
    create_signed_value_fn: Callable[[str, str], bytes],
    cookie_name: str,
    payload: str,
    *,
    max_cookie_size: int,
    max_header_bytes: int,
) -> list[_PlannedCookie]:
    """Split ``payload`` into the fewest chunks whose cookies fit in ``max_cookie_size``.

    Stops at the first split that exceeds ``max_header_bytes``, because more
    chunks only add per-cookie overhead.
    """
    for chunk_count in range(2, len(payload) + 1):
        chunk_len = (len(payload) + chunk_count - 1) // chunk_count
        chunks = [payload[i : i + chunk_len] for i in range(0, len(payload), chunk_len)]
        cookies = [
            _plan_cookie(create_signed_value_fn, cookie_name, f"chunks-{len(chunks)}"),
            *(
                _plan_cookie(create_signed_value_fn, f"{cookie_name}_{index}", chunk)
                for index, chunk in enumerate(chunks, start=1)
            ),
        ]
        if (
            all(cookie.size <= max_cookie_size for cookie in cookies)
            or _cookie_header_size(cookies) > max_header_bytes
        ):
            return cookies

    raise StreamlitAuthError(  # pragma: no cover - defensive
        f"Cookie '{cookie_name}' cannot be split into browser-sized pieces."
    )


_chunks_regex = re.compile(rb"chunks-(\d+)")


def get_cookie_with_chunks(
    get_single_cookie_fn: Callable[[str], bytes | None],
    cookie_name: str,
) -> bytes | None:
    """A cookie, put back together when it was split, and decompressed when
    it was compressed; None when it is missing or damaged."""
    cookie_value = get_single_cookie_fn(cookie_name)
    if cookie_value is None:
        return cookie_value

    match = _chunks_regex.match(cookie_value)
    if match is None:
        return _decompress_cookie_payload(cookie_value, cookie_name)

    # Parse chunk count
    try:
        chunk_count = int(match.group(1))
    except (ValueError, TypeError):  # pragma: no cover - defensive
        _LOGGER.exception("Invalid chunk count for cookie '%s'", cookie_name)
        return None

    # Reconstruct the original value from chunks
    chunks = []

    for i in range(chunk_count):
        chunk_name = f"{cookie_name}_{i + 1}"
        chunk_value = get_single_cookie_fn(chunk_name)
        if chunk_value is None:
            _LOGGER.error("Missing chunk %d for cookie '%s'", i + 1, cookie_name)
            return None
        chunks.append(chunk_value)

    reconstructed_value = b"".join(chunks)
    return _decompress_cookie_payload(reconstructed_value, cookie_name)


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
    # An invalid logout_params table shows at login, not at logout.
    get_logout_params(auth_section, provider)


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
                if _is_managed_sign_in(user_info):
                    user_info = _checked_sign_in(user_info)
                elif user_info:
                    # A login whose tokens do not fit the Cookie header has
                    # no tokens cookie: a "tokens" claim of the identity
                    # must not stand in for it.
                    user_info["tokens"] = {}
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
