# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Signing in with passwords the app manages, and with a company directory:
a Blitnoï extension (docs/specs/speci_issue_8518.md).

This module is what stands behind the sign-in pages (`_auth_pages`), the
identity of a connection (`_auth`), `bn.ext.auth` and `blitnoi auth`: the
options and their validation, the password policy, invitation and reset
links, throttling, the sign-ins the server can end, the recheck of connected
sessions, the audit log and the metrics. The store is `_auth_store`'s, the
directory `_auth_directory`'s, hashing the Rust crate `blitnoi-auth`'s.

Nothing here is imported, and no file is made, until
`blitnoi.auth.providers` or `blitnoi.auth.required` is set (C-1).
"""

from __future__ import annotations

import builtins
import dataclasses
import hashlib
import importlib
import logging
import math
import os
import re
import secrets
import string
import sys
import threading
import time
import unicodedata
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from blitnoi import _blitnoi, _config, _json
from blitnoi._auth_store import SqlAlchemyStore, SqliteStore, UserStore
from blitnoi.errors import StreamlitAPIException

# One `info` line per event (FR-26). No line ever holds a password, a hash,
# a token, a sign-in's identifier or a cookie.
AUDIT = logging.getLogger("blitnoi.auth")
_LOGGER = logging.getLogger(__name__)

PROVIDERS = ("password", "ldap")
# The key of an identity that names its sign-in, by the SHA-256 of its
# identifier, which `st.user` does not show; as the Rust server's.
SIGN_IN_KEY = "_sign_in"
MAX_USERNAME_CHARS = 128
_MAX_USERNAME_KEY_CHARS = 384
MAX_PASSWORD_CHARS = 128
MAX_PASSWORD_BYTES = 1024
_ROLE = re.compile(r"[A-Za-z0-9._:-]{1,64}")
# The longest a username is refused for.
_MAX_LOCKOUT_SECONDS = 900.0
# A failure counts with those of the day before it.
_FAILURE_WINDOW_SECONDS = 86400.0
_ADDRESS_WINDOW_SECONDS = 60.0
# How long a hash waits for its turn before the attempt gets 503.
HASH_WAIT_SECONDS = 5.0
RETRY_AFTER_BUSY_SECONDS = 2


def _error(message: str, error_id: str) -> StreamlitAPIException:
    return StreamlitAPIException(message, error_id=error_id)


# Usernames and roles.


def normalize_username(username: Any) -> tuple[str, str]:
    """A username as it is compared, after Unicode NFKC normalization and
    case folding, and as it is kept (FR-2)."""
    if not isinstance(username, str):
        raise _error(
            f"Invalid username: expected a string, not {type(username).__name__}.",
            "auth-username-invalid",
        )
    shown = unicodedata.normalize("NFKC", username).strip()
    if not 1 <= len(shown) <= MAX_USERNAME_CHARS or any(
        unicodedata.category(char).startswith("C") for char in shown
    ):
        raise _error(
            f"Invalid username: a username is 1 to {MAX_USERNAME_CHARS} characters, "
            "with no control character.",
            "auth-username-invalid",
        )
    key = unicodedata.normalize("NFKC", shown.casefold())
    # Case folding and normalization lengthen some characters: the key must
    # still fit the store's column.
    if len(key) > _MAX_USERNAME_KEY_CHARS:
        raise _error(
            f"Invalid username: a username is 1 to {MAX_USERNAME_CHARS} characters, "
            "with no control character.",
            "auth-username-invalid",
        )
    return key, shown


def check_roles(roles: Any) -> list[str]:
    """Roles, sorted, each a string of 1 to 64 characters among letters,
    digits, `-`, `_`, `.` and `:` (FR-22)."""
    if isinstance(roles, str):
        roles = [roles]
    checked = set()
    for role in roles or ():
        if not isinstance(role, str) or not _ROLE.fullmatch(role):
            raise _error(
                f'Invalid role: "{role}". A role is 1 to 64 characters among '
                "letters, digits, -, _, . and :.",
                "auth-role-invalid",
            )
        checked.add(role)
    return sorted(checked)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# Options.


def _list_option(name: str) -> list[str]:
    value = _config.get_option(name)
    if isinstance(value, str):
        return [part for part in re.split(r"[\s,]+", value) if part]
    return [str(item) for item in value or ()]


def _dict_option(name: str) -> dict[str, str]:
    value = _config.get_option(name)
    if isinstance(value, str):
        # From a flag or the environment: a JSON object.
        try:
            value = _json.loads(value) if value.strip() else {}
        except _json.JSONDecodeError:
            value = None
    if not isinstance(value, dict):
        raise _error(f"{name} must be a table.", "auth-option-invalid")
    return {str(key): str(item) for key, item in value.items()}


def providers() -> list[str]:
    """`blitnoi.auth.providers` (FR-1)."""
    return _list_option("blitnoi.auth.providers")


def required() -> bool:
    """`blitnoi.auth.required`, the gate (FR-24)."""
    return bool(_config.get_option("blitnoi.auth.required"))


def in_use() -> bool:
    """Whether a provider or the gate is in use: all of this is inert
    otherwise (C-1)."""
    return bool(providers()) or required()


def admin_roles() -> list[str]:
    return _list_option("blitnoi.auth.adminRoles")


# Streamlit's signed cookies are read until they are 31 days old.
_MAX_SESSION_TTL_SECONDS = 31 * 86400.0


def session_ttl() -> float:
    """`blitnoi.auth.sessionTtl`, no longer than the cookie is read."""
    chosen = float(_config.get_option("blitnoi.auth.sessionTtl"))
    return min(max(chosen, 60.0), _MAX_SESSION_TTL_SECONDS)


def _xsrf_enabled() -> bool:
    from blitnoi import _secrets  # noqa: PLC0415

    if _config.get_option("server.enableXsrfProtection"):
        return True
    return (
        _secrets.secrets_singleton.load_if_toml_exists()
        and _secrets.secrets_singleton.get("auth", None) is not None
    )


def validate() -> None:
    """Checks the options (FR-28): invalid configuration stops the server
    at startup, with the message a script would get."""
    from blitnoi import _auth_directory  # noqa: PLC0415

    chosen = providers()
    for provider in chosen:
        if provider not in PROVIDERS:
            raise _error(
                f'Invalid value in blitnoi.auth.providers: "{provider}". '
                'Expected "password" or "ldap".',
                "auth-provider-invalid",
            )
    if required() and not _xsrf_enabled():
        raise _error(
            "blitnoi.auth.required needs server.enableXsrfProtection.",
            "auth-required-needs-xsrf",
        )
    check_roles(admin_roles())
    for option, minimum in (
        ("blitnoi.users.minLength", 8),
        ("blitnoi.users.hashMemory", 8192),
        ("blitnoi.users.hashTime", 1),
        ("blitnoi.users.maxConcurrentHashes", 1),
    ):
        if int(_config.get_option(option)) < minimum:
            raise _error(f"{option} must be at least {minimum}.", "auth-policy-invalid")
    try:
        recheck = float(_config.get_option("blitnoi.auth.recheckInterval"))
    except (TypeError, ValueError):
        recheck = math.nan
    # `not x > 0` rejects NaN, which `x <= 0` would let through.
    # pylint: disable-next=unnecessary-negation
    if not recheck > 0:
        raise _error(
            "blitnoi.auth.recheckInterval must be a number of seconds above 0.",
            "auth-policy-invalid",
        )
    if chosen:
        try:
            import itsdangerous  # noqa: F401, PLC0415
        except ImportError:
            raise _error(
                "blitnoi.auth.providers needs the auth extra: install blitnoi[auth].",
                "auth-extra-missing",
            ) from None
    if "ldap" in chosen:
        _auth_directory.validate()


# The store.

_lock = threading.RLock()
_store: UserStore | None = None
_script_path: str | None = None


def _load_custom_store(path: str) -> UserStore:
    module_name, _, name = path.partition(":")
    if _script_path is not None:
        folder = os.path.dirname(os.path.abspath(_script_path))
        if folder not in sys.path:
            sys.path.insert(0, folder)
    if not path:
        raise _error(
            'blitnoi.users.backend is "custom" but blitnoi.users.store is not set.',
            "auth-store-missing",
        )
    if not module_name or not name:
        raise _error(
            f'Cannot load blitnoi.users.store "{path}": '
            'expected "package.module:factory".',
            "auth-store-invalid",
        )
    try:
        store = getattr(importlib.import_module(module_name), name)()
    except Exception as error:
        raise _error(
            f'Cannot load blitnoi.users.store "{path}": {error}.',
            "auth-store-invalid",
        ) from error
    if not isinstance(store, UserStore):
        raise _error(
            f'blitnoi.users.store "{path}" must return a bn.ext.auth.UserStore, '
            f"not {type(store).__name__}.",
            "auth-store-invalid",
        )
    return store


def _open_store() -> UserStore:
    backend = str(_config.get_option("blitnoi.users.backend") or "sqlite")
    url = str(_config.get_option("blitnoi.users.url") or "")
    if backend == "sqlite":
        if url:
            path = Path(url.removeprefix("sqlite:///")).expanduser()
        else:
            folder = Path(_script_path).resolve().parent if _script_path else Path.cwd()
            path = folder / ".blitnoi" / "users.db"
        return SqliteStore(path)
    if backend == "sql":
        try:
            import sqlalchemy  # noqa: F401, PLC0415
        except ImportError:
            url = ""
        if not url:
            raise _error(
                'blitnoi.users.backend is "sql": install blitnoi[sql] and set '
                "blitnoi.users.url.",
                "auth-store-sql",
            )
        return SqlAlchemyStore(url)
    if backend == "custom":
        return _load_custom_store(str(_config.get_option("blitnoi.users.store") or ""))
    raise _error(
        f'Invalid value in blitnoi.users.backend: "{backend}". Expected "sqlite", '
        '"sql" or "custom".',
        "auth-store-backend",
    )


def store() -> UserStore:
    """The user store the configuration names, opened once."""
    global _store  # noqa: PLW0603
    with _lock:
        if _store is None:
            _store = _open_store()
        return _store


def use_store(replacement: UserStore | None) -> UserStore | None:
    """Puts a store in place of the configured one, as `AppTest` and tests
    do; the store it replaces."""
    global _store
    with _lock:
        previous, _store = _store, replacement
        return previous


def configure(script_path: str | None, *, serving: bool = False) -> None:
    """Checks the options and opens the store, once, at startup. A server
    also starts the recheck of its sessions' sign-ins."""
    global _script_path  # noqa: PLW0603
    _script_path = script_path
    if not in_use():
        return
    validate()
    _blitnoi.auth_set_max_hashes(
        int(_config.get_option("blitnoi.users.maxConcurrentHashes"))
    )
    if not providers():
        return
    opened = store()
    if serving:
        _show_audit_log()
    AUDIT.info("event=store-opened detail=%s", opened.location())
    if serving:
        if required() and not any(account["enabled"] for account in opened.list()):
            _LOGGER.warning(
                "blitnoi.auth.required is set and no account is enabled. Make the "
                "first administrator with: blitnoi auth user add <name> --role %s",
                (admin_roles() or ["admin"])[0],
            )
        _start_recheck()


