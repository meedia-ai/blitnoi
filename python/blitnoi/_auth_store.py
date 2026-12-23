# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The user store of Blitnoï's sign-in providers, a Blitnoï extension
(docs/specs/speci_issue_8518.md, FR-25): accounts, sign-ins, invitation and
reset links, and throttling counters.

`UserStore` is the interface, which `bn.ext.auth` publishes for custom
stores. The two built-in stores share their SQL, written for any database:
`SqliteStore` runs it on a file through `sqlite3`, `SqlAlchemyStore` on any
database SQLAlchemy reaches, for several replicas.

A store never sees a password, a link's token or a sign-in's identifier:
it holds an Argon2id hash, and the SHA-256 of the other two.
"""

from __future__ import annotations

import abc
import builtins
import contextlib
import os
import sqlite3
import threading
from collections.abc import Generator, Mapping, Sequence
from pathlib import Path
from typing import Any

from blitnoi import _json

# The version of the schema below; a server migrates an older one at startup.
SCHEMA_VERSION = 1

# The columns of an account, in order.
ACCOUNT_COLUMNS = (
    "username_key",
    "id",
    "username",
    "provider",
    "password_hash",
    "name",
    "email",
    "local_roles",
    "mapped_roles",
    "attributes",
    "enabled",
    "must_change",
    "dn",
    "created_at",
    "last_login_at",
    "password_changed_at",
    "refreshed_at",
)
_JSON_COLUMNS = ("local_roles", "mapped_roles")
# The other `st.user` keys a directory gives, by key.
_JSON_OBJECT_COLUMNS = ("attributes",)
_BOOL_COLUMNS = ("enabled", "must_change")


class UserStore(abc.ABC):
    """Where Blitnoï keeps accounts, sign-ins, links and throttling counters:
    a Blitnoï extension.

    A custom store subclasses this, and `blitnoi.users.store` names a
    callable that returns one. Times are seconds since the epoch. An
    account is a dict with the keys of `ACCOUNT_COLUMNS`: `username_key` is
    the username, normalized, which every other method takes as `key`.

    `use_link` and `hit` must be atomic: two replicas that use a link up at
    once get it once, and two failures counted at once count for two. A
    store shared by replicas also overrides `replace_password_hash` to be.
    """

    # Accounts.

    @abc.abstractmethod
    def get(self, key: str) -> dict[str, Any] | None:
        """The account of a normalized username, or None."""

    @abc.abstractmethod
    def list(self) -> builtins.list[dict[str, Any]]:
        """Every account, by username."""

    @abc.abstractmethod
    def insert(self, account: Mapping[str, Any]) -> bool:
        """Adds an account; False when its username has one already."""

    @abc.abstractmethod
    def update(self, key: str, changes: Mapping[str, Any]) -> bool:
        """Changes columns of an account; False when there is none."""

    def replace_password_hash(
        self,
        key: str,
        old: str,
        new: str,
        changes: Mapping[str, Any] | None = None,
    ) -> bool:
        """Gives an account the hash `new`, and the other `changes`, if its
        hash is still `old`; whether it did. A sign-in that remakes the hash
        of the password it checked, or a viewer who changes the password
        they gave, never undoes a change made meanwhile. This default
        checks, then updates: atomic only in a store that runs one call at
        a time."""
        account = self.get(key)
        if account is None or account["password_hash"] != old:
            return False
        return self.update(key, {**(changes or {}), "password_hash": new})

    @abc.abstractmethod
    def delete(self, key: str) -> bool:
        """Removes an account, its sign-ins, its links and its counter."""

    # Sign-ins.

    @abc.abstractmethod
    def add_sign_in(
        self,
        sid_hash: str,
        key: str,
        created_at: float,
        expires_at: float,
        address: str,
        user_agent: str,
    ) -> None:
        """Records a sign-in, under the SHA-256 of its identifier."""

    @abc.abstractmethod
    def get_sign_in(self, sid_hash: str) -> dict[str, Any] | None:
        """A sign-in, as a dict with `username_key`, `created_at`,
        `expires_at`, `address` and `user_agent`, or None."""

    @abc.abstractmethod
    def sign_ins(self, key: str) -> builtins.list[dict[str, Any]]:
        """An account's sign-ins, the latest first."""

    @abc.abstractmethod
    def live_sign_ins(self, sid_hashes: Sequence[str], now: float) -> dict[str, str]:
        """Those of `sid_hashes` that have not ended, with their account's
        key, in bounded batches: the recheck of connected sessions."""

    @abc.abstractmethod
    def end_sign_in(self, sid_hash: str) -> bool:
        """Ends a sign-in; False when there is none."""

    @abc.abstractmethod
    def end_sign_ins(self, key: str, *, keep: str | None = None) -> int:
        """Ends an account's sign-ins, but `keep`; how many ended."""

    @abc.abstractmethod
    def count_sign_ins(self, now: float) -> int:
        """The sign-ins that have not ended."""

    # Links.

    @abc.abstractmethod
    def add_link(self, token_hash: str, key: str, kind: str, expires_at: float) -> None:
        """Keeps a link, under the SHA-256 of its token, and cancels the
        account's older ones."""

    @abc.abstractmethod
    def peek_link(self, token_hash: str, now: float) -> dict[str, Any] | None:
        """A link that still works, as a dict with `username_key` and
        `kind`, or None."""

    @abc.abstractmethod
    def use_link(self, token_hash: str, now: float) -> dict[str, Any] | None:
        """As `peek_link`, and the link works no more. Atomic."""

    # Throttling.

    @abc.abstractmethod
    def hit(self, subject: str, now: float, window: float) -> int:
        """Counts one more for `subject`, from one again when its count
        began more than `window` seconds ago; the count. Atomic."""

    @abc.abstractmethod
    def get_counter(self, subject: str) -> dict[str, Any] | None:
        """A counter, as a dict with `hits`, `window_start` and
        `locked_until`, or None."""

    @abc.abstractmethod
    def lock(self, subject: str, until: float) -> None:
        """Refuses `subject` until `until`."""

    @abc.abstractmethod
    def clear_counter(self, subject: str) -> None:
        """Forgets a counter."""

    # Housekeeping.

    @abc.abstractmethod
    def purge(self, now: float) -> None:
        """Removes the sign-ins and links that ended, and idle counters."""

    def location(self) -> str:
        """Where the store is, for the log; never with a credential."""
        return type(self).__name__

    def close(self) -> None:  # noqa: B027 (optional: most stores hold nothing)
        """Releases what the store holds."""


