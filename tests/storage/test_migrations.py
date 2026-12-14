"""Models, the Alembic baseline and the migrator (design D4-D8)."""

import importlib.util
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy.dialects import sqlite
from sqlalchemy.exc import DBAPIError

from scribe.storage.migrator import (
    SCRIPT_LOCATION,
    generation_revision,
    latest_generation,
    make_config,
    migrate,
)
from scribe.storage.models import FileRow, Setting
from tests.storage.fixtures import FIXTURES, RELEASES
from tests.storage.fixtures.v1_migrations import V1_STATEMENTS
from tests.storage.revisions import make_script_location

SchemaRow = tuple[str, str, str, str | None]


def _connect(path: Path | str) -> sqlite3.Connection:
    return sqlite3.connect(path, isolation_level=None)


@pytest.fixture
def memory() -> Iterator[sqlite3.Connection]:
    with closing(_connect(":memory:")) as conn:
        yield conn


def _schema(conn: sqlite3.Connection) -> list[SchemaRow]:
    rows = conn.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master"
        " WHERE tbl_name != 'alembic_version' ORDER BY type, name"
    ).fetchall()
    return [tuple(r) for r in rows]


def _version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def _has_alembic_table(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='alembic_version'"
    ).fetchone()
    return row is not None


def _data(conn: sqlite3.Connection) -> tuple[list[tuple[object, ...]], list[tuple[object, ...]]]:
    settings = conn.execute("SELECT * FROM settings ORDER BY key").fetchall()
    files = conn.execute("SELECT * FROM files ORDER BY id").fetchall()
    return settings, files


def _copy_fixture(tag: str, tmp_path: Path) -> Path:
    path = tmp_path / "scribe.db"
    shutil.copyfile(FIXTURES / tag / "scribe.db", path)
    return path