def _show_audit_log() -> None:
    """Writes the audit log to the server's standard error, at `info`, with
    `logger.messageFormat`, unless the operator set logging up: a handler
    on this logger, on `blitnoi`'s or on the root's is theirs to keep."""
    configured = (AUDIT, logging.getLogger("blitnoi"), logging.getLogger())
    if any(logger.handlers for logger in configured):
        return
    handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter(
            str(_config.get_option("logger.messageFormat") or "%(asctime)s %(message)s")
        )
    )
    AUDIT.addHandler(handler)
    AUDIT.setLevel(logging.INFO)
    AUDIT.propagate = False


# The password policy (FR-11), as NIST SP 800-63B has it.


def normalize_password(password: str) -> str:
    return unicodedata.normalize("NFKC", password)


_common_passwords: frozenset[str] | None = None


def _is_common(password: str) -> bool:
    global _common_passwords  # noqa: PLW0603
    if _common_passwords is None:
        path = Path(__file__).with_name("_common_passwords.txt")
        _common_passwords = frozenset(
            line.strip().casefold()
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")
        )
    folded = password.casefold()
    if folded in _common_passwords:
        return True
    # One character repeated, and runs of the keyboard or of the alphabet.
    if len(set(folded)) == 1:
        return True
    return any(
        folded in (run * 8)[: len(folded) + len(run)]
        for run in (
            string.digits,
            "1234567890",
            string.ascii_lowercase,
            "qwertyuiop",
        )
    )