# Standard SQL, with named parameters, which sqlite3 and SQLAlchemy share.
_TABLES = (
    """
    CREATE TABLE IF NOT EXISTS blitnoi_auth_meta (
        name VARCHAR(32) PRIMARY KEY,
        value VARCHAR(255) NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS blitnoi_auth_users (
        username_key VARCHAR(512) PRIMARY KEY,
        id VARCHAR(36) NOT NULL,
        username VARCHAR(512) NOT NULL,
        provider VARCHAR(16) NOT NULL,
        password_hash VARCHAR(255),
        name VARCHAR(1024),
        email VARCHAR(1024),
        local_roles TEXT NOT NULL,
        mapped_roles TEXT NOT NULL,
        attributes TEXT NOT NULL,
        enabled INTEGER NOT NULL,
        must_change INTEGER NOT NULL,
        dn VARCHAR(2048),
        created_at DOUBLE PRECISION NOT NULL,
        last_login_at DOUBLE PRECISION,
        password_changed_at DOUBLE PRECISION,
        refreshed_at DOUBLE PRECISION
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS blitnoi_auth_sign_ins (
        sid_hash VARCHAR(64) PRIMARY KEY,
        username_key VARCHAR(512) NOT NULL,
        created_at DOUBLE PRECISION NOT NULL,
        expires_at DOUBLE PRECISION NOT NULL,
        address VARCHAR(64) NOT NULL,
        user_agent VARCHAR(512) NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS blitnoi_auth_links (
        token_hash VARCHAR(64) PRIMARY KEY,
        username_key VARCHAR(512) NOT NULL,
        kind VARCHAR(16) NOT NULL,
        expires_at DOUBLE PRECISION NOT NULL,
        used INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS blitnoi_auth_counters (
        subject VARCHAR(600) PRIMARY KEY,
        hits INTEGER NOT NULL,
        window_start DOUBLE PRECISION NOT NULL,
        locked_until DOUBLE PRECISION NOT NULL
    )
    """,
)
# A counter nobody touched for a day is forgotten.
_COUNTER_IDLE_SECONDS = 86400.0


