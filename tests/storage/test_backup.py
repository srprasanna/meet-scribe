import errno
import io
import json
import logging
import os
import sqlite3
import sys
import threading
from contextlib import closing
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile

import pytest

from scribe import __version__
from scribe.secrets.vault import KeyringVault
from scribe.storage.backup import BackupResult, create_backup
from scribe.storage.database import Database
from scribe.storage.files import FileStore
from scribe.storage.migrator import latest_generation
from tests.fakes.credentials import FakeBackend
from tests.storage.helpers import opened


class Env:
    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path / "data"
        self.out = tmp_path / "out"
        for folder in (self.root / "db", self.root / "files", self.out):
            folder.mkdir(parents=True)
        self.db = opened(self.root / "db")
        self.files = FileStore(self.db, self.root / "files")
        self.vault = KeyringVault(FakeBackend())

    def add_file(self, name: str, content: bytes) -> None:
        self.files.add("recording", name, io.BytesIO(content))

    def backup(self, destination: Path) -> BackupResult:
        return create_backup(self.db, self.files, self.root, destination)

    def data(self) -> dict[str, bytes]:
        return {
            p.relative_to(self.root).as_posix(): p.read_bytes()
            for p in self.root.rglob("*")
            if p.is_file()
        }


@pytest.fixture
def env(tmp_path: Path):
    env = Env(tmp_path)
    yield env
    env.db.close()