def password_problem(password: str, account: dict[str, Any] | None) -> str | None:
    """Which rule `password` fails, as a message key of the sign-in pages;
    None when it passes."""
    normalized = normalize_password(password)
    minimum = int(_config.get_option("blitnoi.users.minLength"))
    if len(normalized) < minimum:
        return "password-too-short"
    if (
        len(normalized) > MAX_PASSWORD_CHARS
        or len(normalized.encode()) > MAX_PASSWORD_BYTES
    ):
        return "password-too-long"
    folded = normalized.casefold()
    own = [str(_config.get_option("blitnoi.auth.title") or "")]
    if account:
        own += [account.get("username") or "", account.get("email") or ""]
    if any(folded == text.casefold() for text in own if text):
        return "password-is-own"
    if _config.get_option("blitnoi.users.denyCommon") and _is_common(normalized):
        return "password-common"
    return None


# Hashing (FR-10), in Rust, outside the interpreter lock.


class Busy(Exception):
    """Too many hashes ran for as long as this one could wait."""


class Throttled(Exception):
    """Throttling refuses the attempt (FR-21), for `retry_after` seconds."""

    def __init__(self, retry_after: int) -> None:
        super().__init__(retry_after)
        self.retry_after = retry_after


def _hash_parameters() -> tuple[int, int]:
    return (
        int(_config.get_option("blitnoi.users.hashMemory")),
        int(_config.get_option("blitnoi.users.hashTime")),
    )


def hash_password(password: str) -> str:
    memory, passes = _hash_parameters()
    try:
        return _blitnoi.auth_hash_password(
            normalize_password(password), memory, passes, HASH_WAIT_SECONDS
        )
    except TimeoutError:
        raise Busy from None


_dummy_hash: tuple[tuple[int, int], str] | None = None


def _fixed_hash() -> str:
    """A hash no password matches, made once with today's parameters: what
    an unknown username is verified against, so that time tells nothing."""
    global _dummy_hash  # noqa: PLW0603
    parameters = _hash_parameters()
    if _dummy_hash is None or _dummy_hash[0] != parameters:
        _dummy_hash = (parameters, hash_password(secrets.token_urlsafe(32)))
    return _dummy_hash[1]


def _verify(password: str, stored: str | None) -> tuple[bool, bool]:
    """Whether `password` is the one of `stored`, and whether the hash is
    to be remade. Without a hash, the cost of a verification all the same."""
    memory, passes = _hash_parameters()
    normalized = normalize_password(password)
    try:
        if not stored:
            _blitnoi.auth_verify_password(
                normalized, _fixed_hash(), memory, passes, HASH_WAIT_SECONDS
            )
            return False, False
        matched, rehash = _blitnoi.auth_verify_password(
            normalized, stored, memory, passes, HASH_WAIT_SECONDS
        )
        if not matched and stored.startswith("$2") and normalized != password:
            # An imported bcrypt hash was made of the password as typed.
            matched, rehash = _blitnoi.auth_verify_password(
                password, stored, memory, passes, HASH_WAIT_SECONDS
            )
    except TimeoutError:
        raise Busy from None
    return matched, rehash


# The audit log and the metrics (FR-26).

_counts_lock = threading.Lock()
_sign_in_counts: dict[tuple[str, str], int] = {}
_throttled = 0
_ldap_seconds = 0.0


def _count_sign_in(provider: str, result: str) -> None:
    with _counts_lock:
        _sign_in_counts[provider, result] = (
            _sign_in_counts.get((provider, result), 0) + 1
        )


def add_ldap_seconds(seconds: float) -> None:
    global _ldap_seconds  # noqa: PLW0603
    with _counts_lock:
        _ldap_seconds += seconds


def stats() -> tuple[list[tuple[str, str, int]], int, int, float] | None:
    """What `/_stcore/metrics` shows: sign-ins by provider and result, the
    attempts throttling refused, the sign-ins that have not ended, and the
    seconds spent asking the directory."""
    if not in_use():
        return None
    active = 0
    if providers():
        try:
            active = store().count_sign_ins(time.time())
        except Exception:  # noqa: BLE001 (a store that cannot be reached)
            active = 0
    with _counts_lock:
        counts = sorted(
            (provider, result, count)
            for (provider, result), count in _sign_in_counts.items()
        )
        return counts, _throttled, active, _ldap_seconds


def _printable(text: str) -> str:
    return "".join(char if char.isprintable() and char != " " else "_" for char in text)


def audit(
    event: str,
    *,
    username: str = "",
    known: bool = True,
    provider: str = "",
    address: str = "",
    by: str = "",
    detail: str = "",
) -> None:
    """One line of the audit log. **A username that matches no account is
    logged as the first 8 hexadecimal digits of its SHA-256**: people type
    passwords into username fields."""
    shown = _printable(username) if known else f"#{_sha256(username)[:8]}"
    parts = [f"event={event}"]
    for name, value in (
        ("provider", provider),
        ("username", shown if username else ""),
        ("address", _printable(address)),
        ("by", _printable(by)),
        ("detail", detail),
    ):
        if value:
            parts.append(f"{name}={value}")
    AUDIT.info(" ".join(parts))


