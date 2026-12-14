"""A backup is untrusted: it is unpacked beside the data and checked, never over it."""

import io
import json
import sqlite3
import struct
import sys
import zlib
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple
from zipfile import ZIP_BZIP2, ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import pytest

from scribe.storage import restore
from scribe.storage.backup import create_backup
from scribe.storage.database import Database, DataState
from scribe.storage.files import FileStore
from scribe.storage.migrator import SCRIPT_LOCATION, latest_generation
from scribe.storage.restore import RestoreRefused, stage_restore
from tests.fakes.recording import FakeRecording
from tests.storage.helpers import digest_tree, opened
from tests.storage.revisions import make_script_location

if sys.platform == "win32":
    import _winapi

Entries = dict[str, bytes]


class Env(NamedTuple):
    root: Path
    backup: Path
    work: Path

    def entries(self) -> Entries:
        with ZipFile(self.backup) as archive:
            return {name: archive.read(name) for name in archive.namelist()}

    def write(self, entries: Entries, compression: int = ZIP_DEFLATED) -> Path:
        with ZipFile(self.backup, "w", compression) as archive:
            for name, content in entries.items():
                archive.writestr(name, content)
        return self.backup

    def stage(
        self, state: DataState = DataState.OK, recording: FakeRecording | None = None
    ) -> Path:
        return stage_restore(self.backup, self.root, state, recording or FakeRecording())

    def refused(
        self, state: DataState = DataState.OK, recording: FakeRecording | None = None
    ) -> str:
        """The message, having checked that nothing changed and nothing is left."""
        before = self.current()
        with pytest.raises(RestoreRefused) as refusal:
            self.stage(state, recording)
        assert self.current() == before
        assert not (self.root / "restore-staging").exists()
        assert sorted(p.name for p in self.root.iterdir()) == ["db", "files"]
        message = str(refusal.value)
        for detail in (str(self.root), str(self.backup), "Error", "Errno", "evil"):
            assert detail not in message
        return message

    def current(self) -> tuple[dict[str, str], dict[str, str]]:
        return digest_tree(self.root / "db"), digest_tree(self.root / "files")


def make_data(root: Path, script_location: Path = SCRIPT_LOCATION) -> tuple[Database, FileStore]:
    for folder in (root / "db", root / "files"):
        folder.mkdir(parents=True)
    db = opened(root / "db", script_location)
    return db, FileStore(db, root / "files")


@pytest.fixture
def env(tmp_path: Path) -> Env:
    """A backup of one setting and one file, and other data that it would replace."""
    db, files = make_data(tmp_path / "old")
    db.set("theme", "dark")
    files.add("recording", "a.flac", io.BytesIO(b"abc"))
    backup = tmp_path / "b.zip"
    assert create_backup(db, files, tmp_path / "old", backup).ok
    db.close()
    db, files = make_data(tmp_path / "data")
    files.add("recording", "current.flac", io.BytesIO(b"current"))
    db.close()
    work = tmp_path / "work"
    work.mkdir()
    return Env(tmp_path / "data", backup, work)


def with_manifest(env: Env, **changes: Any) -> None:
    entries = env.entries()
    manifest = json.loads(entries["manifest.json"]) | changes
    env.write(entries | {"manifest.json": json.dumps(manifest).encode()})


def with_database(env: Env, change: Callable[[sqlite3.Connection], object]) -> None:
    entries = env.entries()
    path = env.work / "scribe.db"
    path.write_bytes(entries["db/scribe.db"])
    with closing(sqlite3.connect(path)) as conn:
        change(conn)
        conn.commit()
    env.write(entries | {"db/scribe.db": path.read_bytes()})


def sql(env: Env, *statements: str) -> None:
    def run(conn: sqlite3.Connection) -> None:
        for statement in statements:
            conn.execute(statement)

    with_database(env, run)


def test_stages_database_and_files(env: Env) -> None:
    before = env.current()
    staging = env.stage()
    assert staging == env.root / "restore-staging"
    assert sorted(p.name for p in staging.iterdir()) == ["db", "files"]
    assert (staging / "files" / "a.flac").read_bytes() == b"abc"
    assert sorted(p.name for p in (staging / "db").iterdir()) == ["scribe.db"]
    db = opened(staging / "db")
    assert db.get("theme") == "dark"
    db.close()
    assert env.current() == before


def test_stages_a_backup_without_files(env: Env, tmp_path: Path) -> None:
    db, files = make_data(tmp_path / "empty")
    assert create_backup(db, files, tmp_path / "empty", env.backup).ok
    db.close()
    assert list((env.stage() / "files").iterdir()) == []


