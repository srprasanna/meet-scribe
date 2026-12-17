"""`Database.open` on Alembic revisions: released data is adopted, upgraded or refused."""

import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from scribe.core.ports import DataUnavailable
from scribe.storage.database import Database, DataState
from scribe.storage.migrator import generation_revision, latest_generation
from tests.storage.fixtures import FIXTURES, RELEASES
from tests.storage.helpers import opened
from tests.storage.revisions import make_script_location

Rows = list[tuple[object, ...]]


def query(path: Path, sql: str) -> Rows:
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute(sql).fetchall()


def user_version(path: Path) -> object:
    return query(path, "PRAGMA user_version")[0][0]


def has_alembic_table(path: Path) -> bool:
    return bool(
        query(path, "SELECT 1 FROM sqlite_master WHERE type='table' AND name='alembic_version'")
    )


def data(path: Path) -> tuple[Rows, Rows]:
    return (
        query(path, "SELECT * FROM settings ORDER BY key"),
        query(path, "SELECT * FROM files ORDER BY id"),
    )


def copy_fixture(tag: str, db_dir: Path) -> Path:
    db_dir.mkdir(parents=True, exist_ok=True)
    path = db_dir / "scribe.db"
    shutil.copyfile(FIXTURES / tag / "scribe.db", path)
    return path


def generation_2(tmp_path: Path, *statements: str) -> Path:
    return make_script_location(tmp_path / "revs", statements or ("CREATE TABLE extra(x)",))


@pytest.mark.parametrize("tag", RELEASES)
def test_released_database_opens_intact_and_stamped(tag: str, tmp_path: Path) -> None:
    db_dir = tmp_path / "db"
    path = copy_fixture(tag, db_dir)
    before = data(path)
    db = opened(db_dir)
    try:
        assert db.state is DataState.OK and db.problem is None
        assert db.get("theme") == "dark"
        assert db.get("nested") == {"a": [1, 2]}
        assert db.get("unicode") == "café"
    finally:
        db.close()
    assert data(path) == before
    latest = latest_generation()
    assert query(path, "SELECT version_num FROM alembic_version") == [
        (generation_revision(latest),)
    ]
    assert user_version(path) == latest
    # Released data is generation 1: it was upgraded, after a copy of it was made.
    assert sorted(p.name for p in db_dir.iterdir()) == ["scribe.db", "scribe.pre-v1.db"]


def test_an_adopted_database_is_not_touched_on_reopen(tmp_path: Path) -> None:
    db_dir = tmp_path / "db"
    path = copy_fixture("v0.1.1", db_dir)
    opened(db_dir).close()
    adopted = path.read_bytes()
    again = opened(db_dir)
    assert again.state is DataState.OK
    again.close()
    assert path.read_bytes() == adopted


@pytest.mark.parametrize("tag", RELEASES)
def test_released_database_is_upgraded_on_open(tag: str, tmp_path: Path) -> None:
    db_dir = tmp_path / "db"
    path = copy_fixture(tag, db_dir)
    before = data(path)
    db = opened(db_dir, generation_2(tmp_path))
    assert db.state is DataState.OK
    db.close()
    assert user_version(path) == 2
    assert "extra" in {r[0] for r in query(path, "SELECT name FROM sqlite_master")}
    assert data(path) == before
    copy = db_dir / "scribe.pre-v1.db"
    assert user_version(copy) == 1
    assert not has_alembic_table(copy)
    assert data(copy) == before


def test_newer_generation_is_refused_untouched(tmp_path: Path) -> None:
    db_dir = tmp_path / "db"
    db_dir.mkdir()
    # One generation past the real latest.
    newer = make_script_location(
        tmp_path / "newer",
        ("CREATE TABLE extra(x)",),
        ("CREATE TABLE extra2(x)",),
        ("CREATE TABLE extra3(x)",),
    )
    assert latest_generation(newer) > latest_generation()
    opened(db_dir, newer).close()
    path = db_dir / "scribe.db"
    before = path.read_bytes()
    db = opened(db_dir)
    assert db.state is DataState.NEWER and db.problem
    with pytest.raises(DataUnavailable):
        db.get("k")
    assert path.read_bytes() == before

    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA user_version = 99")
    before = path.read_bytes()
    assert has_alembic_table(path)
    db = opened(db_dir)
    assert db.state is DataState.NEWER
    assert path.read_bytes() == before


def test_failing_revision_reports_upgrade_failed_and_leaves_the_database(tmp_path: Path) -> None:
    db_dir = tmp_path / "db"
    path = copy_fixture("v0.1.1", db_dir)
    before = path.read_bytes()
    bad = opened(db_dir, generation_2(tmp_path, "CREATE TABLE extra(x)", "NOT SQL"))
    assert bad.state is DataState.UPGRADE_FAILED
    assert bad.problem is not None and "upgrade" in bad.problem
    with pytest.raises(DataUnavailable):
        bad.set("k", 2)
    assert path.read_bytes() == before


