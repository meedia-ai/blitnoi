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
"""The audit log, a Blitnoï extension (docs/specs/gateway_contract.md, §5):
who opened which app and when, the control endpoint's actions, and the
app's own events, on the logger `blitnoi.audit`."""

from __future__ import annotations

import json as _json
import logging
import re
import threading
import time
from typing import Any

AUDIT = logging.getLogger("blitnoi.audit")
_LOGGER = logging.getLogger(__name__)

# The runtime's events (FR-19), which an app's may not be named after.
RUNTIME_EVENTS = frozenset(
    {"session-start", "session-end", "page", "identity", "control"}
)
_EVENT = re.compile(r"[A-Za-z0-9._-]{1,64}")
# A value of the text format written as it is: no space, quote, `=` or
# control character, which could start another field or another line.
_PLAIN = re.compile(r"[^\s\"'=\\\x00-\x1f\x7f]+")

# Read once, at startup.
ENABLED = False
# The sessions whose start was written, with when it was and the page they
# were on, for `session-end`'s duration and `page`'s change.
_sessions: dict[str, tuple[float, str]] = {}
_lock = threading.Lock()


def configure() -> None:
    """Reads `blitnoi.audit.enabled`, once, at startup."""
    global ENABLED  # noqa: PLW0603 (read once, at startup)
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    ENABLED = bool(_config.get_option("blitnoi.audit.enabled"))
    if ENABLED:
        _show_audit_log()


def _show_audit_log() -> None:
    """Writes the log to standard error at `info`, as `blitnoi.auth`'s,
    unless the operator set logging up: a handler on this logger, on
    `blitnoi`'s or on the root's is theirs to keep. The JSON log has one on
    the root."""
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    configured = (AUDIT, logging.getLogger("blitnoi"), logging.getLogger())
    AUDIT.setLevel(logging.INFO)
    if any(logger.handlers for logger in configured):
        return
    handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter(
            str(_config.get_option("logger.messageFormat") or "%(asctime)s %(message)s")
        )
    )
    AUDIT.addHandler(handler)
    AUDIT.propagate = False


def _text_value(value: Any) -> str:
    """A value as the text format writes it: as it is when it is plain, as
    a JSON string otherwise, so that no value starts a field or a line of
    its own (FR-21)."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        value = ",".join(str(item) for item in value)
    text = str(value)
    return text if _PLAIN.fullmatch(text) else _json.dumps(text)


def write(event: str, fields: dict[str, Any], session_id: str = "") -> None:
    """One record of the audit log: in the JSON log, its message is the
    event's name and `audit` holds the fields; in the text format, the line
    is `event=… key=value…`, as `blitnoi.auth`'s (FR-21)."""
    from blitnoi import _observability  # noqa: PLC0415 (import cycle)

    fields = {key: value for key, value in fields.items() if value is not None}
    if _observability.json_log():
        message = event
    else:
        message = " ".join(
            [f"event={event}"]
            + [f"{key}={_text_value(value)}" for key, value in fields.items()]
        )
    if not AUDIT.isEnabledFor(logging.INFO):
        return
    record = AUDIT.makeRecord(
        AUDIT.name,
        logging.INFO,
        __file__,
        0,
        message,
        (),
        None,
        extra={"audit": {"event": event, **fields}},
    )
    # The session the event is about, which a record written outside its
    # run would not name; set after the record factory, which writes it.
    if session_id:
        record.session_id = session_id
    AUDIT.handle(record)


def _viewer(user_info: dict[str, Any] | None) -> dict[str, Any]:
    user_info = user_info or {}
    return {
        "user": user_info.get("sub"),
        "username": user_info.get("preferred_username"),
    }


def run_ended(
    session_id: str,
    page: str,
    user_info: dict[str, Any] | None,
    address: str | None,
    *,
    resumed: bool,
) -> None:
    """After a full run: the session's start, once in this process, or the
    page it went to (FR-19)."""
    if not ENABLED:
        return
    with _lock:
        known = _sessions.get(session_id)
        _sessions[session_id] = (known[0] if known else time.monotonic(), page)
    if known is None:
        write(
            "session-start",
            {
                **_viewer(user_info),
                "address": address,
                "page": page,
                "resumed": resumed,
            },
            session_id,
        )
    elif known[1] != page:
        write("page", {"user": _viewer(user_info)["user"], "page": page}, session_id)


def session_ended(
    session_id: str, user_info: dict[str, Any] | None, reason: str
) -> None:
    """At `on_end`'s moment: the session leaves the process (FR-19)."""
    if not ENABLED:
        return
    with _lock:
        known = _sessions.pop(session_id, None)
    if known is None:
        return
    write(
        "session-end",
        {
            **_viewer(user_info),
            "reason": reason,
            "seconds": round(time.monotonic() - known[0], 3),
        },
        session_id,
    )


def server_event(event: str, fields: str) -> None:
    """An event of the server's control endpoint (FR-19), its fields as a
    JSON object; `session_id` among them names the session."""
    if not ENABLED:
        return
    try:
        values = _json.loads(fields)
    except ValueError:
        _LOGGER.exception("An audit event of the server did not read.")
        return
    if not isinstance(values, dict):
        return
    session_id = str(values.pop("session_id", "") or "")
    write(event, values, session_id)


def check_event(event: Any) -> str:
    """The name of an app's event (FR-20), or `StreamlitAPIException`."""
    from blitnoi.errors import StreamlitAPIException  # noqa: PLC0415

    if not isinstance(event, str) or not _EVENT.fullmatch(event):
        raise StreamlitAPIException(
            f"Invalid audit event: {event!r}. An event is 1 to 64 characters "
            "among letters, digits, -, _ and ."
        )
    if event in RUNTIME_EVENTS:
        raise StreamlitAPIException(
            f'"{event}" is an event of the runtime: give the app\'s event another name.'
        )
    return event


def check_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """The fields of an app's event: strings, numbers, booleans or None,
    under names that are not the viewer's or the session's (FR-20)."""
    from blitnoi.errors import StreamlitAPIException  # noqa: PLC0415

    for name, value in fields.items():
        if name in {"event", "user", "username", "session_id"}:
            raise StreamlitAPIException(
                f'The audit field "{name}" is the runtime\'s to write.'
            )
        if value is not None and not isinstance(value, (str, int, float, bool)):
            raise StreamlitAPIException(
                f'The audit field "{name}" is a {type(value).__name__}: give a '
                "string, a number, a boolean or None."
            )
    return fields


def record(event: str, fields: dict[str, Any]) -> None:
    """`bn.ext.audit.record` (FR-20): the arguments are checked, then the
    record is written, with the viewer of the session that writes it."""
    from blitnoi._state import current  # noqa: PLC0415 (import cycle)

    check_event(event)
    check_fields(fields)
    if not ENABLED:
        return
    context = current()
    viewer = _viewer(getattr(context, "user_info", None)) if context else {}
    session_id = getattr(context, "session_id", "") or "" if context else ""
    write(event, {**viewer, **fields}, session_id)


def _reset() -> None:
    """For the tests: the log off, no session known."""
    global ENABLED  # noqa: PLW0603
    ENABLED = False
    with _lock:
        _sessions.clear()