def test_only_listed_files_are_unpacked(env: Env) -> None:
    env.write(env.entries() | {"files/extra.flac": b"x", "notes.txt": b"x", "db/other.db": b"x"})
    staging = env.stage()
    assert sorted(p.relative_to(staging).as_posix() for p in staging.rglob("*") if p.is_file()) == [
        "db/scribe.db",
        "files/a.flac",
    ]


def test_folder_entries_are_accepted(env: Env) -> None:
    env.write({"db/": b"", "files/": b""} | env.entries())
    assert (env.stage() / "files" / "a.flac").exists()


@pytest.mark.parametrize("kind", ["folder", "file"])
def test_a_leftover_is_replaced(env: Env, kind: str) -> None:
    leftover = env.root / "restore-staging"
    if kind == "folder":
        (leftover / "files").mkdir(parents=True)
        (leftover / "files" / "stale.flac").write_bytes(b"x")
    else:
        leftover.write_bytes(b"x")
    assert not (env.stage() / "files" / "stale.flac").exists()


def test_a_leftover_link_is_removed_but_not_followed(env: Env, tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "keep.txt").write_bytes(b"x")
    link = env.root / "restore-staging"
    if sys.platform == "win32":  # a junction, which unlike a symbolic link needs no privilege
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)
    env.stage()
    assert sorted(p.name for p in target.iterdir()) == ["keep.txt"]
    assert not link.is_symlink() and not link.is_junction()


def test_a_backup_inside_the_staging_folder_is_not_deleted(env: Env) -> None:
    inside = env.root / "restore-staging" / "b.zip"
    inside.parent.mkdir()
    inside.write_bytes(env.backup.read_bytes())
    with pytest.raises(RestoreRefused):
        stage_restore(inside, env.root, DataState.OK, FakeRecording())
    assert inside.exists()


def test_not_a_zip(env: Env) -> None:
    env.backup.write_bytes(b"not a zip")
    env.refused()


def test_a_chosen_file_that_cannot_be_opened(env: Env) -> None:
    env.backup.unlink()
    env.refused()


def test_truncated_zip(env: Env) -> None:
    env.backup.write_bytes(env.backup.read_bytes()[:-30])
    env.refused()


def test_without_manifest(env: Env) -> None:
    entries = env.entries()
    del entries["manifest.json"]
    env.write(entries)
    env.refused()


@pytest.mark.parametrize(
    "manifest",
    [
        b"{",
        b"[]",
        b"{}",
        b"[" * 100_000,
        b'{"format": 1, "schema_version": "1", "files": []}',
        b'{"format": 1, "schema_version": true, "files": []}',
        b'{"format": 1, "schema_version": 1, "files": "a.flac"}',
        b'{"format": 1, "schema_version": 1, "files": [1]}',
        b'{"format": 1, "schema_version": 1, "files": ["a.flac", "a.flac"]}',
    ],
)
def test_unusable_manifest(env: Env, manifest: bytes) -> None:
    env.write(env.entries() | {"manifest.json": manifest})
    env.refused()


