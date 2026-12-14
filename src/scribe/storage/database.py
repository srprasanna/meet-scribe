"""The app's one SQLite database (design D1, D7, D8, D10, D12).

A database that cannot be used is a state, not an exception: the core still serves and reports it.
Secrets are never stored here.
"""

import json
import os
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from enum import StrEnum
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, create_engine, delete, event
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from scribe.core.ports import DataUnavailable
from scribe.storage.migrator import SCRIPT_LOCATION, latest_generation, migrate
from scribe.storage.models import Setting

_FILE_MANAGER_FILES = frozenset({"desktop.ini", ".directory", "thumbs.db", ".ds_store"})


class DataState(StrEnum):
    OK = "ok"
    UNWRITABLE = "unwritable"
    NEWER = "newer"
    DAMAGED = "damaged"
    UPGRADE_FAILED = "upgradeFailed"


class Database:
    """Implements `SettingsStore`. One connection, shared by all threads behind a lock.

    SQLAlchemy sits on top of that connection (D1): the engine's `StaticPool` hands out the very
    `sqlite3` connection that `transaction()` and `snapshot()` use, so there is still only one.
    """

    def __init__(self, path: Path | None, script_location: Path = SCRIPT_LOCATION) -> None:
        """`path` is None when there is no data folder. `script_location` is the folder of
        Alembic revisions; tests pass one with more generations.
        """
        self.path = path
        self._script_location = script_location
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._engine: Engine | None = None
        self.state = DataState.UNWRITABLE
        self.problem: str | None = "The database is not open."

    def open(self, after_deletion: bool = False) -> None:
        """Creates or upgrades the database to the latest revision. Never raises: see `state` and
        `problem`. The only place that migrates (D12).

        With `after_deletion`, the user having deleted all data, a new database is made even if
        some of the old files could not be removed.
        """
        with self._lock:
            self.close()
            path = self.path
            if path is None:
                self.mark_unwritable("There is no data folder.")
                return
            conn = None
            upgrading = False
            try:
                latest = latest_generation(self._script_location)
                if present(path):
                    refusal = _examine(path, latest)
                elif left := _leftover(path, after_deletion):
                    refusal = _damaged(path, f"it is missing, but {left.name} is still there")
                else:
                    refusal = None
                    self._create(path)
                if refusal:
                    self.state, self.problem = refusal
                    return
                conn = _connect(path)
                version = _version(conn)
                if version < latest:
                    upgrading = True
                    _copy(conn, path.with_name(f"{path.stem}.pre-v{version}.db"))
                # Also when current: a database from v0.1.x is stamped with its revision (D8).
                migrate(conn, self._script_location)
            except Exception as error:
                if conn:
                    conn.close()  # rolls back an unfinished migration
                self._report(path, error, upgrading)
                return
            self._attach(conn)
            self.state, self.problem = DataState.OK, None

    def close(self) -> None:
        """Lets go of the file. `state` and `problem` still say what `open` found, so a closed
        database can read OK; every operation raises `DataUnavailable` until it is opened again.
        """
        with self._lock:
            if self._engine:
                self._engine.dispose()  # closes the connection the pool holds
                self._engine = None
            if self._conn:
                self._conn.close()
                self._conn = None

    def close_connection_cache(self) -> None:
        """Reconnects without checking the file again, so the next read comes from disk."""
        with self._lock:
            self._usable()
            self.close()
            if self.path:
                try:
                    self._attach(_connect(self.path))
                except sqlite3.Error as error:
                    raise DataUnavailable(
                        f"Cannot use the database {self.path}: {error}"
                    ) from error

    def mark_unwritable(self, problem: str) -> None:
        with self._lock:
            self.close()
            self.state, self.problem = DataState.UNWRITABLE, problem

    def mark_damaged(self, problem: str) -> None:
        with self._lock:
            self.close()
            self.state, self.problem = DataState.DAMAGED, problem

    @contextmanager
    def locked(self) -> Iterator[None]:
        """Keeps other threads out until the block ends, for work that must see one moment."""
        with self._lock:
            yield

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Commits when the block ends, or rolls back if it raises. Cannot be nested."""
        with self._lock, self._watching_for_damage() as conn:
            conn.execute("BEGIN")
            try:
                yield conn
                conn.execute("COMMIT")
            finally:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")

    @contextmanager
    def session(self) -> Iterator[Session]:
        """A short ORM session: commits when the block ends, or rolls back if it raises, and is
        closed before this returns. Holds the lock throughout. Cannot be nested in `transaction()`.
        """
        with self._lock, self._watching_for_damage() as conn:
            if conn.in_transaction:
                raise RuntimeError("A session cannot be opened inside a transaction")
            assert self._engine is not None  # attached with the connection
            with Session(self._engine) as session, session.begin():
                yield session

    def snapshot(self, dest: Path) -> None:
        """Writes a consistent copy to `dest`, which appears only once it is complete."""
        with self._lock, self._watching_for_damage() as conn:
            # SQLite would wait for ever for the transaction's own writes.
            if conn.in_transaction:
                raise RuntimeError("A snapshot cannot be taken inside a transaction")
            _copy(conn, dest)

    def get(self, key: str) -> Any | None:
        with self.session() as session:
            row = session.get(Setting, key)
            text = None if row is None else row.value
        return None if text is None else json.loads(text)

    def set(self, key: str, value: Any) -> None:
        # Before the session, so that a refused value writes nothing.
        text = json.dumps(value, allow_nan=False)
        upsert = insert(Setting).values(key=key, value=text)
        upsert = upsert.on_conflict_do_update(
            index_elements=[Setting.key], set_={"value": upsert.excluded.value}
        )
        with self.session() as session:
            session.execute(upsert)

    def delete(self, key: str) -> None:
        with self.session() as session:
            session.execute(delete(Setting).where(Setting.key == key))

    def _attach(self, conn: sqlite3.Connection) -> None:
        """Makes `conn` the one connection, with an engine on top of it. Hold the lock."""
        # Only `conn`, ever: `StaticPool` calls the creator once, and nothing else may connect.
        # hide_parameters: values can be the user's data, and errors are reported and logged.
        engine = create_engine(
            "sqlite://", creator=lambda: conn, poolclass=StaticPool, hide_parameters=True
        )
        event.listen(engine, "begin", _begin)
        self._conn, self._engine = conn, engine

    def _usable(self) -> sqlite3.Connection:
        if self.state is not DataState.OK or self._conn is None:
            raise DataUnavailable(self.problem or "The database is not open.")
        return self._conn

    @contextmanager
    def _watching_for_damage(self) -> Iterator[sqlite3.Connection]:
        """The connection. Damage met while using it stops all further use. Hold the lock."""
        conn = self._usable()
        try:
            yield conn
        except (sqlite3.DatabaseError, DBAPIError) as error:
            driver_error = _driver_error(error)
            if not _is_damage(driver_error) or self.path is None:
                # Callers see the driver's own error, as before SQLAlchemy was underneath.
                if driver_error is error:
                    raise
                raise driver_error from error
            self.close()
            self.state, self.problem = _damaged(self.path, driver_error)
            raise DataUnavailable(self.problem) from error

    def _create(self, path: Path) -> None:
        # Built under another name, so an interrupted first run never leaves an empty database.
        new = path.with_name(path.name + ".new")
        _remove(new)
        with closing(_connect(new, "rwc")) as conn:
            migrate(conn, self._script_location)
        os.replace(new, path)

    def _report(self, path: Path, error: Exception, upgrading: bool) -> None:
        # The driver's own words, as before SQLAlchemy: its wrapper adds the SQL and a web link.
        reason = _driver_error(error)
        if _is_damage(error):
            self.state, self.problem = _damaged(path, reason)
        elif upgrading:
            self.state = DataState.UPGRADE_FAILED
            self.problem = (
                f"Could not upgrade the database {path}, which was left as it was: {reason}"
            )
        else:
            self.mark_unwritable(f"Cannot use the database {path}: {reason}")


def _begin(connection: Connection) -> None:
    """The connection leaves transactions to us (`isolation_level=None`), so SQLAlchemy's must be
    begun explicitly: the documented pysqlite recipe.
    """
    connection.exec_driver_sql("BEGIN")


def _driver_error(error: BaseException) -> BaseException:
    """The `sqlite3` error under a SQLAlchemy one, or `error` itself."""
    if isinstance(error, DBAPIError) and isinstance(error.orig, sqlite3.Error):
        return error.orig
    return error


def _is_damage(error: BaseException) -> bool:
    """Not every `DatabaseError` is: a refused row, a lock or a full disk leaves the file sound."""
    code: int = getattr(_driver_error(error), "sqlite_errorcode", 0)
    return code & 0xFF in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


def _damaged(path: Path, reason: object) -> tuple[DataState, str]:
    return DataState.DAMAGED, f"The database {path} is damaged: {reason}"


def _newer(path: Path) -> tuple[DataState, str]:
    return DataState.NEWER, (
        f"The data in {path} was written by a newer version of the app. Update the app to use it."
    )


def _examine(path: Path, latest: int) -> tuple[DataState, str] | None:
    """Why the existing database must not be used, or None.

    Writes nothing, except that SQLite undoes an interrupted write to data that is not newer.
    """
    # The header is read directly, so that newer data is never opened by SQLite. The handle is
    # closed before SQLite opens the file: closing any handle drops SQLite's locks on Linux.
    with path.open("rb") as file:
        header = file.read(100)
    # SQLite would take an empty file, or a nearly empty one, for a new database.
    if len(header) < 100 or not header.startswith(b"SQLite format 3\0"):
        return _damaged(path, "it is not a database")
    if int.from_bytes(header[60:64], "big") > latest:  # `user_version`
        return _newer(path)
    # SQLite opens a read-only file and fails only at the first write.
    with path.open("r+b"):
        pass
    if present(path.with_name(path.name + "-journal")):
        with closing(_connect(path)) as conn:
            _version(conn)  # the first read undoes the interrupted write
    with closing(_connect(path, "ro")) as conn:
        version = _version(conn)
        if version > latest:  # the header is behind when there is a write-ahead log
            return _newer(path)
        if version < 1:
            return _damaged(path, "it has no schema version")
        if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            return _damaged(path, "it failed its integrity check")
    return None


def _leftover(path: Path, after_deletion: bool) -> Path | None:
    """Something showing that the database now missing from `path` existed, or None.

    As with `present`, anything that cannot be examined raises.
    """
    # SQLite could replay these into a new database, or discard them.
    for suffix in ("-journal", "-wal"):
        if present(other := path.with_name(path.name + suffix)):
            return other
    if after_deletion:
        return None
    for entry in path.parent.iterdir():  # not `glob()`, which hides errors
        if entry.name.startswith(f"{path.stem}.pre-v") and entry.suffix == ".db":
            return entry
    files = path.parent.parent / "files"
    if present(files) and not all(_is_stray(entry.name) for entry in files.iterdir()):
        return files
    return None


def _is_stray(name: str) -> bool:
    """Whether a file in `files/` is no sign of lost data: our own write probe, which can be left
    behind, or what a file manager adds.
    """
    name = name.lower()
    return name.startswith(".probe-") or name in _FILE_MANAGER_FILES


def present(path: Path) -> bool:
    """False only when there is certainly nothing at `path`; otherwise an error is raised.

    Not `exists()`, which is also False when the file cannot be examined or is a dangling link:
    a new database would then replace the user's data.
    """
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _connect(path: Path, mode: str = "rw") -> sqlite3.Connection:
    """Creates the file only with mode "rwc": a database that has gone is not replaced."""
    uri = path.absolute().as_uri()
    if not uri.startswith("file:///"):  # a network share, whose server SQLite wants in the path
        uri = uri.replace("file://", "file:////", 1)
    # isolation_level=None: transactions are begun and ended only where this module says so.
    return sqlite3.connect(
        f"{uri}?mode={mode}", uri=True, isolation_level=None, check_same_thread=False
    )


def _version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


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
