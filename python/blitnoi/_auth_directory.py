# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The `"ldap"` sign-in provider, a Blitnoï extension
(docs/specs/speci_issue_8518.md, FR-14 to FR-17): the `[blitnoi.ldap]`
options, what an entry gives `st.user`, and the roles its groups map to.

The client is Rust's (`blitnoi-auth`, on the `ldap3` crate with rustls): it
waits for the directory outside the interpreter lock, and shares Blitnoï's
TLS stack. Blitnoï never writes to the directory, and never keeps a
password: every sign-in asks the directory.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any

from blitnoi import _blitnoi, _config
from blitnoi.errors import StreamlitAPIException

_LOGGER = logging.getLogger(__name__)

# An entry, as the client gives it: its name, its attributes by `st.user`
# key, and the names of its groups.
Entry = tuple[str, dict[str, str], list[str]]
Steps = list[tuple[bool, str]]


def _error(message: str, error_id: str) -> StreamlitAPIException:
    return StreamlitAPIException(message, error_id=error_id)


def _get(name: str) -> Any:
    return _config.get_option(f"blitnoi.ldap.{name}")


def urls() -> list[str]:
    value = _get("url")
    if isinstance(value, str):
        return [part for part in re.split(r"[\s,]+", value) if part]
    return [str(url) for url in value or ()]


def can_look_up() -> bool:
    """Whether there is a service account to look a viewer up with: search,
    then bind. With direct bind there is nothing to look up with."""
    return bool(_get("bindDn")) and not _get("userDnTemplate")


def validate() -> None:
    """Checks `[blitnoi.ldap]` (FR-28)."""
    from blitnoi import _auth_local  # noqa: PLC0415

    found = urls()
    if not found:
        raise _error(
            'blitnoi.auth.providers has "ldap" but blitnoi.ldap.url is not set.',
            "auth-ldap-url-missing",
        )
    template = str(_get("userDnTemplate") or "")
    searches = bool(_get("bindDn")) and bool(_get("userBase"))
    if bool(template) == searches or (template and _get("bindDn")):
        raise _error(
            "Set either blitnoi.ldap.userDnTemplate, or blitnoi.ldap.bindDn with "
            "blitnoi.ldap.userBase.",
            "auth-ldap-mode",
        )
    for url in found:
        lower = url.lower()
        if lower.startswith("ldaps://"):
            continue
        if not lower.startswith("ldap://"):
            raise _error(
                f'blitnoi.ldap.url "{url}" is not an ldap:// or ldaps:// URL.',
                "auth-ldap-url-invalid",
            )
        if _get("startTls"):
            continue
        if not _get("allowPlaintext"):
            raise _error(
                f'blitnoi.ldap.url "{url}" is not encrypted. Use ldaps://, or set '
                "blitnoi.ldap.startTls.",
                "auth-ldap-plaintext",
            )
        _LOGGER.warning(
            "blitnoi.ldap.allowPlaintext is set: passwords go to %s in clear.", url
        )
    checked = [("blitnoi.ldap.userDnTemplate", template)] if template else []
    if searches or _get("userBase"):
        checked.append(("blitnoi.ldap.userFilter", str(_get("userFilter") or "")))
    for option, value in checked:
        if "{username}" not in value:
            raise _error(f"{option} must contain {{username}}.", "auth-ldap-template")
    _auth_local.check_roles(
        list(_auth_local._dict_option("blitnoi.ldap.roleMap").values())
    )
    reserved = sorted(
        set(_auth_local._dict_option("blitnoi.ldap.attributes"))
        & _auth_local.RESERVED_USER_KEYS
    )
    if reserved:
        raise _error(
            f'blitnoi.ldap.attributes cannot map "{reserved[0]}": the sign-in '
            "gives st.user that key.",
            "auth-ldap-attributes",
        )


def client_config() -> dict[str, Any]:
    """The options, as the client takes them."""
    from blitnoi import _auth_local  # noqa: PLC0415

    return {
        "urls": urls(),
        "start_tls": bool(_get("startTls")),
        "allow_plaintext": bool(_get("allowPlaintext")),
        "ca_file": str(_get("caFile") or "") or None,
        "timeout": float(_get("timeout")),
        "bind_dn": str(_get("bindDn") or ""),
        "bind_password": str(_get("bindPassword") or ""),
        "user_base": str(_get("userBase") or ""),
        "user_filter": str(_get("userFilter") or ""),
        "user_dn_template": str(_get("userDnTemplate") or ""),
        "attributes": sorted(
            _auth_local._dict_option("blitnoi.ldap.attributes").items()
        ),
        "group_base": str(_get("groupBase") or ""),
        "group_filter": str(_get("groupFilter") or ""),
        "nested_groups": bool(_get("nestedGroups")),
    }


