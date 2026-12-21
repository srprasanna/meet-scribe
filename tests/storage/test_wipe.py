"""Delete all: everything the app owns goes, nothing else does, and what could not be removed is
said. Only temporary folders and a fake credential store are used."""

import io
import json
import logging
import os
import stat
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from scribe.core.datadir import DataPaths
from scribe.core.ports import StoreLocked
from scribe.logs.redact import Redactor
from scribe.logs.setup import LoggingHandle
from scribe.server.services import DATA_DIR_ENV, Services, build_services, delete_all
from scribe.storage.database import DataState
from scribe.storage.files import FileStore
from scribe.storage.wipe import DeleteRefused, remove_data
from tests.fakes.credentials import FakeBackend
from tests.fakes.recording import FakeRecording

OWNED_FOLDERS = ["db", "files", "logs"]
SECRET = "sk-" + "a1" * 20
MEETING = "board meeting.flac"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "data"


@pytest.fixture
def backend() -> FakeBackend:
    return FakeBackend()


@pytest.fixture
def lines() -> list[str]:
    return []


Start = Callable[[], Services]


@pytest.fixture
def start(root: Path, backend: FakeBackend, lines: list[str]) -> Iterator[Start]:
    built: list[Services] = []

    def make() -> Services:
        services = build_services({DATA_DIR_ENV: str(root)}, emit=lines.append, backend=backend)
        built.append(services)
        return services

    yield make
    for services in built:
        services.db.close()
        if services.logging:
            services.logging.close()


def store(services: Services) -> FileStore:
    assert services.files is not None
    return services.files


def write(path: Path, content: bytes = b"data") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


@pytest.fixture
def services(start: Start, root: Path) -> Services:
    """Running services holding a setting, a recording, a credential and a log."""
    services = start()
    services.db.set("theme", "dark")
    store(services).add("recording", MEETING, io.BytesIO(b"audio"))
    services.vault.save("vendor/key", SECRET)
    write(root / "logs" / "core.log.1")
    services.logging = LoggingHandle(root / "logs", Redactor())
    return services


def names(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir())


def assert_fresh(services: Services) -> None:
    assert services.db.state is DataState.OK, services.db.problem
    assert services.data_problem is None
    assert services.db.get("theme") is None
    assert store(services).list_files() == []


def fail_removal(monkeypatch: pytest.MonkeyPatch, *blocked: Path) -> None:
    """As a program holding them would: these files cannot be removed or emptied."""
    unlink, truncate = Path.unlink, os.truncate

    def refusing_unlink(self: Path, missing_ok: bool = False) -> None:
        if self in blocked:
            raise PermissionError(13, "denied", str(self))
        unlink(self, missing_ok)

    def refusing_truncate(path: str | Path, length: int) -> None:
        if Path(path) in blocked:
            raise PermissionError(13, "denied", str(path))
        truncate(path, length)

    monkeypatch.setattr(Path, "unlink", refusing_unlink)
    monkeypatch.setattr(os, "truncate", refusing_truncate)


def test_everything_owned_is_deleted_and_nothing_else(
    services: Services, root: Path, backend: FakeBackend, start: Start
) -> None:
    owned = [
        "db/scribe.pre-v0.db",
        "db/backup-0.tmp",
        "files/half.flac.part",
        "files/sub/deeper.flac",
        "logs/shell.log",
        "logs/shell_2026-01-01.log",
        "db.old/scribe.db",
        "db.damaged-20260101000000/scribe.db",
        "db.damaged-20260101000000-1/scribe.db",
        "files.old/old.flac",
        "restore-staging/files/staged.flac",
        "restore-leftovers/20260101000000/files.old/left.flac",
        "restore.journal",
        "restore.journal.new",
        ".probe-0123456789abcdef0123456789abcdef",
    ]
    others = [
        "EBWebView/Local State",
        "dev/db/scribe.db",
        "notes.txt",
        "dbx/scribe.db",
        "db.damaged/mine",
        "files.old.bak",
        ".probe-mine",
    ]
    for name in owned + others:
        write(root / name, name.encode())

    result = delete_all(services)

    assert (result.ok, result.remaining, result.credentials_remain) == (True, [], False)
    assert result.credentials_problem is None
    assert backend.items == {}
    assert_fresh(services)
    kept = ["EBWebView", "dev", "notes.txt", "dbx", "db.damaged", "files.old.bak", ".probe-mine"]
    assert names(root) == sorted(OWNED_FOLDERS + kept)
    for name in others:
        assert (root / name).read_bytes() == name.encode()
    assert names(root / "db") == ["scribe.db"]
    assert names(root / "files") == []
    # The shell holds this one open, so it is emptied.
    assert names(root / "logs") == ["shell.log"]
    assert (root / "logs" / "shell.log").read_bytes() == b""


