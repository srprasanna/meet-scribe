"""Data that must be left alone: written by a newer version, damaged, or gone missing."""

import hashlib
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from scribe.core.ports import DataUnavailable
from scribe.storage.database import Database, DataState
from tests.storage.helpers import opened


def make_db(db_dir: Path, user_version: int) -> None:
    with closing(sqlite3.connect(db_dir / "scribe.db")) as conn:
        conn.execute("CREATE TABLE unknown(x)")
        conn.execute("INSERT INTO unknown VALUES ('theirs')")
        conn.execute(f"PRAGMA user_version = {user_version}")
        conn.commit()


def digest_tree(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): (
            hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "folder"
        )
        for path in root.rglob("*")
    }


def corrupt_pages_after_header(database: Path) -> None:
    content = database.read_bytes()
    database.write_bytes(content[:100] + b"\xff" * (len(content) - 100))


def run_and_die(script: str) -> None:
    assert subprocess.run([sys.executable, "-c", script], timeout=60).returncode == 1


def die_mid_write(db_dir: Path) -> None:
    """Another process dies after spilling part of a transaction into the database file."""
    run_and_die(f"""
import os, sqlite3
conn = sqlite3.connect({str(db_dir / "scribe.db")!r}, isolation_level=None)
conn.execute("PRAGMA cache_size = 1")
conn.execute("BEGIN")
for number in range(500):
    conn.execute("INSERT INTO settings VALUES (?, ?)", (f"lost{{number}}", "x" * 1000))
os._exit(1)
""")


def assert_refused(db: Database, state: DataState) -> None:
    assert db.state is state and db.problem
    assert db.path is not None and str(db.path) in db.problem
    # Not "nothing stored", which would look like a first run.
    with pytest.raises(DataUnavailable):
        db.get("k")
    with pytest.raises(DataUnavailable):
        db.set("k", 1)
    with pytest.raises(DataUnavailable):
        db.delete("k")


@pytest.mark.parametrize("version", [2, 99, -1])
def test_newer_is_untouched(tmp_path: Path, version: int) -> None:
    make_db(tmp_path, version)
    before = digest_tree(tmp_path)
    db = opened(tmp_path)
    assert_refused(db, DataState.NEWER)
    assert db.problem is not None and "newer version" in db.problem
    assert digest_tree(tmp_path) == before


def test_newer_read_only_data_is_still_called_newer(tmp_path: Path) -> None:
    make_db(tmp_path, 99)
    database = tmp_path / "scribe.db"
    database.chmod(stat.S_IREAD)
    try:
        assert opened(tmp_path).state is DataState.NEWER
    finally:
        database.chmod(stat.S_IREAD | stat.S_IWRITE)


def test_newer_data_with_an_unfinished_write_is_not_recovered(tmp_path: Path) -> None:
    opened(tmp_path).close()
    with closing(sqlite3.connect(tmp_path / "scribe.db")) as conn:
        conn.execute("PRAGMA user_version = 99")
    die_mid_write(tmp_path)
    before = digest_tree(tmp_path)
    assert "scribe.db-journal" in before
    assert opened(tmp_path).state is DataState.NEWER
    assert digest_tree(tmp_path) == before


def test_newer_version_still_in_the_write_ahead_log(tmp_path: Path) -> None:
    opened(tmp_path).close()
    run_and_die(f"""
import os, sqlite3
conn = sqlite3.connect({str(tmp_path / "scribe.db")!r}, isolation_level=None)
conn.execute("PRAGMA journal_mode = WAL")
conn.execute("PRAGMA user_version = 99")
os._exit(1)
""")
    before = digest_tree(tmp_path)
    assert "scribe.db-wal" in before
    assert opened(tmp_path).state is DataState.NEWER
    after = digest_tree(tmp_path)
    # The shared-memory index is scratch space that any reader rewrites.
    for tree in (before, after):
        tree.pop("scribe.db-shm", None)
    assert after == before


