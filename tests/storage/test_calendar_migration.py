"""Revision 0003 (calendar tables) upgrades every released database and backup."""

import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from alembic import command

from scribe.storage.database import Database, DataState
from scribe.storage.migrator import SCRIPT_LOCATION, connect, generation_revision, make_config
from tests.storage.fixtures import FIXTURES, RELEASES
from tests.storage.helpers import opened
from tests.storage.revisions import make_script_location
from tests.storage.test_alembic_open import Rows, copy_fixture, data, query, user_version
from tests.storage.test_restore_compat import data_root, stage, stamped
from tests.storage.test_restore_compat import user_version as backup_version

CALENDAR_TABLES = (
    "calendar_accounts",
    "calendar_watched",
    "meetings",
    "meeting_sources",
    "reminder_rules",
)
GENERATION_2 = "v0.2.0-generation-2"


def at_generation_2(db_dir: Path, tmp_path: Path) -> Path:
    """A database as generation 2 leaves it (jobs table, one job), made by the real revisions up
    to 0002 so that nothing of generation 3 is in it."""
    location = tmp_path / "gen2-revisions"
    versions = location / "versions"
    versions.mkdir(parents=True)
    for name in ("env.py", "script.py.mako"):
        shutil.copyfile(SCRIPT_LOCATION / name, location / name)
    for name in ("0001_baseline.py", "0002_jobs.py"):
        shutil.copyfile(SCRIPT_LOCATION / "versions" / name, versions / name)
    db_dir.mkdir(parents=True, exist_ok=True)
    path = db_dir / "scribe.db"
    db = Database(path, location)
    db.open()
    try:
        assert db.state is DataState.OK
        db.set("theme", "dark")
    finally:
        db.close()
    assert user_version(path) == 2
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(
            "INSERT INTO jobs (kind, payload, status, run_at, attempts, created_at, updated_at)"
            " VALUES ('x', '{}', 'queued', '2026-01-01T00:00:00+00:00', 0,"
            " '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
        )
        conn.commit()
    return path


def jobs(path: Path) -> Rows:
    return query(path, "SELECT * FROM jobs ORDER BY id")


def assert_calendar_tables_are_empty(path: Path) -> None:
    for table in CALENDAR_TABLES:
        assert query(path, f"SELECT count(*) FROM {table}") == [(0,)], table


@pytest.mark.parametrize("tag", [*RELEASES, GENERATION_2])
def test_released_database_gains_the_calendar_tables(tag: str, tmp_path: Path) -> None:
    db_dir = tmp_path / "db"
    if tag == GENERATION_2:
        path = at_generation_2(db_dir, tmp_path)
        before_jobs = jobs(path)
        copy_name, copy_version = "scribe.pre-v2.db", 2
    else:
        path = copy_fixture(tag, db_dir)
        before_jobs = None
        copy_name, copy_version = "scribe.pre-v1.db", 1
    before = data(path)
    db = opened(db_dir)
    try:
        assert db.state is DataState.OK
        assert db.get("theme") == "dark"
    finally:
        db.close()
    assert user_version(path) == 3
    assert query(path, "SELECT version_num FROM alembic_version") == [(generation_revision(3),)]
    assert data(path) == before
    if before_jobs is not None:
        assert jobs(path) == before_jobs
    assert_calendar_tables_are_empty(path)
    copy = db_dir / copy_name
    assert user_version(copy) == copy_version
    assert data(copy) == before
    assert not query(copy, "SELECT name FROM sqlite_master WHERE name = 'meetings'")


@pytest.mark.parametrize("tag", RELEASES)
def test_backup_of_each_release_restores(tag: str, tmp_path: Path) -> None:
    staging = stage(FIXTURES / tag / "backup.zip", data_root(tmp_path))
    database = staging / "db" / "scribe.db"
    assert backup_version(database) == 3
    assert stamped(database) == [(generation_revision(3),)]
    db = Database(database)
    try:
        db.open()
        assert db.state is DataState.OK
        assert db.get("theme") == "dark"
    finally:
        db.close()
    with closing(sqlite3.connect(database)) as conn:
        for table in CALENDAR_TABLES:
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,), table


def test_failing_migration_leaves_old_data(tmp_path: Path) -> None:
    db_dir = tmp_path / "db"
    path = copy_fixture("v0.1.1", db_dir)
    before = path.read_bytes()
    broken = make_script_location(
        tmp_path / "revs",
        ("CREATE TABLE jobs_stand_in(x)",),
        ("CREATE TABLE meetings(id TEXT)", "CREATE TABLE meetings(id TEXT)"),  # fails: exists
    )
    db = opened(db_dir, broken)
    assert db.state is DataState.UPGRADE_FAILED
    assert path.read_bytes() == before
    assert user_version(path) == 1