def _check_columns(changes: Mapping[str, Any]) -> None:
    unknown = (set(changes) - set(ACCOUNT_COLUMNS)) | ({"username_key"} & set(changes))
    if unknown:
        raise ValueError(f"not columns of an account: {sorted(unknown)}")


def _encode(column: str, value: Any) -> Any:
    if column in _JSON_COLUMNS:
        return _json.dumps(sorted(value or ()))
    if column in _JSON_OBJECT_COLUMNS:
        return _json.dumps(dict(value or {}), sort_keys=True)
    if column in _BOOL_COLUMNS:
        return int(bool(value))
    return value


def _decode(row: Mapping[str, Any]) -> dict[str, Any]:
    account = dict(row)
    for column in _JSON_COLUMNS:
        account[column] = list(_json.loads(account.get(column) or "[]"))
    for column in _JSON_OBJECT_COLUMNS:
        account[column] = dict(_json.loads(account.get(column) or "{}"))
    for column in _BOOL_COLUMNS:
        account[column] = bool(account.get(column))
    return account


class _SqlStore(UserStore):
    """The store, in SQL any database runs. A subclass runs statements."""

    # What a duplicate primary key raises.
    _integrity_errors: tuple[type[BaseException], ...] = ()

    @abc.abstractmethod
    def _transaction(self) -> contextlib.AbstractContextManager[Any]:
        """A transaction, committed at its end, rolled back by an exception;
        it yields what `_run` takes."""

    @abc.abstractmethod
    def _run(
        self, transaction: Any, sql: str, parameters: Mapping[str, Any]
    ) -> tuple[builtins.list[dict[str, Any]], int]:
        """Runs a statement: its rows, as dicts, and how many it changed."""

    def _query(self, sql: str, **parameters: Any) -> builtins.list[dict[str, Any]]:
        with self._transaction() as transaction:
            return self._run(transaction, sql, parameters)[0]

    def _execute(self, sql: str, **parameters: Any) -> int:
        with self._transaction() as transaction:
            return self._run(transaction, sql, parameters)[1]

    def migrate(self) -> None:
        """Creates the tables, or brings an older schema up to date. Two
        replicas may start at once on an empty database: the one that loses
        the race to write the schema's version finds it written."""
        with self._transaction() as transaction:
            for table in _TABLES:
                self._run(transaction, table, {})
        version = self._schema_version()
        if version is None:
            with contextlib.suppress(*self._integrity_errors):
                self._execute(
                    "INSERT INTO blitnoi_auth_meta (name, value) "
                    "VALUES ('schema', :version)",
                    version=str(SCHEMA_VERSION),
                )
            version = self._schema_version()
        if version is not None and version > SCHEMA_VERSION:
            raise RuntimeError(
                f"the user store has schema {version}, which this Blitnoï, "
                f"at schema {SCHEMA_VERSION}, does not read"
            )
        # Schema 1 is the first: there is nothing older to migrate.

    def _schema_version(self) -> int | None:
        rows = self._query("SELECT value FROM blitnoi_auth_meta WHERE name = 'schema'")
        return int(rows[0]["value"]) if rows else None

    # Accounts.

    def get(self, key: str) -> dict[str, Any] | None:
        rows = self._query(
            "SELECT * FROM blitnoi_auth_users WHERE username_key = :key", key=key
        )
        return _decode(rows[0]) if rows else None

    def list(self) -> builtins.list[dict[str, Any]]:
        rows = self._query("SELECT * FROM blitnoi_auth_users ORDER BY username_key")
        return [_decode(row) for row in rows]

    def insert(self, account: Mapping[str, Any]) -> bool:
        columns = ", ".join(ACCOUNT_COLUMNS)
        values = ", ".join(f":{column}" for column in ACCOUNT_COLUMNS)
        parameters = {
            column: _encode(column, account.get(column)) for column in ACCOUNT_COLUMNS
        }
        try:
            self._execute(
                f"INSERT INTO blitnoi_auth_users ({columns}) VALUES ({values})",  # noqa: S608
                **parameters,
            )
        except self._integrity_errors:
            return False
        return True

    def update(self, key: str, changes: Mapping[str, Any]) -> bool:
        _check_columns(changes)
        if not changes:
            return self.get(key) is not None
        assignments = ", ".join(f"{column} = :{column}" for column in changes)
        parameters = {
            column: _encode(column, value) for column, value in changes.items()
        }
        return bool(
            self._execute(
                f"UPDATE blitnoi_auth_users SET {assignments} "  # noqa: S608
                "WHERE username_key = :username_key",
                username_key=key,
                **parameters,
            )
        )

    def replace_password_hash(
        self,
        key: str,
        old: str,
        new: str,
        changes: Mapping[str, Any] | None = None,
    ) -> bool:
        # The update is the test, as for a link.
        changes = {**(changes or {}), "password_hash": new}
        _check_columns(changes)
        assignments = ", ".join(f"{column} = :{column}" for column in changes)
        parameters = {
            column: _encode(column, value) for column, value in changes.items()
        }
        return bool(
            self._execute(
                f"UPDATE blitnoi_auth_users SET {assignments} "  # noqa: S608
                "WHERE username_key = :username_key AND password_hash = :old",
                username_key=key,
                old=old,
                **parameters,
            )
        )

    def delete(self, key: str) -> bool:
        with self._transaction() as transaction:
            for table in ("blitnoi_auth_sign_ins", "blitnoi_auth_links"):
                self._run(
                    transaction,
                    f"DELETE FROM {table} WHERE username_key = :key",  # noqa: S608
                    {"key": key},
                )
            self._run(
                transaction,
                "DELETE FROM blitnoi_auth_counters WHERE subject = :subject",
                {"subject": f"user:{key}"},
            )
            _, removed = self._run(
                transaction,
                "DELETE FROM blitnoi_auth_users WHERE username_key = :key",
                {"key": key},
            )
        return bool(removed)

    # Sign-ins.

    def add_sign_in(
        self,
        sid_hash: str,
        key: str,
        created_at: float,
        expires_at: float,
        address: str,
        user_agent: str,
    ) -> None:
        self._execute(
            "INSERT INTO blitnoi_auth_sign_ins "
            "(sid_hash, username_key, created_at, expires_at, address, user_agent) "
            "VALUES (:sid_hash, :key, :created_at, :expires_at, :address, :user_agent)",
            sid_hash=sid_hash,
            key=key,
            created_at=created_at,
            expires_at=expires_at,
            address=address[:64],
            user_agent=user_agent[:512],
        )

    def get_sign_in(self, sid_hash: str) -> dict[str, Any] | None:
        rows = self._query(
            "SELECT * FROM blitnoi_auth_sign_ins WHERE sid_hash = :sid_hash",
            sid_hash=sid_hash,
        )
        return rows[0] if rows else None

    def sign_ins(self, key: str) -> builtins.list[dict[str, Any]]:
        return self._query(
            "SELECT * FROM blitnoi_auth_sign_ins WHERE username_key = :key "
            "ORDER BY created_at DESC",
            key=key,
        )

    def live_sign_ins(self, sid_hashes: Sequence[str], now: float) -> dict[str, str]:
        # Stay below database bind-parameter limits, including SQLite's older
        # limit of 999, even when thousands of viewers are connected.
        unique = list(dict.fromkeys(sid_hashes))
        live: dict[str, str] = {}
        for offset in range(0, len(unique), 500):
            names = {
                f"sid{index}": sid_hash
                for index, sid_hash in enumerate(unique[offset : offset + 500])
            }
            placeholders = ", ".join(f":{name}" for name in names)
            rows = self._query(
                "SELECT sid_hash, username_key FROM blitnoi_auth_sign_ins "  # noqa: S608
                f"WHERE expires_at > :now AND sid_hash IN ({placeholders})",
                now=now,
                **names,
            )
            live.update((row["sid_hash"], row["username_key"]) for row in rows)
        return live

    def end_sign_in(self, sid_hash: str) -> bool:
        return bool(
            self._execute(
                "DELETE FROM blitnoi_auth_sign_ins WHERE sid_hash = :sid_hash",
                sid_hash=sid_hash,
            )
        )

    def end_sign_ins(self, key: str, *, keep: str | None = None) -> int:
        return self._execute(
            "DELETE FROM blitnoi_auth_sign_ins "
            "WHERE username_key = :key AND sid_hash <> :keep",
            key=key,
            keep=keep or "",
        )

    def count_sign_ins(self, now: float) -> int:
        rows = self._query(
            "SELECT COUNT(*) AS live FROM blitnoi_auth_sign_ins WHERE expires_at > :now",
            now=now,
        )
        return int(rows[0]["live"])

    # Links.

    def add_link(self, token_hash: str, key: str, kind: str, expires_at: float) -> None:
        with self._transaction() as transaction:
            self._run(
                transaction,
                "DELETE FROM blitnoi_auth_links WHERE username_key = :key",
                {"key": key},
            )
            self._run(
                transaction,
                "INSERT INTO blitnoi_auth_links "
                "(token_hash, username_key, kind, expires_at, used) "
                "VALUES (:token_hash, :key, :kind, :expires_at, 0)",
                {
                    "token_hash": token_hash,
                    "key": key,
                    "kind": kind,
                    "expires_at": expires_at,
                },
            )

    def peek_link(self, token_hash: str, now: float) -> dict[str, Any] | None:
        rows = self._query(
            "SELECT username_key, kind FROM blitnoi_auth_links "
            "WHERE token_hash = :token_hash AND used = 0 AND expires_at > :now",
            token_hash=token_hash,
            now=now,
        )
        return rows[0] if rows else None

    def use_link(self, token_hash: str, now: float) -> dict[str, Any] | None:
        with self._transaction() as transaction:
            # The update is the test: of two uses at once, one changes a row.
            _, used = self._run(
                transaction,
                "UPDATE blitnoi_auth_links SET used = 1 "
                "WHERE token_hash = :token_hash AND used = 0 AND expires_at > :now",
                {"token_hash": token_hash, "now": now},
            )
            if not used:
                return None
            rows, _ = self._run(
                transaction,
                "SELECT username_key, kind FROM blitnoi_auth_links "
                "WHERE token_hash = :token_hash",
                {"token_hash": token_hash},
            )
        return rows[0] if rows else None

    # Throttling.

    def hit(self, subject: str, now: float, window: float) -> int:
        bump = (
            "UPDATE blitnoi_auth_counters SET "
            "hits = CASE WHEN window_start <= :cutoff THEN 1 ELSE hits + 1 END, "
            "window_start = CASE WHEN window_start <= :cutoff THEN :now "
            "ELSE window_start END "
            "WHERE subject = :subject"
        )
        parameters = {"subject": subject, "now": now, "cutoff": now - window}
        for _ in range(3):
            try:
                with self._transaction() as transaction:
                    _, changed = self._run(transaction, bump, parameters)
                    if not changed:
                        self._run(
                            transaction,
                            "INSERT INTO blitnoi_auth_counters "
                            "(subject, hits, window_start, locked_until) "
                            "VALUES (:subject, 1, :now, 0)",
                            parameters,
                        )
                    rows, _ = self._run(
                        transaction,
                        "SELECT hits FROM blitnoi_auth_counters "
                        "WHERE subject = :subject",
                        parameters,
                    )
                return int(rows[0]["hits"]) if rows else 1
            except self._integrity_errors:
                # Another replica made the counter meanwhile: count on it.
                continue
        return 1

    def get_counter(self, subject: str) -> dict[str, Any] | None:
        rows = self._query(
            "SELECT hits, window_start, locked_until FROM blitnoi_auth_counters "
            "WHERE subject = :subject",
            subject=subject,
        )
        return rows[0] if rows else None

    def lock(self, subject: str, until: float) -> None:
        self._execute(
            "UPDATE blitnoi_auth_counters SET locked_until = :until "
            "WHERE subject = :subject",
            subject=subject,
            until=until,
        )

    def clear_counter(self, subject: str) -> None:
        self._execute(
            "DELETE FROM blitnoi_auth_counters WHERE subject = :subject",
            subject=subject,
        )

    # Housekeeping.

    def purge(self, now: float) -> None:
        with self._transaction() as transaction:
            self._run(
                transaction,
                "DELETE FROM blitnoi_auth_sign_ins WHERE expires_at <= :now",
                {"now": now},
            )
            self._run(
                transaction,
                "DELETE FROM blitnoi_auth_links WHERE expires_at <= :now OR used = 1",
                {"now": now},
            )
            self._run(
                transaction,
                "DELETE FROM blitnoi_auth_counters "
                "WHERE window_start <= :idle AND locked_until <= :now",
                {"now": now, "idle": now - _COUNTER_IDLE_SECONDS},
            )


