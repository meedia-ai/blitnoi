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
"""The runtime behind a gateway, a Blitnoï extension
(docs/specs/gateway_contract.md): the options of `[blitnoi.gateway]`, read
once at startup, and the ready file a supervisor waits for."""

from __future__ import annotations

import contextlib
import datetime
import json as _json
import logging
import os
from pathlib import Path
from typing import Any

from blitnoi import _blitnoi, _config

_LOGGER = logging.getLogger(__name__)

# The contract's version (FR-18).
CONTRACT = 1

# Read once, at startup: whether the server checks assertions, and where
# st.login() and st.logout() send a viewer (FR-9).
CHECKS_IDENTITY = False
REQUIRED = False
LOGIN_URL = ""
LOGOUT_URL = ""


def configure() -> bool:
    """Reads `[blitnoi.gateway]` and configures the gateway the server
    checks assertions with; returns whether the server has a gateway, keys
    or a control token. A configuration it cannot take stops the server
    with a message, as 8518's do (FR-1, FR-6, FR-13)."""
    global CHECKS_IDENTITY, REQUIRED, LOGIN_URL, LOGOUT_URL  # noqa: PLW0603 (read once)

    get = _config.get_option
    key = str(get("blitnoi.gateway.publicKey") or "").strip()
    token = str(get("blitnoi.gateway.controlToken") or "")
    if _config.is_manually_set("blitnoi.gateway.controlToken") and not token:
        raise SystemExit(
            "Error: blitnoi.gateway.controlToken is empty. Set a token, or leave "
            "the option out: the control endpoint then does not exist."
        )
    required = bool(get("blitnoi.gateway.required"))
    if not key:
        if _config.is_manually_set("blitnoi.gateway.required") and required:
            raise SystemExit(
                "Error: blitnoi.gateway.required needs blitnoi.gateway.publicKey."
            )
        for name in ("issuer", "audience", "loginUrl", "logoutUrl"):
            if str(get(f"blitnoi.gateway.{name}") or ""):
                raise SystemExit(
                    f"Error: blitnoi.gateway.{name} needs blitnoi.gateway.publicKey."
                )
    # Without a key, the control endpoint alone: no keys, not no gateway,
    # which only the lack of both is.
    pem = _public_keys(key) if key else ("" if token else None)
    login_url = str(get("blitnoi.gateway.loginUrl") or "")
    try:
        _blitnoi.gateway_configure(
            pem,
            issuer=str(get("blitnoi.gateway.issuer") or ""),
            audience=str(get("blitnoi.gateway.audience") or ""),
            header=str(get("blitnoi.gateway.header") or "X-Blitnoi-Assertion"),
            required=required and bool(key),
            control_token=token or None,
            login_url=login_url or None,
        )
    except ValueError as error:
        raise SystemExit(f"Error: {error}") from None
    CHECKS_IDENTITY = bool(key)
    REQUIRED = required and bool(key)
    LOGIN_URL = login_url if key else ""
    LOGOUT_URL = str(get("blitnoi.gateway.logoutUrl") or "") if key else ""
    if key:
        _LOGGER.info(
            "Requests are checked for the gateway's assertion (issuer %s, audience %s)%s.",
            get("blitnoi.gateway.issuer"),
            get("blitnoi.gateway.audience"),
            ", and refused without one" if required else "",
        )
    return bool(key or token)


def _public_keys(value: str) -> str:
    """The PEM text of `publicKey`: the value itself, or the file it
    names (FR-1)."""
    if value.startswith("-----BEGIN"):
        return value
    path = Path(value).expanduser()
    try:
        return path.read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError) as error:
        raise SystemExit(
            f"Error: blitnoi.gateway.publicKey: cannot read {path}: {error}"
        ) from None


def login_location(next_path: str | None = None) -> str:
    """Where `st.login()` sends the browser behind a gateway (FR-9):
    `loginUrl`, with `next` the page's path below the host and its query
    string, a path the gateway checks before it follows it."""
    from urllib.parse import urlencode  # noqa: PLC0415

    from blitnoi.ext.auth import _here  # noqa: PLC0415 (import cycle)

    target = next_path if next_path is not None else _here()
    separator = "&" if "?" in LOGIN_URL else "?"
    return f"{LOGIN_URL}{separator}{urlencode({'next': target})}"


def header_name() -> str:
    """The header of the assertion, lowercase."""
    return str(
        _config.get_option("blitnoi.gateway.header") or "X-Blitnoi-Assertion"
    ).lower()


def reset_for_tests() -> None:
    """Forgets the gateway: for the tests."""
    global CHECKS_IDENTITY, REQUIRED, LOGIN_URL, LOGOUT_URL  # noqa: PLW0603
    CHECKS_IDENTITY = REQUIRED = False
    LOGIN_URL = LOGOUT_URL = ""
    _blitnoi.gateway_configure(None)


# The ready file (FR-12).


def ready_file(address: str, port: int, base_url_path: str) -> tuple[str, str] | None:
    """The path of `blitnoi.gateway.readyFile` and what the server writes
    there once it listens; `None` without the option."""
    path = str(_config.get_option("blitnoi.gateway.readyFile") or "")
    if not path:
        return None
    import blitnoi  # noqa: PLC0415 (import cycle)

    contents = {
        "contract": CONTRACT,
        "pid": os.getpid(),
        "address": address,
        "port": port,
        "baseUrlPath": base_url_path,
        "version": str(getattr(_blitnoi, "__version__", "")),
        "streamlit_version": blitnoi.__version__,
        "started": datetime.datetime.now(datetime.UTC)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z"),
    }
    return str(Path(path).expanduser()), _json.dumps(contents)


def write_ready_file(ready: tuple[str, str] | None) -> None:
    """Writes the ready file now: for a server Python itself serves, such
    as the uvicorn of an `st.App`."""
    if ready is None:
        return
    path, contents = ready
    try:
        _blitnoi.write_ready_file(path, contents)
    except OSError as error:
        raise SystemExit(f"Error: blitnoi.gateway.readyFile {error}") from None


def remove_ready_file(ready: tuple[str, str] | None) -> None:
    if ready is not None:
        with contextlib.suppress(OSError):
            Path(ready[0]).unlink()


# The paths, below the base, that need no assertion (FR-6).
EXEMPT_PATHS = (
    "/_stcore/health",
    "/_stcore/script-health-check",
    "/healthz",
    "/_stcore/metrics",
)
CONTROL_PREFIX = "/_blitnoi/control/"


def is_exempt(path: str) -> bool:
    """Whether a path of the app needs no assertion: the probes, the
    metrics and the control endpoint, which have tokens of their own."""
    base = (_config.get_option("server.baseUrlPath") or "").strip("/")
    prefix = f"/{base}" if base else ""
    return any(path == prefix + exempt for exempt in EXEMPT_PATHS) or path.startswith(
        prefix + CONTROL_PREFIX
    )


def claims_of(user_info: str, addr: str | None) -> dict[str, Any]:
    """The verified identity of a request, as an `st.App` route sees it in
    `request.scope["blitnoi.gateway"]` (FR-10)."""
    claims: dict[str, Any] = _json.loads(user_info) if user_info else {}
    if addr:
        claims["addr"] = addr
    return claims