def test_unknown_alembic_revision_is_reported_not_altered(tmp_path: Path) -> None:
    db_dir = tmp_path / "db"
    path = copy_fixture("v0.1.1", db_dir)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE alembic_version(version_num VARCHAR(32) NOT NULL PRIMARY KEY)")
        conn.execute("INSERT INTO alembic_version VALUES ('zzzz')")
        conn.execute(f"PRAGMA user_version = {latest_generation()}")  # nothing to upgrade
        conn.commit()
    before = path.read_bytes()
    db = opened(db_dir)
    assert db.state is DataState.UNWRITABLE and db.problem
    with pytest.raises(DataUnavailable):
        db.get("theme")
    assert path.read_bytes() == before


def test_alembic_version_without_a_schema_version_is_damaged(tmp_path: Path) -> None:
    db_dir = tmp_path / "db"
    db_dir.mkdir()
    path = db_dir / "scribe.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE alembic_version(version_num VARCHAR(32) NOT NULL PRIMARY KEY)")
        conn.commit()
    before = path.read_bytes()
    db = opened(db_dir)
    assert db.state is DataState.DAMAGED and db.problem
    assert path.read_bytes() == before


def test_a_hot_journal_on_a_released_database_is_replayed(tmp_path: Path) -> None:
    db_dir = tmp_path / "db"
    path = copy_fixture("v0.1.0", db_dir)
    before = data(path)
    script = f"""
import os, sqlite3
conn = sqlite3.connect({str(path)!r}, isolation_level=None)
conn.execute("PRAGMA cache_size = 1")
conn.execute("BEGIN")
for number in range(500):
    conn.execute("INSERT INTO settings VALUES (?, ?)", (f"lost{{number}}", "x" * 1000))
os._exit(1)
"""
    assert subprocess.run([sys.executable, "-c", script], timeout=60).returncode == 1
    assert (db_dir / "scribe.db-journal").exists()
    db = opened(db_dir)
    try:
        assert db.state is DataState.OK
        assert db.get("theme") == "dark" and db.get("lost0") is None
    finally:
        db.close()
    assert data(path) == before
    assert query(path, "SELECT version_num FROM alembic_version") == [
        (generation_revision(latest_generation()),)
    ]


@pytest.mark.parametrize("folder", ["a%b", "a%(here)s"])
def test_revisions_in_a_folder_with_a_percent_sign(tmp_path: Path, folder: str) -> None:
    """The frozen core's revisions are in the temp folder, whose path can hold `%`."""
    location = make_script_location(tmp_path / folder)
    db_dir = tmp_path / "db"
    db_dir.mkdir()
    db = opened(db_dir, location)
    assert db.state is DataState.OK and db.problem is None
    db.close()
    assert user_version(db_dir / "scribe.db") == 1


def test_data_folder_with_spaces_and_non_ascii(tmp_path: Path) -> None:
    db_dir = tmp_path / "données média"
    db_dir.mkdir()
    db = opened(db_dir)
    assert db.state is DataState.OK
    db.set("k", 1)
    db.close()
    again = opened(db_dir)
    assert again.state is DataState.OK and again.get("k") == 1
    again.close()


def test_database_recreated_after_deletion_is_at_the_latest_generation(tmp_path: Path) -> None:
    db_dir = tmp_path / "db"
    db_dir.mkdir()
    db = Database(db_dir / "scribe.db", generation_2(tmp_path))
    db.open(after_deletion=True)
    assert db.state is DataState.OK
    db.close()
    assert user_version(db_dir / "scribe.db") == 2


SQLALCHEMY_DETAIL = ("[SQL:", "[parameters", "sqlalche.me")


def test_upgrade_failure_is_reported_in_the_driver_s_words(tmp_path: Path) -> None:
    db_dir = tmp_path / "db"
    path = copy_fixture("v0.1.1", db_dir)
    bad = opened(db_dir, generation_2(tmp_path, "CREATE TABLE extra(x)", "NOT SQL"))
    assert bad.state is DataState.UPGRADE_FAILED and bad.problem is not None
    # As worded before SQLAlchemy was underneath: the sqlite3 error alone.
    assert bad.problem == (
        f'Could not upgrade the database {path}, which was left as it was: near "NOT": syntax error'
    )
    for detail in SQLALCHEMY_DETAIL:
        assert detail not in bad.problem


@pytest.mark.parametrize("operation", ["get", "set"])
def test_damage_found_while_running_is_reported_in_the_driver_s_words(
    tmp_path: Path, operation: str
) -> None:
    db = opened(tmp_path)
    db.set("secret-key", "secret-value" * 1000)
    db.close_connection_cache()
    content = (tmp_path / "scribe.db").read_bytes()
    (tmp_path / "scribe.db").write_bytes(content[:100] + b"\xff" * (len(content) - 100))
    with pytest.raises(DataUnavailable) as raised:
        if operation == "get":
            db.get("secret-key")
        else:
            db.set("secret-key", "other-secret")
    assert db.state is DataState.DAMAGED and db.problem
    assert db.problem.startswith(f"The database {tmp_path / 'scribe.db'} is damaged: ")
    assert "\n" not in db.problem
    for detail in (*SQLALCHEMY_DETAIL, "secret"):
        assert detail not in db.problem
        assert detail not in str(raised.value)
