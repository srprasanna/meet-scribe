"""Runs the Alembic revisions on a live `sqlite3` connection (design D4, D5, D7, D8).

The schema generation is `PRAGMA user_version`: one revision is one generation, counted along the
linear chain from the baseline (generation 1). Every revision sets `user_version` itself.

Alembic's SQLite support does not put DDL in a transaction, so `migrate` owns it: `BEGIN IMMEDIATE`,
stamp and upgrade, `COMMIT`; any failure rolls everything back and the database is as it was.
"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, create_engine
from sqlalchemy.pool import StaticPool

SCRIPT_LOCATION: Path = Path(__file__).parent / "migrations"


def _chain(script_location: Path) -> list[str]:
    """Revision ids from the baseline (generation 1) to the head.

    Raises `RuntimeError` unless the revisions form one linear chain: one head, and every revision
    with a single parent (no merge), so that position in the chain is the generation.
    """
    script = ScriptDirectory(str(script_location))
    heads = script.get_heads()
    if len(heads) != 1:
        raise RuntimeError(f"revisions must form one chain, found heads {heads}")
    revisions = list(script.walk_revisions())
    for rev in revisions:
        if isinstance(rev.down_revision, (tuple, list)):
            raise RuntimeError(
                f"revisions must form one chain, {rev.revision} merges {rev.down_revision}"
            )
    chain = [rev.revision for rev in revisions]
    chain.reverse()
    return chain


def latest_generation(script_location: Path = SCRIPT_LOCATION) -> int:
    """The schema generation the newest revision creates."""
    return len(_chain(script_location))


def generation_revision(generation: int, script_location: Path = SCRIPT_LOCATION) -> str:
    """The revision id that brings the schema to `generation` (1-based)."""
    chain = _chain(script_location)
    if not 1 <= generation <= len(chain):
        raise ValueError(f"no revision for schema generation {generation}")
    return chain[generation - 1]


def make_config(conn: sqlite3.Connection, script_location: Path = SCRIPT_LOCATION) -> Config:
    """An in-memory Alembic config (no `alembic.ini`) whose `env.py` runs on `conn`.

    For commands that do not change the schema, such as `check`. Upgrades go through `migrate`,
    which owns the transaction.
    """
    config = Config()
    # Options go through ConfigParser interpolation: a `%` in the path (the frozen core's revisions
    # are under the user's temporary folder) must be escaped.
    config.set_main_option("script_location", str(script_location).replace("%", "%%"))
    config.attributes["connection"] = conn
    return config


@contextmanager
def connect(conn: sqlite3.Connection) -> Iterator[Connection]:
    """A SQLAlchemy connection over `conn` that never closes `conn`.

    `StaticPool` hands out `conn` itself, and with `pool_reset_on_return=None` giving it back does
    nothing to it. The engine is not disposed, since that would close `conn`; it holds nothing else.
    """
    engine = create_engine(
        "sqlite://",
        creator=lambda: conn,
        poolclass=StaticPool,
        pool_reset_on_return=None,
        hide_parameters=True,  # values can be the user's data; errors are reported and logged
    )
    with engine.connect() as connection:
        yield connection


def migrate(
    conn: sqlite3.Connection,
    script_location: Path = SCRIPT_LOCATION,
    target: int | None = None,
) -> None:
    """Brings the database on `conn` (opened with `isolation_level=None`) to `target` or the head.

    A database made by the hand-written migrations of v0.1.x (`user_version >= 1`, no
    `alembic_version` table) is first stamped with the revision of its generation (D8). All of it
    happens in one `BEGIN IMMEDIATE` transaction; on any exception it is rolled back and the
    exception re-raised, leaving `conn` open and the database unchanged.

    Raises `RuntimeError`, touching nothing, if `conn` has a transaction open or does not leave
    transactions to its caller (`isolation_level` not None): rolling back on failure would
    otherwise end the caller's transaction too.
    """
    if conn.isolation_level is not None:
        raise RuntimeError("migrate needs a connection opened with isolation_level=None")
    if conn.in_transaction:
        raise RuntimeError("migrate cannot run inside an open transaction")
    revision = "head" if target is None else generation_revision(target, script_location)
    config = make_config(conn, script_location)
    with connect(conn) as connection:
        # Connecting first: SQLAlchemy's first-connect initialisation ends with a rollback, which
        # must not land inside our transaction.
        conn.execute("BEGIN IMMEDIATE")
        try:
            # Mark the SQLAlchemy connection as in a transaction (pysqlite emits nothing for it),
            # so Alembic treats it as external and never commits on its own.
            connection.begin()
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            tracked = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='alembic_version'"
            ).fetchone()
            if version >= 1 and tracked is None:
                script = ScriptDirectory(str(script_location))
                MigrationContext.configure(connection).stamp(
                    script, generation_revision(version, script_location)
                )
            config.attributes["connection"] = connection
            command.upgrade(config, revision)
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
