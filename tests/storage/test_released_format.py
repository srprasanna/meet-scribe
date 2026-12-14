"""Characterises the released database and backup format against the current code."""

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from zipfile import ZipFile

import pytest

from scribe.storage.database import Database, DataState
from scribe.storage.migrations import MIGRATIONS
from scribe.storage.restore import stage_restore
from tests.fakes.recording import FakeRecording
from tests.storage.fixtures import FIXTURES, RELEASES
from tests.storage.fixtures.v1_migrations import V1_STATEMENTS


@pytest.mark.parametrize("tag", RELEASES)
def test_fixture_database_is_generation_1(tag: str) -> None:
    with closing(sqlite3.connect(FIXTURES / tag / "scribe.db")) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert tables == {"settings", "files"}


@pytest.mark.parametrize("tag", RELEASES)
def test_fixture_statements_match_current_migrations(tag: str) -> None:
    assert MIGRATIONS[0] == V1_STATEMENTS


@pytest.mark.parametrize("tag", RELEASES)
def test_current_code_opens_the_fixture_with_its_data(tag: str, tmp_path: Path) -> None:
    path = tmp_path / "scribe.db"
    shutil.copyfile(FIXTURES / tag / "scribe.db", path)
    db = Database(path)
    try:
        db.open()
        assert db.state is DataState.OK
        assert db.get("nested") == {"a": [1, 2]}
        assert db.get("theme") == "dark"
        assert db.get("unicode") == "café"
        with db.transaction() as conn:
            assert conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 2
    finally:
        db.close()


@pytest.mark.parametrize("tag", RELEASES)
def test_current_code_restores_the_fixture_backup(tag: str, tmp_path: Path) -> None:
    backup = FIXTURES / tag / "backup.zip"
    root = tmp_path / "data"
    root.mkdir()
    with ZipFile(backup) as archive:
        assert json.loads(archive.read("manifest.json"))["schema_version"] == 1
    staging = stage_restore(backup, root, DataState.OK, FakeRecording())
    db = Database(staging / "db" / "scribe.db")
    try:
        db.open()
        assert db.state is DataState.OK
    finally:
        db.close()