@pytest.mark.parametrize(
    "content",
    [b"garbage" * 100, b"", b"S", b"SQLite format 3\0"],
    ids=["garbage", "empty", "one-byte", "header-only"],
)
def test_damaged_is_reported_and_unchanged(tmp_path: Path, content: bytes) -> None:
    (tmp_path / "scribe.db").write_bytes(content)
    before = digest_tree(tmp_path)
    assert_refused(opened(tmp_path), DataState.DAMAGED)
    assert digest_tree(tmp_path) == before


@pytest.mark.parametrize("damage", ["pages", "truncated", "version zero", "free list"])
def test_a_damaged_database_is_found_at_startup(tmp_path: Path, damage: str) -> None:
    db = opened(tmp_path)
    db.set("k", "v" * 10000)
    db.close()
    database = tmp_path / "scribe.db"
    if damage == "pages":
        corrupt_pages_after_header(database)
    elif damage == "truncated":
        database.write_bytes(database.read_bytes()[:6000])
    elif damage == "version zero":  # we never leave a database without a version
        with closing(sqlite3.connect(database)) as conn:
            conn.execute("PRAGMA user_version = 0")
    else:  # everything reads, and only the integrity check notices
        content = database.read_bytes()
        free_pages = (7).to_bytes(4, "big")  # the header claims free pages that are not there
        database.write_bytes(content[:36] + free_pages + content[40:])
    before = digest_tree(tmp_path)
    assert_refused(opened(tmp_path), DataState.DAMAGED)
    assert digest_tree(tmp_path) == before


@pytest.mark.parametrize(
    "leftover",
    [
        "../files/meeting.flac",
        "scribe.pre-v1.db",
        "scribe.db-journal",
        "scribe.db-wal",
    ],
)
def test_missing_database_with_leftovers_is_damaged(tmp_path: Path, leftover: str) -> None:
    db_dir = tmp_path / "db"
    db_dir.mkdir()
    (tmp_path / "files").mkdir()
    (db_dir / leftover).resolve().write_bytes(b"x")
    before = digest_tree(tmp_path)
    assert_refused(opened(db_dir), DataState.DAMAGED)
    assert digest_tree(tmp_path) == before


def test_a_first_run_beside_an_empty_files_folder(tmp_path: Path) -> None:
    db_dir = tmp_path / "db"
    db_dir.mkdir()
    (tmp_path / "files").mkdir()
    (db_dir / "scribe.db.new").write_bytes(b"x")  # an interrupted first run
    assert opened(db_dir).state is DataState.OK


@pytest.mark.parametrize(
    "stray",
    [
        ".probe-0f3a",
        ".PROBE-0F3A",
        "desktop.ini",
        "Desktop.INI",
        ".directory",
        "thumbs.db",
        ".ds_store",
    ],
)
def test_stray_files_do_not_turn_a_first_run_into_damage(tmp_path: Path, stray: str) -> None:
    db_dir = tmp_path / "db"
    db_dir.mkdir()
    (tmp_path / "files").mkdir()
    (tmp_path / "files" / stray).write_bytes(b"x")
    assert opened(db_dir).state is DataState.OK


@pytest.mark.parametrize("name", ["probe-1", "desktop.ini.flac", "recordings"])
def test_anything_else_beside_stray_files_still_counts(tmp_path: Path, name: str) -> None:
    db_dir = tmp_path / "db"
    db_dir.mkdir()
    (tmp_path / "files").mkdir()
    for stray in (".probe-1", "desktop.ini", ".DS_Store"):
        (tmp_path / "files" / stray).write_bytes(b"x")
    (tmp_path / "files" / name).mkdir()
    assert_refused(opened(db_dir), DataState.DAMAGED)
    assert not (db_dir / "scribe.db").exists()


@pytest.mark.parametrize(
    ("method", "target"),
    [
        ("lstat", "db/scribe.db-journal"),
        ("lstat", "files"),
        ("iterdir", "db"),
        ("iterdir", "files"),
    ],
)
def test_leftovers_that_cannot_be_seen_are_not_taken_as_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, target: str
) -> None:
    db_dir = tmp_path / "db"
    db_dir.mkdir()
    (tmp_path / "files").mkdir()
    real = getattr(Path, method)

    def failing(path: Path) -> object:
        if path == tmp_path / target:
            raise PermissionError(13, "denied")
        return real(path)

    monkeypatch.setattr(Path, method, failing)
    db = opened(db_dir)
    assert db.state is DataState.UNWRITABLE and db.problem
    assert not (db_dir / "scribe.db").exists()


