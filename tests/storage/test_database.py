import os
import sqlite3
import stat
import subprocess
import sys
import threading
from contextlib import closing
from pathlib import Path

import pytest

from scribe.core.ports import DataUnavailable, SettingsStore
from scribe.storage.database import Database, DataState
from scribe.storage.migrator import latest_generation
from tests.fakes.settings import FakeSettings
from tests.storage.helpers import opened
from tests.storage.revisions import make_script_location

V2_STEP = ("CREATE TABLE extra(x)", "CREATE TABLE more(x)")


def v1(tmp_path: Path) -> Path:
    """Revisions up to generation 1, the baseline only."""
    return make_script_location(tmp_path / "v1")


def v2(tmp_path: Path, step: tuple[str, ...] = V2_STEP) -> Path:
    """Revisions up to generation 2: the baseline and `step`."""
    return make_script_location(tmp_path / "v2", step)


def query(path: Path, sql: str) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute(sql).fetchall()


def user_version(db_dir: Path) -> object:
    return query(db_dir / "scribe.db", "PRAGMA user_version")[0][0]


def tables(path: Path) -> set[object]:
    return {row[0] for row in query(path, "SELECT name FROM sqlite_master WHERE type = 'table'")}


def die_during_migration(db_dir: Path, script_location: Path, statement: str) -> None:
    """Opens the database in another process, which dies on reaching `statement`."""
    script = f"""
import os, sqlite3
from pathlib import Path
from scribe.storage.database import Database

connect = sqlite3.connect

def dying_connect(*args, **kwargs):
    conn = connect(*args, **kwargs)
    conn.set_trace_callback(lambda sql: os._exit(1) if sql == {statement!r} else None)
    return conn

sqlite3.connect = dying_connect
Database(Path({str(db_dir / "scribe.db")!r}), Path({str(script_location)!r})).open()
"""
    assert subprocess.run([sys.executable, "-c", script], timeout=60).returncode == 1


def test_a_new_database_has_the_current_schema(tmp_path: Path) -> None:
    db = opened(tmp_path)
    assert db.state is DataState.OK and db.problem is None
    assert tables(tmp_path / "scribe.db") == {
        "settings",
        "files",
        "jobs",
        "job_schedules",
        "calendar_accounts",
        "calendar_watched",
        "meetings",
        "meeting_sources",
        "reminder_rules",
        "alembic_version",
    }
    assert user_version(tmp_path) == latest_generation()
    # Nothing was upgraded, so there is no copy, and the temporary file is gone.
    assert [p.name for p in tmp_path.iterdir()] == ["scribe.db"]


def test_upgrade_keeps_data(tmp_path: Path) -> None:
    db = opened(tmp_path, v1(tmp_path / "revs"))
    db.set("k", {"a": 1})
    db.close()
    db2 = opened(tmp_path, v2(tmp_path / "revs"))
    assert db2.state is DataState.OK and db2.get("k") == {"a": 1}
    assert user_version(tmp_path) == 2
    copy = tmp_path / "scribe.pre-v1.db"
    assert tables(copy) == {"settings", "files", "alembic_version"}
    assert query(copy, "PRAGMA user_version") == [(1,)]
    assert query(copy, "SELECT value FROM settings WHERE key = 'k'") == [('{"a": 1}',)]


def test_current_data_is_not_copied(tmp_path: Path) -> None:
    opened(tmp_path).close()
    opened(tmp_path).close()
    assert [p.name for p in tmp_path.iterdir()] == ["scribe.db"]


def test_failing_step_leaves_old_version(tmp_path: Path) -> None:
    db = opened(tmp_path, v1(tmp_path / "revs"))
    db.set("k", 1)
    db.close()
    bad = opened(tmp_path, v2(tmp_path / "revs", ("CREATE TABLE extra(x)", "NOT SQL")))
    assert bad.state is DataState.UPGRADE_FAILED
    assert bad.problem is not None and "upgrade" in bad.problem
    with pytest.raises(DataUnavailable):
        bad.set("k", 2)
    assert "extra" not in tables(tmp_path / "scribe.db")
    again = opened(tmp_path, v1(tmp_path / "revs2"))
    assert again.get("k") == 1 and user_version(tmp_path) == 1


def test_no_upgrade_without_the_copy(tmp_path: Path) -> None:
    db = opened(tmp_path, v1(tmp_path / "revs"))
    db.set("k", 1)
    db.close()
    (tmp_path / "scribe.pre-v1.db").mkdir()  # the copy cannot be put in place
    bad = opened(tmp_path, v2(tmp_path / "revs"))
    assert bad.state is DataState.UPGRADE_FAILED
    assert user_version(tmp_path) == 1
    assert not list(tmp_path.glob("*.partial*"))


def test_interrupted_migration(tmp_path: Path) -> None:
    db = opened(tmp_path, v1(tmp_path / "revs"))
    db.set("k", 1)
    db.close()
    die_during_migration(tmp_path, v2(tmp_path / "revs"), V2_STEP[1])
    db2 = opened(tmp_path, v2(tmp_path / "revs2"))
    assert db2.state is DataState.OK and db2.get("k") == 1
    assert {"extra", "more"} <= tables(tmp_path / "scribe.db")
    assert user_version(tmp_path) == 2