class SqliteStore(_SqlStore):
    """The default store: a file, through Python's `sqlite3`, for one
    server. `":memory:"` keeps it in the process, as tests do."""

    _integrity_errors = (sqlite3.IntegrityError,)

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self._path = str(path)
        self._lock = threading.RLock()
        if self._path != ":memory:":
            file = Path(self._path)
            file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not file.exists():
                # Made with its mode, rather than made then restricted.
                os.close(os.open(file, os.O_CREAT | os.O_WRONLY, 0o600))
        self._connection = sqlite3.connect(
            self._path, check_same_thread=False, isolation_level=None, timeout=10
        )
        self._connection.row_factory = sqlite3.Row
        if self._path != ":memory:":
            self._connection.execute("PRAGMA journal_mode=WAL")
        self.migrate()

    def _query(self, sql: str, **parameters: Any) -> list[dict[str, Any]]:
        # Autocommit SELECTs do not reserve the writer lock. If called inside
        # a transaction they naturally share its snapshot and pending writes.
        with self._lock:
            return self._run(self._connection, sql, parameters)[0]

    @contextlib.contextmanager
    def _transaction(self) -> Generator[sqlite3.Connection]:
        with self._lock:
            if self._connection.in_transaction:
                # One transaction inside another: part of it.
                yield self._connection
                return
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                yield self._connection
            except BaseException:
                self._connection.execute("ROLLBACK")
                raise
            self._connection.execute("COMMIT")

    def _run(
        self, transaction: sqlite3.Connection, sql: str, parameters: Mapping[str, Any]
    ) -> tuple[list[dict[str, Any]], int]:
        cursor = transaction.execute(sql, dict(parameters))
        rows = [dict(row) for row in cursor.fetchall()] if cursor.description else []
        return rows, cursor.rowcount

    def location(self) -> str:
        return self._path

    def close(self) -> None:
        with self._lock:
            self._connection.close()


class SqlAlchemyStore(_SqlStore):
    """A store in any database SQLAlchemy reaches, which replicas share;
    needs the `sql` extra."""

    def __init__(self, url: str) -> None:
        import sqlalchemy  # noqa: PLC0415
        from sqlalchemy.exc import IntegrityError  # noqa: PLC0415

        self._text = sqlalchemy.text
        self._integrity_errors = (IntegrityError,)
        self._engine = sqlalchemy.create_engine(url, pool_pre_ping=True)
        self.migrate()

    @contextlib.contextmanager
    def _transaction(self) -> Generator[Any]:
        with self._engine.begin() as connection:
            yield connection

    def _run(
        self, transaction: Any, sql: str, parameters: Mapping[str, Any]
    ) -> tuple[list[dict[str, Any]], int]:
        result = transaction.execute(self._text(sql), dict(parameters))
        rows = [dict(row) for row in result.mappings()] if result.returns_rows else []
        return rows, result.rowcount

    def location(self) -> str:
        return self._engine.url.render_as_string(hide_password=True)

    def close(self) -> None:
        self._engine.dispose()