def test_a_dangling_files_link_is_not_taken_as_empty(tmp_path: Path) -> None:
    db_dir = tmp_path / "db"
    db_dir.mkdir()
    try:
        (tmp_path / "files").symlink_to(tmp_path / "unplugged", target_is_directory=True)
    except OSError as error:
        pytest.skip(f"cannot create a symbolic link: {error}")
    assert opened(db_dir).state is DataState.UNWRITABLE
    assert not (db_dir / "scribe.db").exists()


def test_hot_journal_recovers(tmp_path: Path) -> None:
    db = opened(tmp_path)
    db.set("k", 1)
    db.close()
    before = (tmp_path / "scribe.db").read_bytes()
    die_mid_write(tmp_path)
    assert (tmp_path / "scribe.db-journal").exists()
    assert (tmp_path / "scribe.db").read_bytes() != before
    again = opened(tmp_path)
    assert again.state is DataState.OK
    assert again.get("k") == 1 and again.get("lost0") is None


def test_a_folder_with_characters_special_in_addresses(tmp_path: Path) -> None:
    db_dir = tmp_path / "a b#c%20é"
    db_dir.mkdir()
    opened(db_dir).close()
    again = opened(db_dir)
    assert again.state is DataState.OK
    again.set("k", 1)


@pytest.mark.parametrize("operation", ["get", "set", "delete", "transaction"])
def test_damage_found_while_running_stops_writes(tmp_path: Path, operation: str) -> None:
    db = opened(tmp_path)
    db.set("k", "v" * 10000)
    db.close_connection_cache()
    corrupt_pages_after_header(tmp_path / "scribe.db")
    before = digest_tree(tmp_path)
    with pytest.raises(DataUnavailable):
        if operation == "get":
            db.get("k")
        elif operation == "set":
            db.set("k", 1)
        elif operation == "delete":
            db.delete("k")
        else:
            with db.transaction() as conn:
                conn.execute("SELECT * FROM files").fetchall()
    assert_refused(db, DataState.DAMAGED)
    assert digest_tree(tmp_path) == before


def test_damage_found_by_a_snapshot(tmp_path: Path) -> None:
    db = opened(tmp_path)
    db.close_connection_cache()
    (tmp_path / "scribe.db").write_bytes(b"garbage" * 1000)
    with pytest.raises(DataUnavailable):
        db.snapshot(tmp_path / "copy.db")
    assert db.state is DataState.DAMAGED
    assert [p.name for p in tmp_path.iterdir()] == ["scribe.db"]


def test_a_refused_row_is_not_damage(tmp_path: Path) -> None:
    db = opened(tmp_path)
    insert = (
        "INSERT INTO files(kind, path, size, created_at, details) VALUES ('a', 'p', 1, 't', '{}')"
    )
    with db.transaction() as conn:
        conn.execute(insert)
    with pytest.raises(sqlite3.IntegrityError), db.transaction() as conn:
        conn.execute(insert)
    assert db.state is DataState.OK
    db.set("k", 1)


def test_a_full_database_is_not_damage(tmp_path: Path) -> None:
    db = opened(tmp_path)
    with db.transaction() as conn:
        conn.execute("PRAGMA max_page_count = 1")
    with pytest.raises(sqlite3.OperationalError):
        db.set("k", "v" * 100000)
    assert db.state is DataState.OK


def test_reconnecting_never_creates_a_database(tmp_path: Path) -> None:
    db = opened(tmp_path)
    db.path = tmp_path / "gone.db"  # as if removed: Windows does not let an open file be moved
    with pytest.raises(DataUnavailable):
        db.close_connection_cache()
    assert not db.path.exists()
    with pytest.raises(DataUnavailable):
        db.get("k")