# Signing in (FR-8).


@dataclasses.dataclass(frozen=True)
class SignInResult:
    """What an attempt gave: "ok", with the sign-in's identifier and the
    account, "failed", "throttled" or "busy", with the seconds to wait, or
    "unavailable"."""

    status: str
    sid: str = ""
    account: dict[str, Any] | None = None
    retry_after: int = 0


def _now() -> float:
    return time.time()


# The attempts at each account this process is checking. They count
# against `maxAttempts` before their failures do: otherwise every attempt
# sent at once would pass the lockout, which only the first failures set.
_checking: dict[str, int] = {}
# Held while an attempt reads its account's failures and is counted as
# checked, and while one leaves `_checking`.
_checking_lock = threading.Lock()


def _throttle_wait(key: str, address: str, now: float) -> int:
    """The seconds the attempt must wait, 0 when it may go on (FR-21). The
    attempt counts for its address; one that may go on counts as being
    checked until `_checked` is called."""
    global _throttled  # noqa: PLW0603
    users = store()
    wait = 0.0
    if address:
        per_minute = int(_config.get_option("blitnoi.auth.maxAttemptsPerAddress"))
        subject = f"address:{address}"
        if users.hit(subject, now, _ADDRESS_WINDOW_SECONDS) > per_minute:
            window = users.get_counter(subject) or {}
            started = float(window.get("window_start") or now)
            wait = max(wait, started + _ADDRESS_WINDOW_SECONDS - now, 1.0)
    wait = max(wait, _start_checking(key, now, waits=wait > 0))
    if wait > 0:
        with _counts_lock:
            _throttled += 1
    return int(wait) + (wait > int(wait)) if wait > 0 else 0


def _start_checking(key: str, now: float, *, waits: bool) -> float:
    """The seconds the account makes an attempt wait, 0 when it may be
    checked now, and is then counted as checked, unless it `waits` already.
    As many attempts are checked at once as the failures left before the
    lock, and one at a time past it."""
    allowed = int(_config.get_option("blitnoi.auth.maxAttempts"))
    # The failures are read with the lock an attempt leaves `_checking`
    # with, after it counted its own: read before, they could be those of
    # before a failure whose attempt is no longer counted as checked, and
    # one attempt more than the account allows would go on.
    with _checking_lock:
        counter = store().get_counter(f"user:{key}")
        if counter and float(counter["locked_until"]) > now:
            return float(counter["locked_until"]) - now
        if waits:
            return 0.0
        failures = 0
        if counter and float(counter["window_start"]) > now - _FAILURE_WINDOW_SECONDS:
            failures = int(counter["hits"])
        checking = _checking.get(key, 0)
        if checking >= max(allowed - failures, 1):
            # The attempts being checked use up what is left before the
            # lock: this one tries again once they are done.
            return 1.0
        _checking[key] = checking + 1
    return 0.0


def _checked(key: str) -> None:
    """The attempt `_throttle_wait` let go on was checked, and its failure
    counted if it failed."""
    with _checking_lock:
        checking = _checking.pop(key, 0) - 1
        if checking > 0:
            _checking[key] = checking


def _count_failure(key: str, now: float) -> None:
    users = store()
    subject = f"user:{key}"
    failures = users.hit(subject, now, _FAILURE_WINDOW_SECONDS)
    allowed = int(_config.get_option("blitnoi.auth.maxAttempts"))
    if failures >= allowed:
        first = float(_config.get_option("blitnoi.auth.lockoutTime"))
        length = min(first * 2 ** min(failures - allowed, 16), _MAX_LOCKOUT_SECONDS)
        users.lock(subject, now + length)


def _new_account(key: str, username: str, provider: str, now: float) -> dict[str, Any]:
    return {
        "username_key": key,
        "id": str(uuid.uuid4()),
        "username": username,
        "provider": provider,
        "password_hash": None,
        "name": None,
        "email": None,
        "local_roles": [],
        "mapped_roles": [],
        "attributes": {},
        "enabled": True,
        "must_change": False,
        "dn": None,
        "created_at": now,
        "last_login_at": None,
        "password_changed_at": None,
        "refreshed_at": None,
    }


def _check_directory(
    key: str, username: str, password: str, account: dict[str, Any] | None, now: float
) -> tuple[str, dict[str, Any] | None]:
    """Asks the directory: "ok" with the account, made or brought up to
    date, "failed" or "unavailable"."""
    from blitnoi import _auth_directory  # noqa: PLC0415

    status, entry = _auth_directory.authenticate(username, password)
    if status != "ok" or entry is None:
        return status, None
    if account is not None and not account["enabled"]:
        return "failed", None
    changes = _auth_directory.account_changes(entry, now)
    users = store()
    if account is None:
        account = {**_new_account(key, username, "ldap", now), **changes}
        if not users.insert(account):
            # Another replica made it meanwhile.
            users.update(key, changes)
        audit("account-created", username=username, provider="ldap")
    else:
        users.update(key, changes)
    return "ok", users.get(key)


def sign_in(
    username: str, password: str, address: str, user_agent: str
) -> SignInResult:
    """Checks a username and a password, and records a sign-in (FR-8). A
    store that cannot be reached fails the attempt as "unavailable"
    (FR-25)."""
    try:
        key, shown = normalize_username(username)
    except StreamlitAPIException:
        key, shown = "", ""
    if (
        not key
        or not password
        or len(password) > MAX_PASSWORD_CHARS
        or len(password.encode("utf-8", "surrogatepass")) > MAX_PASSWORD_BYTES
    ):
        # Fails without any check: an empty password never reaches the
        # directory, which may answer such a bind with success.
        audit("sign-in-failed", username=username, known=False, address=address)
        _count_sign_in("none", "failed")
        return SignInResult("failed")
    try:
        return _attempt_sign_in(key, shown, password, address, user_agent)
    except (StreamlitAPIException, Busy):
        raise
    except Exception:
        _LOGGER.exception("The user store cannot be reached")
        _count_sign_in("none", "unavailable")
        return SignInResult("unavailable")