def test_oversized_manifest_is_not_read(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(restore, "_MANIFEST_LIMIT", 10)
    env.refused()


def test_newer_format(env: Env) -> None:
    with_manifest(env, format=2)
    assert "newer version" in env.refused()


@pytest.mark.parametrize("name", ["files/a.flac", "db/scribe.db"])
def test_listed_file_absent(env: Env, name: str) -> None:
    entries = env.entries()
    del entries[name]
    env.write(entries)
    env.refused()


def test_newer_schema(env: Env) -> None:
    with_manifest(env, schema_version=latest_generation() + 1)
    assert "newer version" in env.refused()


def test_newer_database_under_an_older_manifest(env: Env) -> None:
    sql(env, f"PRAGMA user_version = {latest_generation() + 1}")
    assert "newer version" in env.refused()


@pytest.mark.parametrize(
    "name",
    [
        "../evil",
        "files/../../evil",
        "files/..",
        "files/./evil",
        "files//evil",
        "/evil",
        "//server/share/evil",
        "C:/evil",
        "C:evil",
        "files/C:evil",
        "files\\..\\..\\evil",
        "files/evil:stream",
        "files/CON",
        "files/con.txt",
        "files/LPT1",
        "files/evil.",
        "files/evil ",
        "files./evil",
        "files/ev\x01il",
        "FILES/A.FLAC",
        "Db/Scribe.db",
        "Manifest.json",
    ],
)
def test_unsafe_entry_name(env: Env, name: str) -> None:
    entries = env.entries()
    with ZipFile(env.backup, "w") as archive:
        for other, content in entries.items():
            archive.writestr(other, content)
        info = ZipInfo("placeholder")
        info.filename = info.orig_filename = name  # the constructor would tidy it
        archive.writestr(info, b"x")
    env.refused()
    assert not (env.root.parent / "evil").exists()


def test_name_with_a_null(env: Env) -> None:
    env.write(env.entries() | {"files/evilXx": b"x"})
    env.backup.write_bytes(env.backup.read_bytes().replace(b"files/evilXx", b"files/evil\0x"))
    env.refused()


def test_duplicate_entry(env: Env) -> None:
    entries = env.entries()
    env.write(entries)
    with ZipFile(env.backup, "a") as archive, pytest.warns(UserWarning):
        archive.writestr("files/a.flac", b"other")
    env.refused()


@pytest.mark.parametrize("name", ["../evil", "sub/evil", "CON", "evil.part", ""])
def test_unsafe_listed_name(env: Env, name: str) -> None:
    with_manifest(env, files=["a.flac", name])
    env.refused()


def test_unsupported_compression(env: Env) -> None:
    """It could unpack to far more than it says, all at once in memory."""
    env.write(env.entries(), ZIP_BZIP2)
    env.refused()


def set_declared_size(path: Path, name: str, size: int) -> None:
    """Rewrites the size in the central directory, which is what is read."""
    content = bytearray(path.read_bytes())
    at = content.rindex(name.encode()) - 46
    assert content[at : at + 4] == b"PK\x01\x02"
    content[at + 24 : at + 28] = struct.pack("<I", size)
    path.write_bytes(content)


@pytest.mark.parametrize("declared", [1, 100])
def test_entry_of_another_size_than_declared(env: Env, declared: int) -> None:
    env.write(env.entries(), ZIP_STORED)
    set_declared_size(env.backup, "files/a.flac", declared)
    env.refused()


def set_free_space(monkeypatch: pytest.MonkeyPatch, free: int) -> None:
    monkeypatch.setattr("shutil.disk_usage", lambda path: SimpleNamespace(free=free))


def test_declared_sizes_beyond_free_space(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    set_free_space(monkeypatch, 10_000_000)
    set_declared_size(env.backup, "files/a.flac", 20_000_000)
    assert "free space" in env.refused()


def test_damaged_contents(env: Env) -> None:
    env.write(env.entries() | {"files/a.flac": b"stored-as-is"}, ZIP_STORED)
    env.backup.write_bytes(env.backup.read_bytes().replace(b"stored-as-is", b"stored-as-iz"))
    env.refused()


@pytest.mark.parametrize("content", [b"", b"not a database" * 100])
def test_not_a_database(env: Env, content: bytes) -> None:
    env.write(env.entries() | {"db/scribe.db": content})
    assert "damaged" in env.refused()


def test_damaged_database(env: Env) -> None:
    entries = env.entries()
    database = entries["db/scribe.db"]
    env.write(entries | {"db/scribe.db": database[:100] + b"\xff" * (len(database) - 100)})
    assert "damaged" in env.refused()


def test_database_that_fails_its_integrity_check(env: Env) -> None:
    sql(env, "INSERT INTO settings VALUES ('big', hex(zeroblob(20000)))")
    entries = env.entries()
    database = bytearray(entries["db/scribe.db"])
    database[-4096:] = b"\xff" * 4096
    env.write(entries | {"db/scribe.db": bytes(database)})
    assert "damaged" in env.refused()


@pytest.mark.parametrize(
    "statement",
    [
        "CREATE TRIGGER t AFTER INSERT ON settings BEGIN DELETE FROM files; END",
        "CREATE VIEW v AS SELECT * FROM files",
        "CREATE TABLE extra(x)",
        "CREATE INDEX i ON files(kind)",
        "ALTER TABLE files ADD COLUMN extra TEXT",
        "DROP TABLE settings",
    ],
)
def test_database_with_another_schema(env: Env, statement: str) -> None:
    """The app would run its triggers, views and constraints."""
    sql(env, statement)
    env.refused()


@pytest.mark.parametrize(
    "path", ["../evil", "/etc/evil", "C:\\evil", "sub/../../evil", "A.FLAC", "unlisted.flac"]
)
def test_database_row_for_a_file_not_in_the_backup(env: Env, path: str) -> None:
    with_database(
        env,
        lambda conn: conn.execute(
            "INSERT INTO files(kind, path, size, created_at, details)"
            " VALUES ('recording', ?, 1, '', '{}')",
            (path,),
        ),
    )
    env.refused()


def test_database_row_that_is_not_text(env: Env) -> None:
    sql(env, "UPDATE files SET path = x'00'")
    env.refused()


def test_recording(env: Env) -> None:
    assert "recording" in env.refused(recording=FakeRecording(active=True))


def test_recording_leaves_the_chosen_file_unread(env: Env) -> None:
    env.backup.unlink()
    assert "recording" in env.refused(recording=FakeRecording(active=True))


def test_current_data_is_newer(env: Env) -> None:
    assert "newer version" in env.refused(DataState.NEWER)


@pytest.mark.parametrize(
    "state", [DataState.DAMAGED, DataState.UPGRADE_FAILED, DataState.UNWRITABLE]
)
def test_other_bad_states_can_be_restored_over(env: Env, state: DataState) -> None:
    assert env.stage(state).is_dir()


def test_no_free_space(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    set_free_space(monkeypatch, 0)
    assert "free space" in env.refused()


@pytest.mark.parametrize(
    "error", [OSError(28, "No space", "/secret"), MemoryError(), zlib.error("x"), RuntimeError()]
)
def test_failure_while_unpacking(
    env: Env, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def fail(descriptor: int) -> None:
        raise error

    monkeypatch.setattr("os.fsync", fail)
    env.refused()


def test_interruption_removes_the_staging_folder(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    def interrupt(descriptor: int) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr("os.fsync", interrupt)
    with pytest.raises(KeyboardInterrupt):
        env.stage()
    assert not (env.root / "restore-staging").exists()


SECOND_STEP = ("CREATE TABLE later(x)",)


def make_generation_1_backup(env: Env, tmp_path: Path) -> None:
    """Replaces the backup with one as released versions made them."""
    db, files = make_data(tmp_path / "gen1-data", make_script_location(tmp_path / "gen1"))
    db.set("theme", "dark")
    assert create_backup(db, files, tmp_path / "gen1-data", env.backup).ok
    db.close()


def test_older_backup_is_upgraded(
    env: Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    make_generation_1_backup(env, tmp_path)
    monkeypatch.setattr(restore, "SCRIPT_LOCATION", make_script_location(tmp_path, SECOND_STEP))
    staging = env.stage()
    with closing(sqlite3.connect(staging / "db" / "scribe.db")) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (2,)
        assert conn.execute("SELECT value FROM settings").fetchone() == ('"dark"',)


def test_failing_upgrade(env: Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    make_generation_1_backup(env, tmp_path)
    monkeypatch.setattr(restore, "SCRIPT_LOCATION", make_script_location(tmp_path, ("nonsense",)))
    assert "upgraded" in env.refused()


def test_names_survive_a_round_trip(env: Env, tmp_path: Path) -> None:
    names = ["日本語.flac", "café.flac", " lead.flac", ".hidden", "no_ext", "empty.flac"]
    contents = {name: b"" if name == "empty.flac" else name.encode() for name in names}
    db, files = make_data(tmp_path / "odd")
    for name, content in contents.items():
        assert files.add("recording", name, io.BytesIO(content)).path == name
    assert create_backup(db, files, tmp_path / "odd", env.backup).ok
    db.close()
    staging = env.stage()
    assert {p.name: p.read_bytes() for p in (staging / "files").iterdir()} == contents


# Three generations, the later ones changing what the earlier made, as real revisions will.
LATER_STEPS = (
    ("CREATE TABLE later(x)", "ALTER TABLE files ADD COLUMN note TEXT"),
    ("CREATE INDEX later_x ON later(x)", "ALTER TABLE later ADD COLUMN y INTEGER"),
)


@pytest.mark.parametrize("version", range(1, len(LATER_STEPS) + 2))
def test_a_database_upgraded_a_version_at_a_time_matches_the_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: int
) -> None:
    """Restore compares the two, so a step for which they differ would make backups unusable."""
    loc = make_script_location(tmp_path / "revs", *LATER_STEPS)
    assert latest_generation(loc) == len(LATER_STEPS) + 1 == 3
    monkeypatch.setattr(restore, "SCRIPT_LOCATION", loc)
    for upto in range(1, version + 1):
        db = opened(
            tmp_path, make_script_location(tmp_path / f"upto{upto}", *LATER_STEPS[: upto - 1])
        )
        assert db.state is DataState.OK
        db.close()
    restore._check_schema(tmp_path / "scribe.db")  # pyright: ignore[reportPrivateUsage]