def test_the_app_carries_on_and_next_starts_as_on_first_run(
    services: Services, root: Path, start: Start
) -> None:
    files, db = services.files, services.db
    delete_all(services)
    assert services.files is files and services.db is db
    store(services).add("recording", MEETING, io.BytesIO(b"new"))
    services.db.set("theme", "light")
    services.db.close()
    again = start()
    assert again.db.state is DataState.OK and again.db.get("theme") == "light"


def test_logging_works_again(services: Services, root: Path) -> None:
    log = logging.getLogger("scribe.test")
    log.warning("before the deletion")
    delete_all(services)
    assert not (root / "logs" / "core.log").exists()
    log.warning("after the deletion")
    text = (root / "logs" / "core.log").read_text("utf-8")
    assert "after the deletion" in text and "before the deletion" not in text


@pytest.mark.parametrize("error", [RuntimeError, KeyboardInterrupt])
def test_logging_and_data_work_after_an_error_midway(
    services: Services, root: Path, monkeypatch: pytest.MonkeyPatch, error: type[BaseException]
) -> None:
    unlink = Path.unlink

    def interrupt(self: Path, missing_ok: bool = False) -> None:
        if self.name == "scribe.db" and self.parent == root / "db":
            raise error
        unlink(self, missing_ok)

    monkeypatch.setattr(Path, "unlink", interrupt)
    with pytest.raises(error):
        delete_all(services)
    assert services.db.state is DataState.OK
    logging.getLogger("scribe.test").warning("still logging")
    assert "still logging" in (root / "logs" / "core.log").read_text("utf-8")
    # And saving files is no longer paused.
    store(services).add("recording", "later.flac", io.BytesIO(b"x"))


def test_the_tray_update_item_goes(services: Services, lines: list[str]) -> None:
    services.tray.set_update("9.9.9")
    delete_all(services)
    assert "9.9.9" not in lines[-1]
    assert json.loads(lines[-1].removeprefix("TRAY "))["items"]