def _attempt_sign_in(
    key: str, shown: str, password: str, address: str, user_agent: str
) -> SignInResult:
    now = _now()
    users = store()
    account = users.get(key)
    known = account is not None
    chosen = providers()
    provider = (
        account["provider"] if account else ("ldap" if "ldap" in chosen else "none")
    )

    def report(event: str, result: str) -> None:
        audit(event, username=shown, known=known, provider=provider, address=address)
        _count_sign_in(provider, result)

    # Throttling comes before any check: a refused attempt never reaches
    # the directory (FR-21).
    wait = _throttle_wait(key, address, now)
    if wait:
        audit("sign-in-throttled", username=shown, known=known, address=address)
        return SignInResult("throttled", retry_after=wait)
    # The hash the password was checked against: a sign-in stands only
    # while the account still has it.
    checked: str | None = None
    try:
        try:
            # Every attempt costs a verification, whoever it names.
            local = account if account and account["provider"] == "password" else None
            matched, rehash = _verify(
                password, local["password_hash"] if local else None
            )
            status = "failed"
            if local is not None:
                if matched and local["enabled"] and "password" in chosen:
                    status = "ok"
                    checked = local["password_hash"]
                    if rehash:
                        # Only over the hash checked: a password set
                        # meanwhile stays.
                        remade = hash_password(password)
                        if users.replace_password_hash(key, checked, remade):
                            checked = remade
            elif "ldap" in chosen:
                status, account = _check_directory(key, shown, password, account, now)
        except Busy:
            return SignInResult("busy", retry_after=RETRY_AFTER_BUSY_SECONDS)
        failed = status != "unavailable" and (status != "ok" or account is None)
        if failed:
            _count_failure(key, now)
    finally:
        _checked(key)
    if status == "unavailable":
        report("sign-in-unavailable", "unavailable")
        return SignInResult("unavailable")
    if failed:
        report("sign-in-failed", "failed")
        return SignInResult("failed")
    sid = secrets.token_urlsafe(32)
    users.add_sign_in(_sha256(sid), key, now, now + session_ttl(), address, user_agent)
    if checked is not None:
        # A password set while this one was checked: `set_password` writes
        # the hash, then ends the sign-ins. This one began before the end,
        # and has ended, or after the write, and is seen here.
        current = users.get(key)
        if current is None or current["password_hash"] != checked:
            users.end_sign_in(_sha256(sid))
            report("sign-in-failed", "failed")
            return SignInResult("failed")
    users.clear_counter(f"user:{key}")
    users.update(key, {"last_login_at": now})
    known = True
    report("sign-in", "ok")
    return SignInResult("ok", sid=sid, account=users.get(key))


def cookie_payload(account: dict[str, Any], sid: str, origin: str) -> dict[str, Any]:
    """The cookie's payload, small and fixed (FR-3): no name, e-mail
    address, role or group."""
    now = int(_now())
    return {
        "is_logged_in": True,
        "provider": account["provider"],
        "sub": account["dn"] if account["provider"] == "ldap" else account["id"],
        "preferred_username": account["username"],
        "sid": sid,
        "iat": now,
        "exp": now + int(session_ttl()),
        "origin": origin,
    }


def is_local_identity(payload: dict[str, Any]) -> bool:
    """Whether a cookie's payload is one of this module's sign-ins."""
    return payload.get("provider") in PROVIDERS and isinstance(payload.get("sid"), str)


def roles_of(account: dict[str, Any]) -> list[str]:
    return sorted({*account["local_roles"], *account["mapped_roles"]})


# The keys of `st.user` that are the sign-in's own: no attribute of the
# directory stands for them.
RESERVED_USER_KEYS = frozenset(
    {
        "is_logged_in",
        "provider",
        "sub",
        "preferred_username",
        "roles",
        "tokens",
        "origin",
        "sid",
        "iat",
        "exp",
        SIGN_IN_KEY,
    }
)


def user_info_of(account: dict[str, Any], sid_hash: str) -> dict[str, Any]:
    """What `st.user` shows of an account (FR-4), with the other keys
    `blitnoi.ldap.attributes` maps (FR-16), and the key that names its
    sign-in, which `st.user` leaves out."""
    return {
        **{
            key: value
            for key, value in (account.get("attributes") or {}).items()
            if key not in RESERVED_USER_KEYS
        },
        "is_logged_in": True,
        "provider": account["provider"],
        "sub": account["dn"] if account["provider"] == "ldap" else account["id"],
        "preferred_username": account["username"],
        "name": account["name"],
        "email": account["email"],
        "roles": roles_of(account),
        SIGN_IN_KEY: sid_hash,
    }


def account_of_sign_in(
    payload: dict[str, Any], *, refresh: bool = True
) -> tuple[dict[str, Any], str] | None:
    """The account a cookie's sign-in names, and the sign-in's hash; None
    when the sign-in ended, or the account is gone or disabled (FR-20)."""
    if not in_use() or not is_local_identity(payload):
        return None
    sid_hash = _sha256(payload["sid"])
    users = store()
    now = _now()
    row = users.get_sign_in(sid_hash)
    if row is None or float(row["expires_at"]) <= now:
        return None
    account = users.get(row["username_key"])
    if account is None or not account["enabled"]:
        return None
    if account["provider"] != payload.get("provider"):
        return None
    if refresh and account["provider"] == "ldap":
        account = _refresh_directory_account(account, now)
        if account is None:
            return None
    return account, sid_hash


