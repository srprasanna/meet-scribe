"""Backups made by released versions and by this one restore through the Alembic revisions (D9)."""

import io
import json
import shutil
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from scribe.storage import restore
from scribe.storage.backup import create_backup
from scribe.storage.database import Database, DataState
from scribe.storage.files import FileStore
from scribe.storage.migrator import generation_revision, latest_generation
from scribe.storage.restore import RestoreRefused, stage_restore
from tests.fakes.recording import FakeRecording
from tests.storage.fixtures import FIXTURES, RELEASES
from tests.storage.helpers import opened
from tests.storage.revisions import make_script_location

FIXTURE_FILES = {"a.flac": b"first recording", "日本語.flac": b"second recording"}
# What the revisions create, as SQLite records it.
ALEMBIC_TABLE = (
    "CREATE TABLE alembic_version (\n\tversion_num VARCHAR(32) NOT NULL, \n"
    "\tCONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)\n)"
)


def data_root(tmp_path: Path) -> Path:
    root = tmp_path / "data"
    for folder in (root / "db", root / "files"):
        folder.mkdir(parents=True)
    return root


def stage(backup: Path, root: Path) -> Path:
    return stage_restore(backup, root, DataState.OK, FakeRecording())


def user_version(path: Path) -> int:
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("PRAGMA user_version").fetchone()[0]


def stamped(path: Path) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("SELECT version_num FROM alembic_version").fetchall()


def rewrite(
    source: Path,
    dest: Path,
    work: Path,
    database: Callable[[sqlite3.Connection], object] | None = None,
    **manifest_changes: object,
) -> Path:
    """A copy of the backup `source` at `dest`, its database or manifest changed."""
    with ZipFile(source) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    if database is not None:
        work.mkdir(parents=True, exist_ok=True)
        path = work / "scribe.db"
        path.write_bytes(entries["db/scribe.db"])
        with closing(sqlite3.connect(path)) as conn:
            database(conn)
            conn.commit()
        entries["db/scribe.db"] = path.read_bytes()
    if manifest_changes:
        manifest = json.loads(entries["manifest.json"]) | manifest_changes
        entries["manifest.json"] = json.dumps(manifest).encode()
    with ZipFile(dest, "w", ZIP_DEFLATED) as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return dest


def fresh_backup(tmp_path: Path) -> Path:
    root = data_root(tmp_path / "made-now")
    db = opened(root / "db")
    try:
        db.set("theme", "dark")
        files = FileStore(db, root / "files")
        files.add("recording", "a.flac", io.BytesIO(b"abc"))
        backup = tmp_path / "now.zip"
        assert create_backup(db, files, root, backup).ok
    finally:
        db.close()
    return backup


@pytest.mark.parametrize("tag", RELEASES)
def test_released_backups_restore(tag: str, tmp_path: Path) -> None:
    root = data_root(tmp_path)
    staging = stage(FIXTURES / tag / "backup.zip", root)
    database = staging / "db" / "scribe.db"
    db = Database(database)
    try:
        db.open()
        assert db.state is DataState.OK
        assert db.get("theme") == "dark" and db.get("unicode") == "café"
    finally:
        db.close()
    assert stamped(database) == [(generation_revision(1),)]
    assert user_version(database) == 1
    assert {p.name: p.read_bytes() for p in (staging / "files").iterdir()} == FIXTURE_FILES


def test_a_backup_made_now_keeps_the_manifest_meaning(tmp_path: Path) -> None:
    backup = fresh_backup(tmp_path)
    with ZipFile(backup) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        copy = Path(archive.extract("db/scribe.db", tmp_path / "unpacked"))
    assert manifest["schema_version"] == 1 == user_version(copy) == latest_generation()
    assert stamped(copy) == [(generation_revision(1),)]
    staging = stage(backup, data_root(tmp_path))
    assert (staging / "files" / "a.flac").read_bytes() == b"abc"


def test_a_released_backup_is_upgraded_on_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    location = make_script_location(tmp_path / "revs", ("CREATE TABLE later(x)",))
    monkeypatch.setattr(restore, "SCRIPT_LOCATION", location)
    staging = stage(FIXTURES / "v0.1.1" / "backup.zip", data_root(tmp_path))
    database = staging / "db" / "scribe.db"
    assert user_version(database) == 2
    assert stamped(database) == [(generation_revision(2, location),)]
    with closing(sqlite3.connect(database)) as conn:
        assert conn.execute("SELECT value FROM settings WHERE key = 'theme'").fetchone() == (
            '"dark"',
        )


@pytest.mark.parametrize(
    "statement",
    [
        "CREATE TABLE extra(x)",
        "CREATE TRIGGER t AFTER INSERT ON settings BEGIN DELETE FROM files; END",
        "CREATE TRIGGER alembic_version AFTER INSERT ON settings BEGIN DELETE FROM files; END",
        "CREATE TRIGGER t AFTER INSERT ON alembic_version BEGIN DELETE FROM files; END",
    ],
)
def test_schema_check_refuses_anything_added(statement: str, tmp_path: Path) -> None:
    root = data_root(tmp_path)
    backup = rewrite(
        fresh_backup(tmp_path),
        tmp_path / "changed.zip",
        tmp_path / "work",
        lambda conn: conn.execute(statement),
    )
    with pytest.raises(RestoreRefused, match="not a complete, readable backup"):
        stage(backup, root)
    assert not (root / "restore-staging").exists()


def add_alembic_version(table: str) -> Callable[[sqlite3.Connection], object]:
    def add(conn: sqlite3.Connection) -> None:
        conn.execute(table)
        conn.execute("INSERT INTO alembic_version VALUES (?)", (generation_revision(1),))

    return add


def test_schema_check_ignores_alembic_version_only(tmp_path: Path) -> None:
    shutil.copyfile(FIXTURES / "v0.1.1" / "backup.zip", tmp_path / "legacy.zip")
    backup = rewrite(
        tmp_path / "legacy.zip",
        tmp_path / "stamped.zip",
        tmp_path / "work",
        add_alembic_version(ALEMBIC_TABLE),
    )
    staging = stage(backup, data_root(tmp_path))
    assert stamped(staging / "db" / "scribe.db") == [(generation_revision(1),)]


def test_schema_check_refuses_another_alembic_version_table(tmp_path: Path) -> None:
    root = data_root(tmp_path)
    backup = rewrite(
        FIXTURES / "v0.1.1" / "backup.zip",
        tmp_path / "other.zip",
        tmp_path / "work",
        add_alembic_version(
            "CREATE TABLE alembic_version(version_num TEXT CHECK (version_num != ''))"
        ),
    )
    with pytest.raises(RestoreRefused, match="not a complete, readable backup"):
        stage(backup, root)


def test_newer_backup_is_refused(tmp_path: Path) -> None:
    newer = latest_generation() + 1
    root = data_root(tmp_path)
    by_manifest = rewrite(
        fresh_backup(tmp_path), tmp_path / "manifest.zip", tmp_path / "w1", schema_version=newer
    )
    with pytest.raises(RestoreRefused, match="newer version"):
        stage(by_manifest, root)
    by_database = rewrite(
        fresh_backup(tmp_path / "second"),
        tmp_path / "database.zip",
        tmp_path / "w2",
        lambda conn: conn.execute(f"PRAGMA user_version = {newer}"),
    )
    with pytest.raises(RestoreRefused, match="newer version"):
        stage(by_database, root)
    assert sorted(p.name for p in root.iterdir()) == ["db", "files"]