def test_interrupted_first_run_leaves_no_database(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    revs = tmp_path_factory.mktemp("revs")  # not in `tmp_path`, which must hold only the database
    die_during_migration(tmp_path, v2(revs), V2_STEP[1])
    assert not (tmp_path / "scribe.db").exists()
    db = opened(tmp_path, v2(revs / "again"))
    assert db.state is DataState.OK
    assert [p.name for p in tmp_path.iterdir()] == ["scribe.db"]


@pytest.mark.parametrize("kind", ["database", "fake"])
def test_settings(tmp_path: Path, kind: str) -> None:
    store: SettingsStore = opened(tmp_path) if kind == "database" else FakeSettings()
    assert store.get("k") is None
    store.set("k", {"a": [1, None, "é"]})
    store.set("other", False)
    assert store.get("k") == {"a": [1, None, "é"]}
    store.set("k", 2)
    assert store.get("k") == 2 and store.get("other") is False
    store.delete("k")
    store.delete("k")
    assert store.get("k") is None
    with pytest.raises(ValueError):
        store.set("k", float("nan"))
    with pytest.raises(TypeError):
        store.set("k", object())


def test_a_transaction_is_all_or_nothing(tmp_path: Path) -> None:
    db = opened(tmp_path)
    with pytest.raises(RuntimeError), db.transaction() as conn:
        conn.execute("INSERT INTO settings VALUES ('k', '1')")
        raise RuntimeError
    assert db.get("k") is None
    with db.transaction() as conn:
        conn.execute("INSERT INTO settings VALUES ('k', '1')")
    db.close()
    assert opened(tmp_path).get("k") == 1


def test_usable_from_another_thread(tmp_path: Path) -> None:
    db = opened(tmp_path)
    thread = threading.Thread(target=db.set, args=("k", 1))
    thread.start()
    thread.join(timeout=10)
    assert db.get("k") == 1


def test_snapshot(tmp_path: Path) -> None:
    db = opened(tmp_path)
    db.set("k", 1)
    db.snapshot(tmp_path / "copy.db")
    db.set("k", 2)
    assert query(tmp_path / "copy.db", "SELECT value FROM settings") == [("1",)]


def test_snapshot_inside_a_transaction_is_refused(tmp_path: Path) -> None:
    db = opened(tmp_path)
    # SQLite would wait for ever for the uncommitted write.
    with db.transaction() as conn, pytest.raises(RuntimeError):
        conn.execute("INSERT INTO settings VALUES ('k', '1')")
        db.snapshot(tmp_path / "copy.db")
    assert not (tmp_path / "copy.db").exists()


def assert_unavailable(db: Database, tmp_path: Path) -> None:
    with pytest.raises(DataUnavailable):
        db.get("k")
    with pytest.raises(DataUnavailable):
        db.set("k", 1)
    with pytest.raises(DataUnavailable):
        db.delete("k")
    with pytest.raises(DataUnavailable):
        db.snapshot(tmp_path / "copy.db")


def test_unusable_before_open_and_after_close(tmp_path: Path) -> None:
    db = Database(tmp_path / "scribe.db")
    assert db.state is not DataState.OK
    assert_unavailable(db, tmp_path)
    db.open()
    db.close()
    assert_unavailable(db, tmp_path)
    assert not (tmp_path / "copy.db").exists()


def test_no_path(tmp_path: Path) -> None:
    db = Database(None)
    db.open()
    assert db.state is DataState.UNWRITABLE and db.problem
    assert_unavailable(db, tmp_path)


def test_mark_unwritable(tmp_path: Path) -> None:
    db = opened(tmp_path)
    db.mark_unwritable("No room")
    assert db.state is DataState.UNWRITABLE and db.problem == "No room"
    assert_unavailable(db, tmp_path)


def test_a_missing_folder_is_reported_not_created(tmp_path: Path) -> None:
    db = opened(tmp_path / "missing")
    assert db.state is DataState.UNWRITABLE
    assert db.problem is not None and "scribe.db" in db.problem
    assert not (tmp_path / "missing").exists()


def test_a_read_only_database_is_reported(tmp_path: Path) -> None:
    opened(tmp_path).close()
    database = tmp_path / "scribe.db"
    database.chmod(stat.S_IREAD)
    try:
        if os.access(database, os.W_OK):
            pytest.skip("permissions are not enforced for this user")
        assert opened(tmp_path).state is DataState.UNWRITABLE
    finally:
        database.chmod(stat.S_IREAD | stat.S_IWRITE)


def test_open_does_not_raise_for_a_file_that_is_no_database(tmp_path: Path) -> None:
    (tmp_path / "scribe.db").write_bytes(b"garbage" * 100)
    db = opened(tmp_path)
    assert db.state is DataState.DAMAGED and db.problem
    assert (tmp_path / "scribe.db").read_bytes() == b"garbage" * 100


@pytest.mark.parametrize("error", [PermissionError(13, "denied"), OSError(5, "I/O error")])
def test_a_database_that_cannot_be_seen_is_not_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: OSError
) -> None:
    db = opened(tmp_path)
    db.set("k", 1)
    db.close()
    database = tmp_path / "scribe.db"
    before = database.read_bytes()
    lstat = Path.lstat

    def failing_lstat(path: Path) -> os.stat_result:
        if path == database:
            raise error
        return lstat(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "lstat", failing_lstat)
        patch.setattr(Path, "exists", lambda *_args, **_kwargs: False)  # as it does on any OSError
        unseen = opened(tmp_path)
    assert unseen.state is DataState.UNWRITABLE and unseen.problem
    assert database.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ["scribe.db"]


def test_a_dangling_link_is_reported_not_replaced(tmp_path: Path) -> None:
    database = tmp_path / "scribe.db"
    try:
        database.symlink_to(tmp_path / "elsewhere.db")
    except OSError as error:
        pytest.skip(f"cannot create a symbolic link: {error}")
    db = opened(tmp_path)
    assert db.state is DataState.UNWRITABLE and db.problem
    assert database.is_symlink()
    assert [p.name for p in tmp_path.iterdir()] == ["scribe.db"]