def test_baseline_statements_are_verbatim() -> None:
    path = SCRIPT_LOCATION / "versions" / "0001_baseline.py"
    spec = importlib.util.spec_from_file_location("baseline_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.STATEMENTS == V1_STATEMENTS


def test_fresh_migration_matches_the_released_schema(memory: sqlite3.Connection) -> None:
    migrate(memory, target=1)
    with closing(_connect(FIXTURES / "v0.1.1" / "scribe.db")) as released:
        expected = _schema(released)
    assert _schema(memory) == expected
    assert _version(memory) == 1
    assert _has_alembic_table(memory)


def test_each_revision_sets_the_next_generation(tmp_path: Path) -> None:
    loc = make_script_location(tmp_path, ("CREATE TABLE t2(x)",), ("CREATE TABLE t3(x)",))
    assert latest_generation(loc) == 3
    assert len(ScriptDirectory(str(loc)).get_heads()) == 1
    for n in range(1, latest_generation(loc) + 1):
        with closing(_connect(":memory:")) as conn:
            migrate(conn, loc, target=n)
            assert _version(conn) == n
            stamped = conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
            assert stamped == generation_revision(n, loc)


def test_real_chain_is_linear_and_counts_generations() -> None:
    script = ScriptDirectory(str(SCRIPT_LOCATION))
    assert len(script.get_heads()) == 1
    assert latest_generation() == len(list(script.walk_revisions()))
    assert generation_revision(1) == script.get_base()


def test_models_and_baseline_have_no_drift(memory: sqlite3.Connection) -> None:
    migrate(memory)
    command.check(make_config(memory))


def test_migrator_never_closes_the_connection(memory: sqlite3.Connection) -> None:
    migrate(memory)
    migrate(memory)
    assert memory.execute("SELECT 1").fetchone() == (1,)
    assert not memory.in_transaction


@pytest.mark.parametrize("tag", RELEASES)
def test_released_database_is_stamped_and_keeps_its_data(tag: str, tmp_path: Path) -> None:
    path = _copy_fixture(tag, tmp_path)
    with closing(_connect(path)) as conn:
        before = _data(conn)
        schema = _schema(conn)
        migrate(conn, target=1)
        assert _data(conn) == before
        assert _schema(conn) == schema
        assert conn.execute("SELECT version_num FROM alembic_version").fetchall() == [
            (generation_revision(1),)
        ]
        assert _version(conn) == 1
    stamped = path.read_bytes()
    with closing(_connect(path)) as conn:
        migrate(conn, target=1)
    assert path.read_bytes() == stamped


def test_failing_revision_rolls_back(tmp_path: Path) -> None:
    loc = make_script_location(tmp_path / "revs", ("CREATE TABLE extra(x)", "NOT SQL"))
    path = _copy_fixture("v0.1.1", tmp_path)
    with closing(_connect(path)) as conn:
        before = (_schema(conn), _version(conn), _data(conn))
        with pytest.raises(DBAPIError):
            migrate(conn, loc)
        assert not conn.in_transaction
        assert (_schema(conn), _version(conn), _data(conn)) == before
        assert not _has_alembic_table(conn)
    with closing(_connect(path)) as conn:
        assert (_schema(conn), _version(conn), _data(conn)) == before
        assert not _has_alembic_table(conn)


def test_models_match_columns() -> None:
    engine = sa.create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            for statement in V1_STATEMENTS:
                conn.exec_driver_sql(statement)
        inspector = sa.inspect(engine)
        for model in (Setting, FileRow):
            table = model.__table__
            assert isinstance(table, sa.Table)
            released = {c["name"]: c for c in inspector.get_columns(table.name)}
            assert set(released) == set(table.columns.keys())
            released_pk = inspector.get_pk_constraint(table.name)["constrained_columns"]
            assert released_pk == [c.name for c in table.primary_key.columns]
            for column in table.columns:
                assert column.nullable == released[column.name]["nullable"], column.name
                assert column.type.compile(dialect=sqlite.dialect()) == str(
                    released[column.name]["type"]
                )
        files = FileRow.__table__
        assert isinstance(files, sa.Table)
        released_unique = {
            tuple(u["column_names"]) for u in inspector.get_unique_constraints("files")
        }
        model_unique = {
            tuple(c.name for c in con.columns)
            for con in files.constraints
            if isinstance(con, sa.UniqueConstraint)
        } | {(c.name,) for c in files.columns if c.unique}
        assert released_unique == model_unique == {("path",)}
    finally:
        engine.dispose()


@pytest.mark.parametrize("problem", ["transaction", "isolation_level"])
def test_migrate_refuses_a_caller_transaction(tmp_path: Path, problem: str) -> None:
    path = _copy_fixture("v0.1.1", tmp_path)
    if problem == "transaction":
        conn = _connect(path)
        conn.execute("BEGIN")
        conn.execute("INSERT INTO settings VALUES ('callers', '1')")
    else:
        conn = sqlite3.connect(path)  # the driver's default: it opens transactions itself
    with closing(conn):
        with pytest.raises(RuntimeError):
            migrate(conn)
        assert not _has_alembic_table(conn)
        if problem == "transaction":
            # The caller's transaction and its write are still there.
            assert conn.in_transaction
            assert conn.execute("SELECT value FROM settings WHERE key = 'callers'").fetchone()


def test_a_merge_in_the_revisions_is_refused(tmp_path: Path) -> None:
    loc = make_script_location(tmp_path, ("CREATE TABLE t2(x)",))
    base = generation_revision(2, loc)
    template = (
        "revision = {rev!r}\ndown_revision = {down!r}\nbranch_labels = None\ndepends_on = None\n\n"
        "def upgrade() -> None:\n    pass\n\n\ndef downgrade() -> None:\n    pass\n"
    )
    for rev, down in (("003a", base), ("003b", base), ("0004", ("003a", "003b"))):
        (loc / "versions" / f"{rev}_merge.py").write_text(
            template.format(rev=rev, down=down), encoding="utf-8"
        )
    assert len(ScriptDirectory(str(loc)).get_heads()) == 1
    with pytest.raises(RuntimeError, match="one chain"):
        latest_generation(loc)
