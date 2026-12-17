"""Revision 0002 (jobs and schedules) upgrades every released database and backup."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from scribe.storage.database import Database, DataState
from scribe.storage.migrator import generation_revision, latest_generation
from tests.storage.fixtures import FIXTURES, RELEASES
from tests.storage.helpers import opened
from tests.storage.test_alembic_open import copy_fixture, data, query, user_version
from tests.storage.test_restore_compat import data_root, stage, stamped
from tests.storage.test_restore_compat import user_version as backup_version


@pytest.mark.parametrize("tag", RELEASES)
def test_released_database_gains_the_job_tables(tag: str, tmp_path: Path) -> None:
    db_dir = tmp_path / "db"
    path = copy_fixture(tag, db_dir)
    before = data(path)
    db = opened(db_dir)
    try:
        assert db.state is DataState.OK
        assert db.get("theme") == "dark"
    finally:
        db.close()
    # Opened with every revision: the jobs tables are generation 2, and later ones follow.
    assert user_version(path) == latest_generation()
    assert query(path, "SELECT version_num FROM alembic_version") == [
        (generation_revision(latest_generation()),)
    ]
    assert data(path) == before
    assert query(path, "SELECT count(*) FROM jobs") == [(0,)]
    assert query(path, "SELECT count(*) FROM job_schedules") == [(0,)]
    copy = db_dir / "scribe.pre-v1.db"
    assert user_version(copy) == 1
    assert data(copy) == before
    assert not query(copy, "SELECT name FROM sqlite_master WHERE name = 'jobs'")


def test_partial_unique_index_is_in_the_schema(tmp_path: Path) -> None:
    opened(tmp_path).close()
    (sql,) = query(
        tmp_path / "scribe.db",
        "SELECT sql FROM sqlite_master WHERE name = 'ux_jobs_schedule_run_at'",
    )[0]
    assert isinstance(sql, str) and "WHERE schedule_id IS NOT NULL" in sql


@pytest.mark.parametrize("tag", RELEASES)
def test_generation_one_backup_restores_and_upgrades(tag: str, tmp_path: Path) -> None:
    staging = stage(FIXTURES / tag / "backup.zip", data_root(tmp_path))
    database = staging / "db" / "scribe.db"
    assert backup_version(database) == latest_generation()
    assert stamped(database) == [(generation_revision(latest_generation()),)]
    db = Database(database)
    try:
        db.open()
        assert db.state is DataState.OK
        assert db.get("theme") == "dark"
    finally:
        db.close()
    with closing(sqlite3.connect(database)) as conn:
        assert conn.execute("SELECT count(*) FROM jobs").fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM job_schedules").fetchone() == (0,)