@pytest.fixture
def conn(tmp_path: Path):
    db = opened(tmp_path)
    db.close()
    with closing(sqlite3.connect(tmp_path / "scribe.db")) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        yield connection


def add_account(conn: sqlite3.Connection, account_id: str = "a1", address: str = "A@x.org") -> None:
    conn.execute(
        "INSERT INTO calendar_accounts (id, vendor_id, address, display_name, client_id,"
        " registration_source, state, state_changed_at, removing)"
        " VALUES (?, 'microsoft', ?, 'n', 'c', 'user', 'working', '2026-01-01T00:00:00+00:00', 0)",
        (account_id, address),
    )


def add_meeting(conn: sqlite3.Connection, meeting_id: str, dedupe_key: str = "k") -> None:
    conn.execute(
        "INSERT INTO meetings (id, dedupe_key, join_key, start_utc, end_utc, title,"
        " organiser_name, organiser_address, platform, marked_for_recording, marked_by, skipped,"
        " remind_state, updated_at) VALUES (?, ?, '', '2026-01-01T10:00:00+00:00',"
        " '2026-01-01T11:00:00+00:00', 't', 'o', 'o@x.org', 'none', 0, 'user', 0, 'pending',"
        " '2026-01-01T00:00:00+00:00')",
        (meeting_id, dedupe_key),
    )


def test_unique_keys_and_cascades(conn: sqlite3.Connection) -> None:
    add_account(conn)
    with pytest.raises(sqlite3.IntegrityError):  # same vendor, address in another case
        add_account(conn, "a2", "a@X.ORG")
    add_meeting(conn, "m1")
    with pytest.raises(sqlite3.IntegrityError):  # same dedupe key and start
        add_meeting(conn, "m2")
    add_meeting(conn, "m3", "other")
    conn.execute(
        "INSERT INTO reminder_rules (id, scope, key, action, created_at)"
        " VALUES ('r1', 'series', 'u', 'never', '2026-01-01T00:00:00+00:00')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO reminder_rules (id, scope, key, action, created_at)"
            " VALUES ('r2', 'series', 'u', 'always', '2026-01-01T00:00:00+00:00')"
        )
    source = "INSERT INTO meeting_sources (meeting_id, account_id, calendar_id, event_id) VALUES"
    conn.execute(f"{source} ('m1', 'a1', 'c', 'e1')")
    conn.execute(f"{source} ('m3', 'a1', 'c', 'e2')")
    conn.execute("DELETE FROM meetings WHERE id = 'm3'")
    assert conn.execute("SELECT event_id FROM meeting_sources").fetchall() == [("e1",)]
    conn.execute("DELETE FROM calendar_accounts WHERE id = 'a1'")
    assert conn.execute("SELECT count(*) FROM meeting_sources").fetchone() == (0,)
    assert conn.execute("SELECT count(*) FROM meetings").fetchone() == (1,)


def downgrade_to(path: Path, revision: str) -> None:
    """Runs Alembic's downgrade on the database file as `migrate` runs an upgrade."""
    with closing(sqlite3.connect(path, isolation_level=None)) as raw:
        config = make_config(raw)
        with connect(raw) as connection:
            raw.execute("BEGIN IMMEDIATE")
            try:
                connection.begin()
                config.attributes["connection"] = connection
                command.downgrade(config, revision)
                raw.execute("COMMIT")
            finally:
                if raw.in_transaction:
                    raw.execute("ROLLBACK")


def test_downgrade_to_generation_2_and_upgrade_again(tmp_path: Path) -> None:
    db_dir = tmp_path / "db"
    path = at_generation_2(db_dir, tmp_path)
    before_jobs, before = jobs(path), data(path)
    opened(db_dir).close()
    assert user_version(path) == 3
    copy = tmp_path / "copy.db"  # downgrade a copy, as a developer would
    shutil.copyfile(path, copy)
    downgrade_to(copy, generation_revision(2))
    assert user_version(copy) == 2
    assert query(copy, "SELECT version_num FROM alembic_version") == [(generation_revision(2),)]
    for table in CALENDAR_TABLES:
        assert not query(copy, f"SELECT name FROM sqlite_master WHERE name = '{table}'"), table
    assert not query(copy, "SELECT name FROM sqlite_master WHERE name LIKE '%calendar%'")
    assert jobs(copy) == before_jobs and data(copy) == before
    copy_dir = tmp_path / "again"
    copy_dir.mkdir()
    shutil.copyfile(copy, copy_dir / "scribe.db")
    db = opened(copy_dir)
    try:
        assert db.state is DataState.OK
    finally:
        db.close()
    assert user_version(copy_dir / "scribe.db") == 3
    assert_calendar_tables_are_empty(copy_dir / "scribe.db")