def names_in(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


def fail_writes(monkeypatch: pytest.MonkeyPatch, error: BaseException) -> None:
    def write(*args: object, **kwargs: object) -> None:
        raise error

    monkeypatch.setattr(ZipFile, "write", write)


def full_disk() -> OSError:
    return OSError(errno.ENOSPC, "No space left on device", "/secret/meeting.flac")


def test_contains_database_and_files(env: Env) -> None:
    env.add_file("a.flac", b"abc")
    r = env.backup(env.out / "b.zip")
    assert r == BackupResult(ok=True, error=None, missing=[])
    assert set(ZipFile(env.out / "b.zip").namelist()) == {
        "manifest.json",
        "db/scribe.db",
        "files/a.flac",
    }
    assert names_in(env.out) == ["b.zip"]


def test_manifest_database_and_file_contents(env: Env, tmp_path: Path) -> None:
    env.db.set("theme", "dark")
    env.add_file("b.flac", b"two" * 1000)
    env.add_file("a.flac", b"one")
    assert env.backup(env.out / "b.zip").ok

    with ZipFile(env.out / "b.zip") as archive:
        assert json.loads(archive.read("manifest.json")) == {
            "format": 1,
            "schema_version": latest_generation(),
            "app_version": __version__,
            "files": ["b.flac", "a.flac"],
        }
        assert archive.read("files/b.flac") == b"two" * 1000
        assert archive.getinfo("files/b.flac").compress_type == ZIP_STORED
        copy = Path(archive.extract("db/scribe.db", tmp_path / "unpacked"))
    with closing(sqlite3.connect(copy)) as conn:
        assert conn.execute("SELECT value FROM settings").fetchone() == ('"dark"',)
        assert conn.execute("SELECT count(*) FROM files").fetchone() == (2,)
        assert conn.execute("PRAGMA user_version").fetchone() == (latest_generation(),)


def test_only_listed_files_are_included(env: Env) -> None:
    env.add_file("a.flac", b"abc")
    for name in ("stray.txt", "b.flac.part"):
        (env.root / "files" / name).write_bytes(b"x")
    (env.root / "logs").mkdir()
    (env.root / "logs" / "core.log").write_bytes(b"x")
    assert env.backup(env.out / "b.zip").ok
    assert len(ZipFile(env.out / "b.zip").namelist()) == 3


def test_no_secret_in_backup(env: Env) -> None:
    env.vault.save("provider/x/key", "plainsecretvalue")
    env.add_file("a.flac", b"abc")
    assert env.backup(env.out / "b.zip").ok
    with ZipFile(env.out / "b.zip") as archive:
        assert all(b"plainsecretvalue" not in archive.read(n) for n in archive.namelist())


def test_old_file_times_are_accepted(env: Env) -> None:
    env.add_file("a.flac", b"abc")
    os.utime(env.root / "files" / "a.flac", (0, 0))
    assert env.backup(env.out / "b.zip").ok


def test_replaces_an_existing_backup(env: Env) -> None:
    (env.out / "b.zip").write_bytes(b"old")
    assert env.backup(env.out / "b.zip").ok
    assert "db/scribe.db" in ZipFile(env.out / "b.zip").namelist()
    assert names_in(env.out) == ["b.zip"]


@pytest.mark.parametrize("error", [full_disk(), ValueError("/secret/meeting.flac")])
def test_write_failure_leaves_nothing(
    env: Env, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    env.add_file("a.flac", b"abc")
    before = env.data()
    fail_writes(monkeypatch, error)
    r = env.backup(env.out / "b.zip")
    assert (r.ok, r.missing) == (False, [])
    assert r.error and "could not be saved" in r.error
    assert "secret" not in r.error and "No space" not in r.error
    assert names_in(env.out) == []
    assert env.data() == before


def test_interruption_leaves_nothing(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    fail_writes(monkeypatch, KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        env.backup(env.out / "b.zip")
    assert names_in(env.out) == []
    assert names_in(env.root / "db") == ["scribe.db"]


def test_failure_to_finish_the_file_leaves_nothing(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fsync(descriptor: int) -> None:
        raise full_disk()

    monkeypatch.setattr(os, "fsync", fsync)
    assert not env.backup(env.out / "b.zip").ok
    assert names_in(env.out) == []


def test_existing_backup_survives_failure(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    (env.out / "b.zip").write_bytes(b"the old backup")
    fail_writes(monkeypatch, full_disk())
    assert not env.backup(env.out / "b.zip").ok
    assert (env.out / "b.zip").read_bytes() == b"the old backup"
    assert names_in(env.out) == ["b.zip"]


@pytest.mark.parametrize("fails", [False, True])
def test_an_existing_partial_file_is_not_touched(
    env: Env, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    (env.out / "b.zip.partial").write_bytes(b"not ours")
    if fails:
        fail_writes(monkeypatch, full_disk())
    assert env.backup(env.out / "b.zip").ok is not fails
    assert (env.out / "b.zip.partial").read_bytes() == b"not ours"
    assert names_in(env.out) == (["b.zip.partial"] if fails else ["b.zip", "b.zip.partial"])


@pytest.mark.parametrize("destination", ["no-such-folder/b.zip", "."])
def test_unusable_destination(env: Env, destination: str) -> None:
    r = env.backup(env.out / destination)
    assert not r.ok and r.error
    assert names_in(env.out) == []
    assert names_in(env.out.parent) == ["data", "out"]


def test_missing_file_is_named(env: Env) -> None:
    for name in ("a.flac", "b.flac", "c.flac"):
        env.add_file(name, b"abc")
    (env.root / "files" / "a.flac").unlink()
    (env.root / "files" / "c.flac").unlink()
    (env.root / "files" / "c.flac").mkdir()  # there, but not readable as a file
    r = env.backup(env.out / "b.zip")
    assert (r.ok, r.missing) == (False, ["a.flac", "c.flac"])
    assert r.error
    assert names_in(env.out) == []


def test_file_lost_during_the_backup_is_named(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    env.add_file("a.flac", b"abc")
    write = ZipFile.write

    def lose_then_write(self: ZipFile, filename: Path, *args: object, **kwargs: object) -> None:
        if filename.name == "a.flac":
            filename.unlink()
        write(self, filename, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(ZipFile, "write", lose_then_write)
    r = env.backup(env.out / "b.zip")
    assert (r.ok, r.missing) == (False, ["a.flac"])
    assert names_in(env.out) == []


def assert_refused_as_inside(env: Env, destination: Path) -> None:
    before = env.data()
    r = env.backup(destination)
    assert not r.ok and r.error and "another place" in r.error
    assert env.data() == before
    assert names_in(env.out) == []


@pytest.mark.parametrize(
    "destination",
    ["data/b.zip", "data/files/b.zip", "data/new/b.zip", "out/../data/b.zip", "data"],
)
def test_destination_inside_data_folder(env: Env, destination: str) -> None:
    assert_refused_as_inside(env, env.root.parent / destination)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows ignores case")
def test_destination_inside_data_folder_in_other_case(env: Env) -> None:
    assert_refused_as_inside(env, env.root.parent / "DATA" / "b.zip")


def link_folder(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        import _winapi  # a junction, unlike a symlink, needs no special right

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def test_destination_linked_into_data_folder(env: Env) -> None:
    link = env.root.parent / "shortcut"
    link_folder(link, env.root)
    assert_refused_as_inside(env, link / "b.zip")


def test_destination_in_a_files_folder_kept_elsewhere(env: Env, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (env.root / "files").rmdir()
    link_folder(env.root / "files", elsewhere)
    r = env.backup(elsewhere / "b.zip")
    assert not r.ok and r.error and "another place" in r.error
    assert names_in(elsewhere) == []


def test_unusable_database(env: Env) -> None:
    env.db.mark_unwritable("The database /secret/path is gone.")
    (env.out / "b.zip").write_bytes(b"old")
    r = env.backup(env.out / "b.zip")
    assert not r.ok and r.error and "secret" not in r.error
    assert (env.out / "b.zip").read_bytes() == b"old"
    assert names_in(env.out) == ["b.zip"]


def test_no_data_folder(env: Env) -> None:
    db = Database(None)
    db.open()
    r = create_backup(db, env.files, env.root, env.out / "b.zip")
    assert not r.ok and r.error
    assert names_in(env.out) == []


def test_data_cannot_change_during_the_backup(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    env.add_file("a.flac", b"abc")
    writer = threading.Thread(target=env.db.set, args=("key", 1))
    waited: list[bool] = []
    write = ZipFile.write

    def write_while_another_waits(self: ZipFile, *args: object, **kwargs: object) -> None:
        if not waited:
            writer.start()
            writer.join(0.2)
            waited.append(writer.is_alive())
        write(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(ZipFile, "write", write_while_another_waits)
    assert env.backup(env.out / "b.zip").ok
    writer.join(5)
    assert waited == [True]
    assert env.db.get("key") == 1


@pytest.mark.parametrize("fails", [False, True])
def test_logs_say_nothing_about_files_or_places(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fails: bool,
) -> None:
    env.add_file("board-meeting.flac", b"abc")
    if fails:
        fail_writes(monkeypatch, OSError(errno.EIO, "boom", str(env.out / "board-meeting.flac")))
    with caplog.at_level(logging.INFO):
        env.backup(env.out / "private-name.zip")
    assert caplog.records
    for word in ("board-meeting", "private-name", str(env.root)):
        assert word not in caplog.text


def damage_settings_page(env: Env) -> None:
    """Overwrites a page that a backup does not otherwise read, with the database open."""
    env.db.set("theme", "dark")
    with env.db.transaction() as conn:
        (page,) = conn.execute(
            "SELECT rootpage FROM sqlite_master WHERE name = 'settings'"
        ).fetchone()
        (size,) = conn.execute("PRAGMA page_size").fetchone()
    assert env.db.path
    with env.db.path.open("r+b") as file:
        file.seek((page - 1) * size)
        file.write(b"\xa5" * size)
    env.db.close_connection_cache()


def test_damaged_database_is_not_backed_up(env: Env) -> None:
    env.add_file("a.flac", b"abc")
    (env.out / "b.zip").write_bytes(b"the old backup")
    damage_settings_page(env)
    r = env.backup(env.out / "b.zip")
    assert (r.ok, r.missing) == (False, [])
    assert r.error and "damaged" in r.error
    assert (env.out / "b.zip").read_bytes() == b"the old backup"
    assert names_in(env.out) == ["b.zip"]
    assert names_in(env.root / "db") == ["scribe.db"]


@pytest.mark.parametrize(
    "error", [sqlite3.OperationalError("database or disk is full"), full_disk()]
)
def test_failure_to_copy_the_database_points_at_the_data_folder(
    env: Env, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def snapshot(self: Database, dest: Path) -> None:
        raise error

    monkeypatch.setattr(Database, "snapshot", snapshot)
    r = env.backup(env.out / "b.zip")
    assert not r.ok and r.error and "data folder" in r.error
    assert "chose" not in r.error and "disk is full" not in r.error
    assert names_in(env.out) == []


@pytest.mark.parametrize("folder_instead", [False, True])
def test_all_files_lost_during_the_backup_are_named(
    env: Env, monkeypatch: pytest.MonkeyPatch, folder_instead: bool
) -> None:
    for name in ("a.flac", "b.flac", "c.flac"):
        env.add_file(name, b"abc")
    write = ZipFile.write

    def write_then_lose(self: ZipFile, filename: Path, *args: object, **kwargs: object) -> None:
        write(self, filename, *args, **kwargs)  # type: ignore[arg-type]
        if filename.suffix == ".tmp":  # the database, which goes in before the files
            for name in ("a.flac", "c.flac"):
                (env.root / "files" / name).unlink()
                if folder_instead:
                    (env.root / "files" / name).mkdir()

    monkeypatch.setattr(ZipFile, "write", write_then_lose)
    r = env.backup(env.out / "b.zip")
    assert (r.ok, r.missing) == (False, ["a.flac", "c.flac"])
    assert names_in(env.out) == []


def test_non_ascii_file_name(env: Env) -> None:
    name = "réunion-会議.flac"
    env.add_file(name, b"abc")
    assert env.backup(env.out / "sauvegarde-é.zip").ok
    with ZipFile(env.out / "sauvegarde-é.zip") as archive:
        assert archive.read(f"files/{name}") == b"abc"
        assert json.loads(archive.read("manifest.json"))["files"] == [name]
