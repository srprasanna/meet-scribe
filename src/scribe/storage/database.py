"""The app's one SQLite database (design D1, D10).

A database that cannot be used is a state, not an exception: the core still serves and reports it.
Secrets are never stored here.
"""

import json
import os
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from enum import StrEnum
from pathlib import Path
from typing import Any

from scribe.core.ports import DataUnavailable
from scribe.storage.migrations import MIGRATIONS


class DataState(StrEnum):
    OK = "ok"
    UNWRITABLE = "unwritable"
    NEWER = "newer"
    DAMAGED = "damaged"
    UPGRADE_FAILED = "upgradeFailed"


class Database:
    """Implements `SettingsStore`. One connection, shared by all threads behind a lock."""

    def __init__(self, path: Path | None, migrations: Sequence[Sequence[str]] = MIGRATIONS) -> None:
        """`path` is None when there is no data folder."""
        self.path = path
        self._migrations = migrations
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self.state = DataState.UNWRITABLE
        self.problem: str | None = "The database is not open."

    def open(self) -> None:
        """Creates or upgrades the database. Never raises: see `state` and `problem`."""
        with self._lock:
            self.close()
            path = self.path
            if path is None:
                self.mark_unwritable("There is no data folder.")
                return
            conn = None
            upgrading = False
            try:
                if _present(path):
                    # SQLite opens a read-only file and fails only at the first write. Checked
                    # before connecting: closing any handle drops SQLite's locks on Linux.
                    with path.open("r+b"):
                        pass
                else:
                    self._create(path)
                conn = _connect(path)
                version = _version(conn)
                if version < len(self._migrations):
                    upgrading = True
                    if version:
                        _copy(conn, path.with_name(f"{path.stem}.pre-v{version}.db"))
                    _migrate(conn, self._migrations)
            except Exception as error:
                if conn:
                    conn.close()  # rolls back an unfinished migration
                self._report(path, error, upgrading)
                return
            self._conn = conn
            self.state, self.problem = DataState.OK, None

    def close(self) -> None:
        """Lets go of the file. `state` and `problem` still say what `open` found, so a closed
        database can read OK; every operation raises `DataUnavailable` until it is opened again.
        """
        with self._lock:
            if self._conn:
                self._conn.close()
                self._conn = None

    def mark_unwritable(self, problem: str) -> None:
        with self._lock:
            self.close()
            self.state, self.problem = DataState.UNWRITABLE, problem

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Commits when the block ends, or rolls back if it raises. Cannot be nested."""
        with self._lock:
            conn = self._usable()
            conn.execute("BEGIN")
            try:
                yield conn
                conn.execute("COMMIT")
            finally:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")

    def snapshot(self, dest: Path) -> None:
        """Writes a consistent copy to `dest`, which appears only once it is complete."""
        with self._lock:
            conn = self._usable()
            # SQLite would wait for ever for the transaction's own writes.
            if conn.in_transaction:
                raise RuntimeError("A snapshot cannot be taken inside a transaction")
            _copy(conn, dest)

    def get(self, key: str) -> Any | None:
        with self.transaction() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return None if row is None else json.loads(row[0])

    def set(self, key: str, value: Any) -> None:
        text = json.dumps(value, allow_nan=False)
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, text),
            )

    def delete(self, key: str) -> None:
        with self.transaction() as conn:
            conn.execute("DELETE FROM settings WHERE key = ?", (key,))

    def _usable(self) -> sqlite3.Connection:
        if self.state is not DataState.OK or self._conn is None:
            raise DataUnavailable(self.problem or "The database is not open.")
        return self._conn

    def _create(self, path: Path) -> None:
        # Built under another name, so an interrupted first run never leaves an empty database.
        new = path.with_name(path.name + ".new")
        _remove(new)
        with closing(_connect(new)) as conn:
            _migrate(conn, self._migrations)
        os.replace(new, path)

    def _report(self, path: Path, error: Exception, upgrading: bool) -> None:
        if upgrading:
            self.state = DataState.UPGRADE_FAILED
            self.problem = (
                f"Could not upgrade the database {path}, which was left as it was: {error}"
            )
        elif isinstance(error, sqlite3.DatabaseError) and not isinstance(
            error, sqlite3.OperationalError
        ):
            self.state = DataState.DAMAGED
            self.problem = f"The database {path} is damaged: {error}"
        else:
            self.mark_unwritable(f"Cannot use the database {path}: {error}")


def _present(path: Path) -> bool:
    """False only when there is certainly nothing at `path`; otherwise an error is raised.

    Not `exists()`, which is also False when the file cannot be examined or is a dangling link:
    a new database would then replace the user's data.
    """
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _connect(path: Path) -> sqlite3.Connection:
    # isolation_level=None: transactions are begun and ended only where this module says so.
    return sqlite3.connect(path, isolation_level=None, check_same_thread=False)


def _version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def _migrate(conn: sqlite3.Connection, migrations: Sequence[Sequence[str]]) -> None:
    """All pending steps and the new version, or nothing. On failure, close the connection."""
    conn.execute("BEGIN IMMEDIATE")
    for step in migrations[_version(conn) :]:
        for statement in step:
            conn.execute(statement)
    conn.execute(f"PRAGMA user_version = {len(migrations)}")
    conn.execute("COMMIT")


def _remove(path: Path) -> None:
    """Removes a database file of ours that was never completed, with its journal."""
    path.unlink(missing_ok=True)
    path.with_name(path.name + "-journal").unlink(missing_ok=True)


def _copy(conn: sqlite3.Connection, dest: Path) -> None:
    partial = dest.with_name(dest.name + ".partial")
    _remove(partial)
    try:
        with closing(sqlite3.connect(partial)) as target:
            conn.backup(target)
        os.replace(partial, dest)
    finally:
        _remove(partial)