def normalize_dn(name: str) -> str:
    """A distinguished name as names are compared: case-insensitively, and
    whatever the spaces around its commas and equals signs."""
    parts = []
    for part in re.split(r"(?<!\\),", name):
        attribute, equals, value = part.partition("=")
        parts.append(f"{attribute.strip()}{equals}{value.strip()}")
    return ",".join(parts).casefold()


def mapped_roles(groups: list[str]) -> list[str]:
    """The roles an entry's groups map to (FR-16). **A group the map does
    not name gives nothing**: a viewer in four hundred groups has the roles
    the app knows."""
    from blitnoi import _auth_local  # noqa: PLC0415

    role_map = {
        normalize_dn(group): role
        for group, role in _auth_local._dict_option("blitnoi.ldap.roleMap").items()
    }
    held = {normalize_dn(group) for group in groups}
    return sorted({role for group, role in role_map.items() if group in held})


def _in_required_group(groups: list[str]) -> bool:
    required = str(_get("requiredGroup") or "")
    if not required:
        return True
    return normalize_dn(required) in {normalize_dn(group) for group in groups}


def account_changes(entry: Entry, now: float) -> dict[str, Any]:
    """What an entry gives its account: each sign-in and each refresh
    updates them (FR-16, FR-17)."""
    name, attributes, groups = entry
    return {
        "dn": name,
        "name": attributes.get("name"),
        "email": attributes.get("email"),
        "mapped_roles": mapped_roles(groups),
        # The other st.user keys blitnoi.ldap.attributes maps.
        "attributes": {
            key: value
            for key, value in sorted(attributes.items())
            if key not in {"name", "email"}
        },
        "refreshed_at": now,
    }


def _answer(
    status: str, entry: Entry | None, why: str, steps: Steps
) -> tuple[str, Entry | None]:
    if status == "unavailable":
        _LOGGER.warning("The directory cannot be asked: %s", why)
        return "unavailable", None
    if status != "accepted" or entry is None:
        return "failed", None
    if not _in_required_group(entry[2]):
        steps.append((False, f"The entry is not in {_get('requiredGroup')}."))
        return "failed", None
    return "ok", entry


def _timed(call: Any, *arguments: Any) -> Any:
    from blitnoi import _auth_local  # noqa: PLC0415

    started = time.monotonic()
    try:
        return call(*arguments)
    finally:
        _auth_local.add_ldap_seconds(time.monotonic() - started)


def authenticate(username: str, password: str) -> tuple[str, Entry | None]:
    """Checks a password by binding as its owner (FR-15): "ok" with the
    entry, "failed", or "unavailable"."""
    status, entry, why, steps = _timed(
        _blitnoi.ldap_authenticate, client_config(), username, password
    )
    return _answer(status, entry, why, steps)


def lookup(username: str) -> tuple[str, Entry | None]:
    """Looks a signed-in viewer up again with the service account."""
    status, entry, why, steps = _timed(_blitnoi.ldap_lookup, client_config(), username)
    return _answer(status, entry, why, steps)


def check(username: str | None, password: str | None) -> tuple[bool, Steps]:
    """What `blitnoi auth ldap check` prints: each step, and whether all went
    well. Without a username, connects and binds the service account; with
    one, finds the entry, its attributes, its groups and the roles they map
    to; with a password too, tries the bind."""
    config = client_config()
    if username is None:
        problem, steps = _blitnoi.ldap_probe(config)
        return not problem, steps
    if password is None:
        if not can_look_up():
            return False, [
                (False, "Direct bind finds an entry by binding as it: give a password.")
            ]
        status, entry, _, steps = _blitnoi.ldap_lookup(config, username)
    else:
        status, entry, _, steps = _blitnoi.ldap_authenticate(config, username, password)
    if status != "accepted" or entry is None:
        return False, steps
    for group in entry[2]:
        steps.append((True, f"Group: {group}"))
    roles = mapped_roles(entry[2])
    steps.append(
        (True, f"Roles, from blitnoi.ldap.roleMap: {', '.join(roles) or 'none'}.")
    )
    allowed = _in_required_group(entry[2])
    if not allowed:
        steps.append((False, f"The entry is not in {_get('requiredGroup')}."))
    return allowed, steps