def test_a_recording_that_cannot_be_removed(
    services: Services,
    root: Path,
    start: Start,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    store(services).add("recording", "other.flac", io.BytesIO(b"x"))
    with monkeypatch.context() as patch:
        fail_removal(patch, root / "files" / MEETING)
        result = delete_all(services)
    assert (result.ok, result.remaining) == (False, [f"files/{MEETING}"])
    assert not result.credentials_remain
    assert names(root / "files") == [MEETING]
    assert_fresh(services)
    seen = [record for record in caplog.records if record.levelno >= logging.INFO]
    assert seen and not any(MEETING in record.getMessage() for record in seen)
    assert MEETING not in (root / "logs" / "core.log").read_text("utf-8")
    services.db.close()
    again = start()
    assert again.db.state is DataState.OK, again.db.problem


@pytest.mark.parametrize(
    "name",
    [
        "db/backup-0.tmp",
        "db/scribe.pre-v0.db",
        "db.old/scribe.db",
        "db.damaged-1/scribe.db",
        "files.old/a.flac",
        "files/sub/a.flac",
        "logs/core.log.2",
        "logs/shell.log",
        "restore.journal.new",
        "restore-staging/db/scribe.db",
        "restore-leftovers/1/db.old/scribe.db",
    ],
)
def test_anything_that_cannot_be_removed_is_named(
    services: Services, root: Path, start: Start, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    kept = write(root / name)
    with monkeypatch.context() as patch:
        fail_removal(patch, kept)
        result = delete_all(services)
    assert (result.ok, result.remaining) == (False, [name])
    assert kept.exists()
    assert_fresh(services)
    services.db.close()
    again = start()
    assert again.db.state is DataState.OK, again.db.problem


def test_a_journal_that_cannot_be_removed_does_not_undo_the_deletion(
    services: Services, root: Path, start: Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root / "db.old" / "scribe.db")
    journal = write(root / "restore.journal", b'{"phase": "swapping", "keep_damaged": false}')
    with monkeypatch.context() as patch:
        fail_removal(patch, journal)
        result = delete_all(services)
    assert (result.ok, result.remaining) == (False, ["restore.journal"])
    services.db.close()
    again = start()
    assert again.db.state is DataState.OK and again.db.get("theme") is None


def test_a_database_that_cannot_be_removed_is_not_replaced(
    services: Services, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root / "db" / "backup-0.tmp")
    fail_removal(monkeypatch, root / "db" / "scribe.db")
    result = delete_all(services)
    assert (result.ok, result.remaining) == (False, ["db/scribe.db"])
    assert services.db.state is DataState.OK
    assert services.db.get("theme") == "dark"
    assert names(root / "db") == ["scribe.db"]
    assert names(root / "files") == []


def test_what_belongs_to_a_remaining_database_stays_with_it(
    services: Services, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    services.db.close()
    assert services.logging is not None
    services.logging.close()
    # Removing a write-ahead log from under a database that stays could damage it.
    wal = write(root / "db" / "scribe.db-wal")
    fail_removal(monkeypatch, root / "db" / "scribe.db")
    assert remove_data(DataPaths(root)) == ["db/scribe.db", "db/scribe.db-wal"]
    assert wal.exists()


@pytest.mark.parametrize("suffix", ["-journal", "-wal"])
def test_no_database_is_made_beside_a_journal_that_remains(
    services: Services, root: Path, monkeypatch: pytest.MonkeyPatch, suffix: str
) -> None:
    kept = root / "db" / f"scribe.db{suffix}"
    fail_removal(monkeypatch, kept)
    # Planted once the database is closed for the removal: a journal there before that would be
    # read as this database's own when delete-all reads it (to remove calendar accounts) and be
    # played back, as SQLite does; what this test is about is one the removal cannot delete.
    close = services.db.close

    def close_then_plant() -> None:
        close()
        write(kept)

    monkeypatch.setattr(services.db, "close", close_then_plant)
    result = delete_all(services)
    assert (result.ok, result.remaining) == (False, [f"db/scribe.db{suffix}"])
    # SQLite would play it into the new database.
    assert not (root / "db" / "scribe.db").exists()
    assert services.db.state is DataState.DAMAGED


def test_a_name_left_behind_by_an_unfinished_removal(
    services: Services, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows can report a removal that has not happened yet."""
    unlink = Path.unlink

    def pending(self: Path, missing_ok: bool = False) -> None:
        if self.name != MEETING:
            unlink(self, missing_ok)

    monkeypatch.setattr(Path, "unlink", pending)
    result = delete_all(services)
    assert (result.ok, result.remaining) == (False, [f"files/{MEETING}"])


def test_a_folder_that_cannot_be_listed(
    services: Services, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    iterdir = Path.iterdir

    def denied(self: Path) -> Iterator[Path]:
        if self == root / "files":
            raise PermissionError(13, "denied")
        return iterdir(self)

    monkeypatch.setattr(Path, "iterdir", denied)
    result = delete_all(services)
    assert not result.ok and result.remaining == ["files"]
    assert not (root / "logs" / "core.log.1").exists()


def test_a_root_that_cannot_be_listed(
    services: Services, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    iterdir = Path.iterdir

    def denied(self: Path) -> Iterator[Path]:
        if self == root:
            raise PermissionError(13, "denied")
        return iterdir(self)

    monkeypatch.setattr(Path, "iterdir", denied)
    result = delete_all(services)
    # What is set aside under a name with a time cannot be looked for.
    assert not result.ok and result.remaining == ["."]
    assert services.db.state is DataState.UNWRITABLE and services.db.path is not None
    assert names(root / "files") == []


def test_an_unusable_folder_still_gets_a_database(
    services: Services, root: Path, start: Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Or, once the folder can be used again, the files left in it would read as lost data."""
    touch = Path.touch

    def unwritable(self: Path, mode: int = 0o666, exist_ok: bool = True) -> None:
        if self.parent == root / "files":
            raise PermissionError(13, "denied")
        touch(self, mode, exist_ok)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "touch", unwritable)
        fail_removal(patch, root / "files" / MEETING)
        result = delete_all(services)
    assert result.remaining == [f"files/{MEETING}"]
    assert services.db.state is DataState.UNWRITABLE and services.data_problem is not None
    again = start()
    assert again.db.state is DataState.OK, again.db.problem
    assert again.db.get("theme") is None


def test_a_data_folder_that_is_a_file(start: Start, root: Path, backend: FakeBackend) -> None:
    root.write_bytes(b"not a folder")
    services = start()
    result = delete_all(services)
    assert (result.ok, result.remaining) == (True, [])
    assert root.read_bytes() == b"not a folder"
    assert services.db.state is DataState.UNWRITABLE


def test_a_locked_credential_store(services: Services, root: Path, backend: FakeBackend) -> None:
    backend.error = StoreLocked("The keyring is locked.")
    result = delete_all(services)
    assert (result.ok, result.remaining, result.credentials_remain) == (False, [], True)
    assert result.credentials_problem == "The keyring is locked."
    assert backend.items
    assert_fresh(services)
    assert names(root / "files") == []


def test_no_credential_store(services: Services, backend: FakeBackend) -> None:
    backend.unavailable = "There is no keyring."
    result = delete_all(services)
    assert result.credentials_remain and result.credentials_problem == "There is no keyring."
    assert_fresh(services)


def test_a_damaged_secret_list(services: Services, backend: FakeBackend) -> None:
    backend.items["__index__"] = "garbled"
    result = delete_all(services)
    assert not result.ok and result.credentials_remain
    assert result.credentials_problem == "The list of stored credentials is damaged."
    assert_fresh(services)


def test_an_unexpected_credential_failure(
    services: Services, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail() -> None:
        raise RuntimeError(SECRET)

    monkeypatch.setattr(services.vault, "remove_all", fail)
    result = delete_all(services)
    assert result.credentials_remain and result.credentials_problem
    assert SECRET not in result.credentials_problem
    assert_fresh(services)


def release(services: Services) -> None:
    """Close what the first copy of the services holds, so a second copy can delete it.

    An open log file cannot be deleted on Windows.
    """
    services.db.close()
    assert services.logging is not None
    services.logging.close()


def damage(root: Path) -> None:
    (root / "db" / "scribe.db").write_bytes(b"damaged" * 100)


def test_over_a_damaged_database(services: Services, start: Start, root: Path) -> None:
    release(services)
    damage(root)
    damaged = start()
    assert damaged.db.state is DataState.DAMAGED
    assert delete_all(damaged).ok
    assert_fresh(damaged)


def test_over_data_from_a_newer_version(services: Services, start: Start) -> None:
    with services.db.transaction() as conn:
        conn.execute("PRAGMA user_version = 99")
    release(services)
    newer = start()
    assert newer.db.state is DataState.NEWER
    assert delete_all(newer).ok
    assert_fresh(newer)


def test_after_a_restore_that_could_not_be_recovered(
    services: Services, start: Start, root: Path
) -> None:
    release(services)
    write(root / "restore.journal", b"garbled")
    broken = start()
    assert broken.db.state is DataState.UNWRITABLE
    assert delete_all(broken).ok
    assert_fresh(broken)


def test_damage_found_while_running_is_not_forgotten(
    services: Services, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    services.db.mark_damaged("found while running")
    fail_removal(monkeypatch, root / "db" / "scribe.db")
    delete_all(services)
    assert services.db.state is DataState.DAMAGED


def assert_nothing_deleted(services: Services, root: Path, backend: FakeBackend) -> None:
    assert services.db.get("theme") == "dark"
    assert (root / "files" / MEETING).read_bytes() == b"audio"
    assert (root / "logs" / "core.log.1").exists()
    assert services.vault.read("vendor/key") == SECRET


class RecordingSoon:
    """Not recording when first asked, and recording from then on."""

    def __init__(self) -> None:
        self.asked = False

    def is_recording(self) -> bool:
        asked, self.asked = self.asked, True
        return asked


@pytest.mark.parametrize("recording", [FakeRecording(active=True), RecordingSoon()])
def test_refused_while_recording(
    services: Services,
    root: Path,
    backend: FakeBackend,
    recording: FakeRecording | RecordingSoon,
) -> None:
    services.recording = recording
    with pytest.raises(DeleteRefused, match="recording"):
        delete_all(services)
    assert_nothing_deleted(services, root, backend)


def test_refused_without_a_data_folder(backend: FakeBackend) -> None:
    services = build_services({}, emit=lambda line: None, backend=backend)
    services.vault.save("vendor/key", SECRET)
    with pytest.raises(DeleteRefused):
        delete_all(services)
    assert backend.items


class Blocked(io.BytesIO):
    """A source that does not finish until it is let."""

    def __init__(self) -> None:
        super().__init__(b"slow")
        self.started = threading.Event()
        self.release = threading.Event()

    def read(self, size: int | None = -1) -> bytes:
        self.started.set()
        assert self.release.wait(10)
        return super().read(size)


def in_thread(work: Callable[[], object]) -> tuple[threading.Thread, list[object]]:
    done: list[object] = []
    thread = threading.Thread(target=lambda: done.append(work()), daemon=True)
    thread.start()
    return thread, done


def test_waits_for_a_file_being_saved(services: Services, root: Path) -> None:
    source = Blocked()
    saving, _ = in_thread(lambda: store(services).add("recording", "slow.flac", source))
    assert source.started.wait(10)
    deleting, deleted = in_thread(lambda: delete_all(services))
    deleting.join(0.3)
    assert deleting.is_alive()
    source.release.set()
    saving.join(10)
    deleting.join(10)
    assert len(deleted) == 1
    assert names(root / "files") == []
    assert_fresh(services)


def test_waits_for_a_backup_or_restore(services: Services, root: Path) -> None:
    with services.db.locked():  # as either holds it
        deleting, deleted = in_thread(lambda: delete_all(services))
        deleting.join(0.3)
        assert deleting.is_alive()
        assert (root / "files" / MEETING).exists()
    deleting.join(10)
    assert len(deleted) == 1


def link_folder(link: Path, target: Path) -> None:
    """A junction on Windows, which needs no special rights, and a symbolic link elsewhere."""
    link.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    write(tmp_path / "outside" / "keep.txt", b"keep")
    return tmp_path / "outside"


def assert_untouched(outside: Path) -> None:
    assert names(outside) == ["keep.txt"]
    assert (outside / "keep.txt").read_bytes() == b"keep"


@pytest.mark.parametrize(
    "name", ["files/link", "logs/link", "db/link", "restore-staging/files", "files.old/a/link"]
)
def test_a_link_inside_is_removed_and_not_followed(
    services: Services, root: Path, outside: Path, name: str
) -> None:
    link_folder(root / name, outside)
    result = delete_all(services)
    assert (result.ok, result.remaining) == (True, [])
    assert not os.path.lexists(root / name)
    assert_untouched(outside)


@pytest.mark.parametrize("name", ["files", "logs", "db.old", "restore-leftovers", "db.damaged-1"])
def test_data_behind_a_linked_folder_is_said_to_remain(
    start: Start, root: Path, outside: Path, name: str
) -> None:
    """The app wrote through the link, which is removed; what it leads to is not."""
    root.mkdir()
    link_folder(root / name, outside)
    services = start()
    result = delete_all(services)
    assert (result.ok, result.remaining) == (False, [name])
    assert not (root / name).is_junction() and not (root / name).is_symlink()
    assert_untouched(outside)
    assert_fresh(services)


def test_a_link_to_an_empty_folder_leaves_nothing(start: Start, root: Path, tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    root.mkdir()
    link_folder(root / "files.old", tmp_path / "empty")
    assert delete_all(start()).ok
    assert (tmp_path / "empty").is_dir()


@pytest.mark.parametrize("name", ["files/link", "logs/shell.log"])
def test_a_symbolic_link_to_a_file(
    services: Services, root: Path, outside: Path, name: str
) -> None:
    try:
        (root / name).symlink_to(outside / "keep.txt")
    except OSError:
        pytest.skip("symbolic links cannot be made here")
    assert delete_all(services).ok
    assert not os.path.lexists(root / name)
    assert_untouched(outside)


def test_a_shell_log_with_another_name_is_not_emptied(
    services: Services, root: Path, outside: Path
) -> None:
    os.link(outside / "keep.txt", root / "logs" / "shell.log")
    assert delete_all(services).ok
    assert not (root / "logs" / "shell.log").exists()
    assert_untouched(outside)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows keeps open files")
def test_a_file_held_open_on_windows(services: Services, root: Path) -> None:
    with (root / "files" / MEETING).open("rb"):
        result = delete_all(services)
    assert (result.ok, result.remaining) == (False, [f"files/{MEETING}"])
    assert_fresh(services)


def test_a_shell_log_held_open(services: Services, root: Path) -> None:
    with (root / "logs" / "shell.log").open("ab", buffering=0) as shell:
        shell.write(b"old entry\n")
        result = delete_all(services)
        shell.write(b"new entry\n")
    assert result.ok
    assert (root / "logs" / "shell.log").read_bytes() == b"new entry\n"


@pytest.mark.skipif(
    sys.platform == "win32" or getattr(os, "geteuid", lambda: 1)() == 0,
    reason="needs POSIX permissions that apply",
)
def test_permission_denied_on_linux(services: Services, root: Path, start: Start) -> None:
    (root / "files").chmod(0o500)
    try:
        result = delete_all(services)
    finally:
        (root / "files").chmod(0o700)
    assert (result.ok, result.remaining) == (False, [f"files/{MEETING}"])
    services.db.close()
    assert start().db.state is DataState.OK


def test_the_database_goes_after_what_depends_on_it_and_before_its_side_files(
    services: Services, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Interrupted, no copy of the database is left to read as lost data."""
    services.db.close()
    assert services.logging is not None
    services.logging.close()
    for name in [
        "backup-0.tmp",
        "scribe.db-journal",
        "scribe.db-shm",
        "scribe.db-wal",
        "scribe.db.new",
        "scribe.pre-v0.db",
        "zz",
    ]:
        write(root / "db" / name)
    removed: list[str] = []
    unlink = Path.unlink

    def record(self: Path, missing_ok: bool = False) -> None:
        if self.parent == root / "db":
            removed.append(self.name)
        unlink(self, missing_ok)

    monkeypatch.setattr(Path, "unlink", record)
    assert remove_data(DataPaths(root)) == []
    assert removed == [
        "backup-0.tmp",
        "scribe.db.new",
        "scribe.pre-v0.db",
        "zz",
        "scribe.db",
        "scribe.db-journal",
        "scribe.db-shm",
        "scribe.db-wal",
    ]


windows_only = pytest.mark.skipif(
    sys.platform != "win32", reason="only Windows refuses to delete read-only files"
)


def read_only(path: Path) -> bool:
    return not path.stat().st_mode & stat.S_IWRITE


@windows_only
@pytest.mark.parametrize("name", ["files/old.flac", "db.old/scribe.db", "logs/shell.log"])
def test_a_read_only_file_is_deleted(services: Services, root: Path, name: str) -> None:
    write(root / name).chmod(stat.S_IREAD)
    result = delete_all(services)
    assert (result.ok, result.remaining) == (True, [])


@windows_only
def test_a_read_only_file_with_another_name_keeps_its_attribute(
    services: Services, root: Path, outside: Path
) -> None:
    """The attribute belongs to the file, so clearing it would change the other name too."""
    os.link(outside / "keep.txt", root / "files" / "linked")
    (outside / "keep.txt").chmod(stat.S_IREAD)
    try:
        result = delete_all(services)
        assert (result.ok, result.remaining) == (False, ["files/linked"])
        assert read_only(outside / "keep.txt")
        assert_untouched(outside)
    finally:
        (outside / "keep.txt").chmod(stat.S_IWRITE)


@windows_only
def test_a_read_only_file_that_is_also_held_open(services: Services, root: Path) -> None:
    held = write(root / "files" / "held")
    with held.open("rb"):
        held.chmod(stat.S_IREAD)
        result = delete_all(services)
    assert (result.ok, result.remaining) == (False, ["files/held"])


def test_the_tray_update_item_goes_after_an_error_midway(
    services: Services, lines: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(paths: DataPaths) -> list[str]:
        raise RuntimeError("midway")

    monkeypatch.setattr("scribe.server.services.remove_data", fail)
    services.tray.set_update("9.9.9")
    with pytest.raises(RuntimeError):
        delete_all(services)
    assert "9.9.9" not in lines[-1]


def test_every_calendar_table_is_empty_after_delete_all(tmp_path: Path) -> None:
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import func, select

    from scribe.core.calendar_types import (
        CalendarInfo,
        Platform,
        RuleAction,
        RuleScope,
        SourceEvent,
    )
    from scribe.storage.calendar import CalendarStore
    from scribe.storage.models import Base
    from tests.storage.helpers import opened

    paths = DataPaths(tmp_path / "data")
    assert paths.prepare() is None
    now = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
    db = opened(paths.db_dir)
    calendar = CalendarStore(db)
    account = calendar.add_account(
        vendor_id="google",
        address="me@example.com",
        display_name="Me",
        client_id="id",
        authority=None,
        registration_source="own",
        now=now,
    )
    calendar.replace_calendars(account.id, [CalendarInfo("cal", "Main", True)])
    calendar.set_watched(account.id, ["cal"])
    start = now + timedelta(days=1)
    calendar.apply_events(
        account.id,
        "cal",
        [
            SourceEvent(
                account_id=account.id,
                calendar_id="cal",
                event_id="e1",
                etag=None,
                ical_uid="u",
                series_key="u",
                dedupe_key="u",
                title="Standup",
                start=start,
                end=start + timedelta(hours=1),
                organiser_name="Org",
                organiser_address="org@example.com",
                platform=Platform.NONE,
                join_url=None,
            )
        ],
        [],
        replace_all=False,
    )
    calendar.add_rule(RuleScope.SERIES, "u", RuleAction.NEVER, now)
    calendar.add_rule(RuleScope.ORGANISER, "org@example.com", RuleAction.ALWAYS, now)
    calendar_tables = [
        t
        for t in Base.metadata.sorted_tables
        if t.name.startswith(("calendar_", "meeting", "reminder_"))
    ]
    assert {t.name for t in calendar_tables} == {
        "calendar_accounts",
        "calendar_watched",
        "meetings",
        "meeting_sources",
        "reminder_rules",
    }
    with db.session() as session:
        assert all(session.scalar(select(func.count()).select_from(t)) for t in calendar_tables)
    db.close()

    assert remove_data(paths) == []

    fresh = opened(paths.db_dir)
    try:
        with fresh.session() as session:
            assert [
                session.scalar(select(func.count()).select_from(t)) for t in calendar_tables
            ] == [0] * len(calendar_tables)
    finally:
        fresh.close()