def identity(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Who a cookie's sign-in makes the viewer, or None: for a new
    connection, and for the gate. An account that must change its password
    is no one until it has (FR-12)."""
    try:
        found = account_of_sign_in(payload)
    except Exception:
        _LOGGER.exception("The user store cannot be reached")
        return None
    if found is None or found[0]["must_change"]:
        return None
    return user_info_of(*found)


def _refresh_directory_account(
    account: dict[str, Any], now: float
) -> dict[str, Any] | None:
    """Looks a signed-in directory viewer up again, at most every
    `blitnoi.ldap.refreshInterval` (FR-17). None when their entry is gone,
    disabled or out of `requiredGroup`: their sign-ins end."""
    from blitnoi import _auth_directory  # noqa: PLC0415

    interval = float(_config.get_option("blitnoi.ldap.refreshInterval"))
    if "ldap" not in providers() or not _auth_directory.can_look_up():
        return account
    if now - float(account["refreshed_at"] or 0) < interval:
        return account
    status, entry = _auth_directory.lookup(account["username"])
    key = account["username_key"]
    users = store()
    if status == "unavailable":
        return account
    if status != "ok" or entry is None:
        ended = users.end_sign_ins(key)
        audit(
            "sign-ins-ended",
            username=account["username"],
            provider="ldap",
            detail=f"directory count={ended}",
        )
        return None
    users.update(key, _auth_directory.account_changes(entry, now))
    return users.get(key)


def end_sign_in(payload: dict[str, Any], address: str = "") -> None:
    """Ends the sign-in a cookie names, as `/auth/logout` does."""
    if not is_local_identity(payload) or not providers():
        return
    if store().end_sign_in(_sha256(payload["sid"])):
        audit(
            "sign-out",
            username=str(payload.get("preferred_username") or ""),
            provider=str(payload.get("provider")),
            address=address,
        )
    changed()


# The recheck of connected sessions (FR-20).

_recheck_thread: threading.Thread | None = None
_recheck_wake = threading.Event()
# One recheck at a time: the timer's, and those a change asks for at once.
_recheck_lock = threading.Lock()


def _login_url() -> str:
    from blitnoi._user import make_url_path  # noqa: PLC0415

    base = _config.get_option("server.baseUrlPath") or ""
    return make_url_path(base, "/_blitnoi/auth/login")


def recheck() -> None:
    """Checks the sign-in of every connected session, in bounded queries: a
    session whose sign-in ended is closed, and its browser sent to the
    sign-in page, or, without the gate, run again as an anonymous viewer; a
    session whose name or roles changed gets its new `st.user`, and one
    rerun."""
    with _recheck_lock:
        _recheck_sessions()


def _recheck_sessions() -> None:
    sessions = []
    for session_id, text in _blitnoi.auth_viewer_sessions():
        try:
            info = _json.loads(text) if text else {}
        except _json.JSONDecodeError:
            continue
        if isinstance(info, dict) and info.get(SIGN_IN_KEY):
            sessions.append((session_id, info))
    if not sessions:
        return
    users = store()
    now = _now()
    live = users.live_sign_ins([info[SIGN_IN_KEY] for _, info in sessions], now)
    accounts: dict[str, dict[str, Any] | None] = {}
    for session_id, info in sessions:
        key = live.get(info[SIGN_IN_KEY])
        if key is not None and key not in accounts:
            account = users.get(key)
            if account is not None and account["provider"] == "ldap":
                account = _refresh_directory_account(account, now)
            accounts[key] = account
        account = accounts.get(key) if key is not None else None
        if account is None or not account["enabled"] or account["must_change"]:
            if required():
                _blitnoi.auth_close_session(session_id, _login_url())
            else:
                _blitnoi.auth_set_viewer(session_id, "{}")
            continue
        fresh = user_info_of(account, info[SIGN_IN_KEY])
        if fresh != info:
            _blitnoi.auth_set_viewer(session_id, _json.dumps(fresh))


def changed() -> None:
    """An account or a sign-in changed in this process: its sessions are
    checked at once, and the gate forgets what it remembers."""
    try:
        _blitnoi.auth_forget_identities()
        recheck()
    except Exception:
        _LOGGER.exception("Error checking the sign-ins of connected sessions")


def _recheck_interval() -> float:
    """How long the loop waits between checks: at least a second, and the
    default when the option was set to something that is not a number (the
    loop must never end on it)."""
    try:
        return max(float(_config.get_option("blitnoi.auth.recheckInterval")), 1.0)
    except (TypeError, ValueError):
        return 300.0


def _recheck_loop() -> None:
    while True:
        _recheck_wake.wait(_recheck_interval())
        _recheck_wake.clear()
        try:
            recheck()
            store().purge(_now())
        except Exception:
            # Sessions already connected go on until a recheck finds the
            # store again (FR-25).
            _LOGGER.exception("Error checking the sign-ins of connected sessions")


def _start_recheck() -> None:
    global _recheck_thread  # noqa: PLW0603
    with _lock:
        if _recheck_thread is None:
            _recheck_thread = threading.Thread(
                target=_recheck_loop, name="blitnoi-auth-recheck", daemon=True
            )
            _recheck_thread.start()


# Passwords and links (FR-12, FR-13).


def _local_account(key: str, username: str) -> dict[str, Any]:
    account = store().get(key)
    if account is None:
        raise _error(f'There is no account "{username}".', "auth-user-unknown")
    if account["provider"] != "password":
        raise _error(
            f'"{account["username"]}" signs in with the directory, which holds '
            "its password.",
            "auth-not-local",
        )
    return account


def set_password(
    key: str,
    password: str,
    *,
    keep: str | None = None,
    must_change: bool = False,
    event: str = "password-changed",
    address: str = "",
) -> None:
    """Gives a local account a password that passed the policy, ends its
    sign-ins but `keep`, and unlocks it."""
    _save_password(
        key,
        hash_password(password),
        keep=keep,
        must_change=must_change,
        event=event,
        address=address,
    )


def _save_password(
    key: str,
    password_hash: str,
    *,
    keep: str | None = None,
    must_change: bool = False,
    event: str = "password-changed",
    address: str = "",
) -> None:
    """As `set_password`, with the hash made already."""
    users = store()
    now = _now()
    account = users.get(key)
    if account is None:
        return
    users.update(
        key,
        {
            "password_hash": password_hash,
            "password_changed_at": now,
            "must_change": must_change,
        },
    )
    _password_saved(account, keep=keep, event=event, address=address)


def _password_saved(
    account: dict[str, Any], *, keep: str | None, event: str, address: str
) -> None:
    """After a password is written: its account's sign-ins but `keep` end,
    and it is unlocked."""
    users = store()
    key = account["username_key"]
    users.end_sign_ins(key, keep=keep)
    users.clear_counter(f"user:{key}")
    audit(event, username=account["username"], provider="password", address=address)
    changed()


def change_password(
    payload: dict[str, Any], current: str, new: str, address: str
) -> str | None:
    """A signed-in local viewer changes their password (FR-12): the key of
    the message that says what failed, or None. The account's other
    sign-ins end, and this one is kept. Guesses at the current password are
    throttled as sign-ins are: raises `Throttled`."""
    found = account_of_sign_in(payload, refresh=False)
    if found is None:
        return "signed-out"
    account, sid_hash = found
    if account["provider"] != "password":
        return "not-local"
    key = account["username_key"]
    wait = _throttle_wait(key, address, _now())
    if wait:
        raise Throttled(wait)
    try:
        matched, _ = _verify(current, account["password_hash"])
        if not matched:
            _count_failure(key, _now())
    finally:
        _checked(key)
    if not matched:
        audit(
            "password-change-failed",
            username=account["username"],
            provider="password",
            address=address,
        )
        return "current-password-wrong"
    problem = password_problem(new, account)
    if problem:
        return problem
    # Only over the hash checked: a password an administrator set meanwhile
    # stays, and this viewer's sign-in has ended with it.
    users = store()
    checked = account["password_hash"]
    saved = hash_password(new)
    if not users.replace_password_hash(
        key, checked, saved, {"password_changed_at": _now(), "must_change": False}
    ):
        return "signed-out"
    # A sign-in ended, or an account disabled, while the password was
    # checked: the change is undone. One ended after this look comes after
    # the change, as if it had been made first.
    latest = users.get(key)
    if users.get_sign_in(sid_hash) is None or latest is None or not latest["enabled"]:
        users.replace_password_hash(
            key,
            saved,
            checked,
            {
                "password_changed_at": account["password_changed_at"],
                "must_change": account["must_change"],
            },
        )
        return "signed-out"
    _password_saved(account, keep=sid_hash, event="password-changed", address=address)
    return None


def _app_url() -> str:
    """Where the app is, for a link: the origin of the page that asks, else
    what the configuration says."""
    from blitnoi._state import current  # noqa: PLC0415

    base = (_config.get_option("server.baseUrlPath") or "").strip("/")
    suffix = f"/{base}" if base else ""
    context = current()
    if context is not None:
        for name, value in context.client_headers:
            if name.lower() == "origin" and value.startswith(("http://", "https://")):
                return value.rstrip("/") + suffix
    scheme = "https" if _config.get_option("server.sslCertFile") else "http"
    address = _config.get_option("browser.serverAddress") or "localhost"
    port = _config.get_option("browser.serverPort") or _config.get_option("server.port")
    return f"{scheme}://{address}:{port}{suffix}"


def make_link(key: str, kind: str, base_url: str | None = None) -> str:
    """An invitation or a reset link (FR-13): a URL whose token is 256
    random bits, of which the store keeps the SHA-256 only. Making one
    cancels the account's older ones."""
    option = "blitnoi.users.inviteTtl" if kind == "invite" else "blitnoi.users.resetTtl"
    token = secrets.token_urlsafe(32)
    store().add_link(
        _sha256(token), key, kind, _now() + float(_config.get_option(option))
    )
    return f"{(base_url or _app_url()).rstrip('/')}/_blitnoi/auth/reset?token={token}"


def link_account(token: str) -> dict[str, Any] | None:
    """The account a link's token lets choose a password, while it works."""
    if not token or len(token) > 128:
        return None
    link = store().peek_link(_sha256(token), _now())
    return store().get(link["username_key"]) if link else None


def use_link(token: str, password: str, address: str) -> str | None:
    """Chooses a password through a link (FR-13): the key of the message
    that says what failed, or None. The link works once; every sign-in of
    the account ends, and it is unlocked."""
    account = link_account(token)
    if account is None or account["provider"] != "password":
        return "link-invalid"
    problem = password_problem(password, account)
    if problem:
        return problem
    # Hashed before the link is used: a hash that raises `Busy` leaves the
    # link to try again.
    password_hash = hash_password(password)
    link = store().use_link(_sha256(token), _now())
    if link is None:
        return "link-invalid"
    _save_password(
        link["username_key"],
        password_hash,
        event=f"link-used kind={link['kind']}",
        address=address,
    )
    return None


# Managing accounts (FR-18).


@dataclasses.dataclass(frozen=True)
class User:
    """An account, as `bn.ext.auth.users` gives it: a Blitnoï extension.
    Never a hash."""

    username: str
    provider: str
    name: str | None
    email: str | None
    roles: tuple[str, ...]
    local_roles: tuple[str, ...]
    enabled: bool
    locked_until: datetime | None
    must_change: bool
    created_at: datetime | None
    last_login_at: datetime | None
    password_changed_at: datetime | None


@dataclasses.dataclass(frozen=True)
class SignIn:
    """When and from where an account is signed in: a Blitnoï extension."""

    created_at: datetime
    expires_at: datetime
    address: str
    user_agent: str


def _when(seconds: Any) -> datetime | None:
    if not seconds:
        return None
    return datetime.fromtimestamp(float(seconds), tz=UTC)


def _user(account: dict[str, Any]) -> User:
    counter = store().get_counter(f"user:{account['username_key']}")
    locked_until = float(counter["locked_until"]) if counter else 0.0
    return User(
        username=account["username"],
        provider=account["provider"],
        name=account["name"],
        email=account["email"],
        roles=tuple(roles_of(account)),
        local_roles=tuple(sorted(account["local_roles"])),
        enabled=account["enabled"],
        locked_until=_when(locked_until) if locked_until > _now() else None,
        must_change=account["must_change"],
        created_at=_when(account["created_at"]),
        last_login_at=_when(account["last_login_at"]),
        password_changed_at=_when(account["password_changed_at"]),
    )


def _actor() -> str:
    """Who manages accounts: a viewer with an administrator role, or code
    outside any session, which already has the store."""
    from blitnoi._state import current  # noqa: PLC0415

    context = current()
    if context is None:
        return "operator"
    roles = context.user_info.get("roles") or ()
    allowed = admin_roles()
    if isinstance(roles, str):
        roles = [roles]
    if not context.user_info.get("is_logged_in") or not set(roles) & set(allowed):
        raise _error(
            f"Managing accounts needs one of the roles {', '.join(allowed)}.",
            "auth-admin-required",
        )
    return str(
        context.user_info.get("preferred_username")
        or context.user_info.get("email")
        or "administrator"
    )


def _is_admin(account: dict[str, Any], roles: Iterable[str] | None = None) -> bool:
    held = set(roles_of(account) if roles is None else roles)
    return account["enabled"] and bool(held & set(admin_roles()))


def _keep_an_admin(
    account: dict[str, Any], *, after: Iterable[str] | None = None
) -> None:
    """Refuses to disable, delete or take the last administrator role from
    the last enabled administrator."""
    if not _is_admin(account):
        return
    if after is not None and _is_admin(account, {*after, *account["mapped_roles"]}):
        return
    others = [
        other
        for other in store().list()
        if other["username_key"] != account["username_key"] and _is_admin(other)
    ]
    if not others:
        raise _error(
            f'"{account["username"]}" is the last administrator.', "auth-last-admin"
        )


def _existing(username: str) -> dict[str, Any]:
    key, shown = normalize_username(username)
    account = store().get(key)
    if account is None:
        raise _error(f'There is no account "{shown}".', "auth-user-unknown")
    return account


class Users:
    """`bn.ext.auth.users`: the accounts of the user store. No member takes
    or returns a password."""

    def list(self) -> builtins.list[User]:
        _actor()
        return [_user(account) for account in store().list()]

    def get(self, username: str) -> User:
        _actor()
        return _user(_existing(username))

    def create(
        self,
        username: str,
        *,
        name: str | None = None,
        email: str | None = None,
        roles: Iterable[str] = (),
    ) -> User:
        actor = _actor()
        key, shown = normalize_username(username)
        account = {
            **_new_account(key, shown, "password", _now()),
            "name": name,
            "email": email,
            "local_roles": check_roles(roles),
        }
        if not store().insert(account):
            raise _error(f'The account "{shown}" already exists.', "auth-user-exists")
        audit("account-created", username=shown, provider="password", by=actor)
        return _user(account)

    def update(self, username: str, **changes: str | None) -> User:
        actor = _actor()
        unknown = set(changes) - {"name", "email"}
        if unknown:
            raise TypeError(f"update() got unexpected arguments: {sorted(unknown)}")
        account = _existing(username)
        _local_account(account["username_key"], account["username"])
        store().update(account["username_key"], changes)
        audit("account-updated", username=account["username"], by=actor)
        changed()
        return _user(_existing(username))

    def set_roles(self, username: str, roles: Iterable[str]) -> User:
        actor = _actor()
        account = _existing(username)
        checked = check_roles(roles)
        _keep_an_admin(account, after=checked)
        store().update(account["username_key"], {"local_roles": checked})
        audit(
            "roles-set",
            username=account["username"],
            by=actor,
            detail=",".join(checked) or "-",
        )
        changed()
        return _user(_existing(username))

    def disable(self, username: str) -> None:
        actor = _actor()
        account = _existing(username)
        _keep_an_admin(account)
        key = account["username_key"]
        store().update(key, {"enabled": False})
        store().end_sign_ins(key)
        audit("account-disabled", username=account["username"], by=actor)
        changed()

    def enable(self, username: str) -> None:
        actor = _actor()
        account = _existing(username)
        store().update(account["username_key"], {"enabled": True})
        audit("account-enabled", username=account["username"], by=actor)

    def unlock(self, username: str) -> None:
        actor = _actor()
        account = _existing(username)
        store().clear_counter(f"user:{account['username_key']}")
        audit("account-unlocked", username=account["username"], by=actor)

    def delete(self, username: str) -> None:
        actor = _actor()
        account = _existing(username)
        _keep_an_admin(account)
        store().delete(account["username_key"])
        audit("account-deleted", username=account["username"], by=actor)
        changed()

    def invite(self, username: str, *, base_url: str | None = None) -> str:
        return self._link(username, "invite", base_url)

    def reset_link(self, username: str, *, base_url: str | None = None) -> str:
        return self._link(username, "reset", base_url)

    def _link(self, username: str, kind: str, base_url: str | None) -> str:
        actor = _actor()
        account = _existing(username)
        _local_account(account["username_key"], account["username"])
        link = make_link(account["username_key"], kind, base_url)
        audit("link-made", username=account["username"], by=actor, detail=kind)
        return link

    def sign_ins(self, username: str) -> builtins.list[SignIn]:
        _actor()
        account = _existing(username)
        now = _now()
        return [
            SignIn(
                created_at=_when(row["created_at"]) or datetime.now(UTC),
                expires_at=_when(row["expires_at"]) or datetime.now(UTC),
                address=row["address"],
                user_agent=row["user_agent"],
            )
            for row in store().sign_ins(account["username_key"])
            if float(row["expires_at"]) > now
        ]

    def revoke_sign_ins(self, username: str) -> int:
        actor = _actor()
        account = _existing(username)
        ended = store().end_sign_ins(account["username_key"])
        audit(
            "sign-ins-ended",
            username=account["username"],
            by=actor,
            detail=f"count={ended}",
        )
        changed()
        return ended


users = Users()
