"""Putting a staged backup in place: after any failure or interruption the data is wholly the old
or wholly the restored, and the old is not deleted until the restore is committed."""

import io
import json
import logging
import os
import shutil
import sqlite3
import sys
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import NamedTuple

import pytest

from scribe.logs.redact import Redactor
from scribe.storage.backup import create_backup
from scribe.storage.database import DataState
from scribe.storage.files import FileStore
from scribe.storage.restore import (
    SWAP_STEPS,
    RecoveryFailed,
    private_folders,
    recover_restore,
    stage_restore,
    swap_in,
)
from tests.fakes.recording import FakeRecording
from tests.storage.helpers import digest_tree, opened

Contents = tuple[list[tuple[str, str]], dict[str, bytes]]

BEFORE_COMMIT = SWAP_STEPS[: SWAP_STEPS.index("commit")]


def make(root: Path, theme: str, files: dict[str, bytes]) -> None:
    for folder in (root / "db", root / "files"):
        folder.mkdir(parents=True)
    db = opened(root / "db")
    db.set("theme", theme)
    store = FileStore(db, root / "files")
    for name, content in files.items():
        store.add("recording", name, io.BytesIO(content))
    db.close()


def contents(root: Path) -> Contents:
    """The settings and every file, read without creating anything."""
    uri = (root / "db" / "scribe.db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        settings = conn.execute("SELECT key, value FROM settings ORDER BY key").fetchall()
    return settings, {path.name: path.read_bytes() for path in (root / "files").iterdir()}


class Staged(NamedTuple):
    root: Path
    backup: Path
    OLD: Contents
    NEW: Contents

    def contents(self) -> Contents:
        return contents(self.root)

    def names(self) -> list[str]:
        return sorted(path.name for path in self.root.iterdir())

    def stage(self) -> None:
        stage_restore(self.backup, self.root, DataState.OK, FakeRecording())


def new_env(tmp_path: Path, stage: bool = True) -> Staged:
    new, root, backup = tmp_path / "new", tmp_path / "data", tmp_path / "b.zip"
    make(new, "dark", {"a.flac": b"new-a", "b.flac": b"new-b"})
    db = opened(new / "db")
    assert create_backup(db, FileStore(db, new / "files"), new, backup).ok
    db.close()
    make(root, "light", {"a.flac": b"old-a", "old.flac": b"old-only"})
    env = Staged(root, backup, contents(root), contents(new))
    if stage:
        env.stage()
    return env


@pytest.fixture
def staged_env(tmp_path: Path) -> Staged:
    return new_env(tmp_path)


def assert_tidy(env: Staged, *kept: str) -> None:
    assert env.names() == sorted(["db", "files", *kept])


def crash_at(stop_at: str, error: type[BaseException] = KeyboardInterrupt) -> Callable[[str], None]:
    def crash(name: str) -> None:
        if name == stop_at:
            raise error

    return crash


def test_swap(staged_env: Staged) -> None:
    seen: list[str] = []
    swap_in(staged_env.root, False, seen.append)
    assert tuple(seen) == SWAP_STEPS
    assert staged_env.contents() == staged_env.NEW
    assert_tidy(staged_env)


@pytest.mark.parametrize("stop_at", SWAP_STEPS)
def test_interruption_never_mixes(stop_at: str, staged_env: Staged) -> None:
    with pytest.raises(KeyboardInterrupt):
        swap_in(staged_env.root, False, crash_at(stop_at))
    recover_restore(staged_env.root)
    expected = staged_env.OLD if stop_at in BEFORE_COMMIT else staged_env.NEW
    assert staged_env.contents() == expected
    assert not (staged_env.root / "restore.journal").exists()
    assert_tidy(staged_env)


class Faults:
    """Stands before every call that changes the file system, and can fail the `at`-th."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls = 0
        self.at = 0
        self.error: type[BaseException] = KeyboardInterrupt
        self.persist = False
        for owner, name in ((os, "rename"), (os, "replace"), (shutil, "rmtree"), (Path, "unlink")):
            monkeypatch.setattr(owner, name, self._wrap(getattr(owner, name), name))

    def _wrap(self, real: Callable[..., object], kind: str) -> Callable[..., object]:
        def call(*args: object, **kwargs: object) -> object:
            self.calls += 1
            if self.at and (self.calls == self.at or (self.persist and self.calls > self.at)):
                if kind == "rmtree":  # got part of the way
                    first = next((p for p in Path(str(args[0])).rglob("*") if p.is_file()), None)
                    if first:
                        os.remove(first)
                raise self.error(13, "denied")
            return real(*args, **kwargs)

        return call

    def arm(self, at: int, error: type[BaseException] = KeyboardInterrupt) -> None:
        self.calls, self.at, self.error, self.persist = 0, at, error, False


def run_until_clean(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    act: Callable[[Staged, Faults, int], bool],
    at_least: int,
) -> None:
    """Calls `act` with each fault position in turn, until the position is never reached."""
    for position in range(1, 60):
        env = new_env(tmp_path / str(position))
        with monkeypatch.context() as patch:
            if not act(env, Faults(patch), position):
                assert position > at_least, "the faults did not reach what they are meant to"
                return
    raise AssertionError("the faults never ran out")


def test_a_crash_before_any_change_to_the_file_system(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def act(env: Staged, faults: Faults, position: int) -> bool:
        faults.arm(position)
        try:
            swap_in(env.root, False)
        except KeyboardInterrupt:
            faults.arm(0)
            recover_restore(env.root)
            assert env.contents() in (env.OLD, env.NEW)
            assert_tidy(env)
            return True
        return False

    run_until_clean(tmp_path, monkeypatch, act, at_least=8)


@pytest.mark.parametrize("stop_at", SWAP_STEPS)
def test_a_crash_during_recovery(
    stop_at: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def act(env: Staged, faults: Faults, position: int) -> bool:
        with pytest.raises(KeyboardInterrupt):
            swap_in(env.root, False, crash_at(stop_at))
        faults.arm(position)
        interrupted = False
        try:
            recover_restore(env.root)
        except KeyboardInterrupt:
            interrupted = True
        faults.arm(0)
        recover_restore(env.root)
        assert env.contents() == (env.OLD if stop_at in BEFORE_COMMIT else env.NEW)
        assert_tidy(env)
        return interrupted

    run_until_clean(tmp_path, monkeypatch, act, at_least=0)


def test_one_failing_operation_is_rolled_back_or_the_restore_completes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def act(env: Staged, faults: Faults, position: int) -> bool:
        faults.arm(position, PermissionError)
        try:
            swap_in(env.root, False)
            expected = env.NEW
        except PermissionError:
            expected = env.OLD
        reached = faults.calls >= position
        faults.arm(0)
        assert env.contents() == expected  # without a restart
        recover_restore(env.root)
        assert env.contents() == expected
        return reached

    run_until_clean(tmp_path, monkeypatch, act, at_least=8)


def test_when_every_later_operation_fails_a_restart_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def act(env: Staged, faults: Faults, position: int) -> bool:
        faults.arm(position, PermissionError)
        faults.persist = True
        committed = True
        try:
            swap_in(env.root, False)
        except PermissionError:
            committed = False
        reached = faults.calls >= position
        faults.arm(0)
        recover_restore(env.root)
        assert env.contents() == (env.NEW if committed else env.OLD)
        return reached

    run_until_clean(tmp_path, monkeypatch, act, at_least=8)


def test_an_error_after_the_commit_is_not_a_failed_restore(staged_env: Staged) -> None:
    swap_in(staged_env.root, False, crash_at("commit", OSError))
    assert staged_env.contents() == staged_env.NEW
    assert_tidy(staged_env)


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses to move an open file")
@pytest.mark.parametrize("held", ["db/scribe.db", "files/old.flac"])
def test_a_file_held_open_by_another_program(held: str, staged_env: Staged) -> None:
    with (staged_env.root / held).open("rb"), pytest.raises(PermissionError):
        swap_in(staged_env.root, False)
    assert staged_env.contents() == staged_env.OLD
    assert_tidy(staged_env)


def test_cleanup_that_fails_is_finished_later(
    staged_env: Staged, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked(*args: object, **kwargs: object) -> None:
        raise PermissionError(13, "denied")

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "rmtree", locked)
        swap_in(staged_env.root, False)
        recover_restore(staged_env.root)  # still locked: no reason to stop using the new data
        assert (staged_env.root / "restore.journal").exists()
        assert staged_env.contents() == staged_env.NEW
    recover_restore(staged_env.root)
    assert_tidy(staged_env)


def test_nothing_is_deleted_before_the_commit_is_on_disk(
    staged_env: Staged, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing(folder: Path) -> None:
        journal = staged_env.root / "restore.journal"
        if journal.exists() and "swapped" in journal.read_text():
            raise OSError(5, "I/O error")

    monkeypatch.setattr("scribe.storage.restore.sync_folder", failing)
    swap_in(staged_env.root, False)
    assert (staged_env.root / "db.old" / "scribe.db").exists()
    assert (staged_env.root / "files.old" / "old.flac").exists()


def test_a_commit_without_the_restored_data_deletes_nothing(staged_env: Staged) -> None:
    with pytest.raises(KeyboardInterrupt):
        swap_in(staged_env.root, False, crash_at("commit"))
    shutil.rmtree(staged_env.root / "files")
    before = digest_tree(staged_env.root)
    with pytest.raises(RecoveryFailed):
        recover_restore(staged_env.root)
    assert digest_tree(staged_env.root) == before


@pytest.mark.parametrize(
    "journal",
    [
        b"",
        b"{",
        b"[]",
        b"{}",
        b"\xff\xfe",
        b"[" * 100_000,
        b'{"phase": "done", "keep_damaged": false}',
        b'{"phase": "swapped"}',
        b'{"phase": "swapped", "keep_damaged": 1}',
        None,  # a folder: it cannot be read at all
    ],
)
def test_a_journal_that_cannot_be_understood(journal: bytes | None, staged_env: Staged) -> None:
    with pytest.raises(KeyboardInterrupt):
        swap_in(staged_env.root, False, crash_at("db-in"))
    path = staged_env.root / "restore.journal"
    if journal is None:
        path.unlink()
        path.mkdir()
    else:
        path.write_bytes(journal)
    before = digest_tree(staged_env.root)
    with pytest.raises(RecoveryFailed) as failure:
        recover_restore(staged_env.root)
    assert str(staged_env.root) not in str(failure.value)
    assert digest_tree(staged_env.root) == before


def test_a_swap_does_not_start_over_an_unfinished_one(staged_env: Staged) -> None:
    with pytest.raises(KeyboardInterrupt):
        swap_in(staged_env.root, False, crash_at("files-aside"))
    before = digest_tree(staged_env.root)
    with pytest.raises(RecoveryFailed):
        swap_in(staged_env.root, False)
    assert digest_tree(staged_env.root) == before


@pytest.mark.parametrize("missing", ["db", "files"])
def test_a_swap_without_staged_data_changes_nothing(missing: str, staged_env: Staged) -> None:
    shutil.rmtree(staged_env.root / "restore-staging" / missing)
    with pytest.raises(RecoveryFailed):
        swap_in(staged_env.root, False)
    assert staged_env.contents() == staged_env.OLD
    assert not (staged_env.root / "restore.journal").exists()


def test_recovery_with_nothing_to_do(tmp_path: Path) -> None:
    recover_restore(tmp_path / "absent")
    (tmp_path / "file").write_text("x")
    recover_restore(tmp_path / "file" / "data")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["file"]


def test_recovery_removes_a_leftover_staging_folder(staged_env: Staged) -> None:
    recover_restore(staged_env.root)
    assert_tidy(staged_env)
    assert staged_env.contents() == staged_env.OLD


def test_old_data_without_a_journal_is_kept(tmp_path: Path) -> None:
    env = new_env(tmp_path, stage=False)
    for name in ("db.old", "files.old"):
        (env.root / name).mkdir()
        (env.root / name / "stale").write_bytes(name.encode())
    recover_restore(env.root)
    assert_tidy(env, "db.old", "files.old")
    env.stage()
    swap_in(env.root, False)
    assert env.contents() == env.NEW
    assert_tidy(env, "restore-leftovers")
    kept = env.root / "restore-leftovers"
    assert sorted(p.read_bytes() for p in kept.rglob("stale")) == [b"db.old", b"files.old"]


def test_stale_old_data_is_never_taken_for_the_current(tmp_path: Path) -> None:
    env = new_env(tmp_path)
    (env.root / "files.old").mkdir()
    (env.root / "files.old" / "stale").write_bytes(b"x")
    with pytest.raises(KeyboardInterrupt):
        swap_in(env.root, False, crash_at("db-aside"))
    recover_restore(env.root)
    assert env.contents() == env.OLD


@pytest.mark.parametrize("moved", [["db"], ["files"], ["db", "files"]])
def test_data_stranded_without_a_journal(moved: list[str], tmp_path: Path) -> None:
    env = new_env(tmp_path)
    for name in moved:
        os.rename(env.root / name, env.root / f"{name}.old")
    before = digest_tree(env.root)
    with pytest.raises(RecoveryFailed):
        recover_restore(env.root)
    assert digest_tree(env.root) == before


@pytest.mark.parametrize("stop_at", [*SWAP_STEPS, None])
@pytest.mark.parametrize("missing", [["db"], ["files"], ["db", "files"]])
def test_a_folder_missing_beforehand(
    missing: list[str], stop_at: str | None, tmp_path: Path
) -> None:
    env = new_env(tmp_path)
    for name in missing:
        shutil.rmtree(env.root / name)

    def current() -> tuple[dict[str, str], dict[str, str]]:
        db, files = env.root / "db", env.root / "files"
        return digest_tree(db), digest_tree(files)

    before = current()
    if stop_at is None:
        swap_in(env.root, False)
    else:
        with pytest.raises(KeyboardInterrupt):
            swap_in(env.root, False, crash_at(stop_at))
    recover_restore(env.root)
    if stop_at in BEFORE_COMMIT:
        assert current() == before
    else:
        assert env.contents() == env.NEW
    assert_tidy(env)


@pytest.fixture
def damaged_env(tmp_path: Path) -> Staged:
    env = new_env(tmp_path)
    (env.root / "db" / "scribe.db").write_bytes(b"damaged" * 100)
    return env


def damaged_copies(root: Path) -> list[Path]:
    return sorted(root.glob("db.damaged-*"))


def test_damaged_database_kept_aside(damaged_env: Staged) -> None:
    swap_in(damaged_env.root, True)
    (kept,) = damaged_copies(damaged_env.root)
    assert (kept / "scribe.db").read_bytes() == b"damaged" * 100
    assert len(kept.name) == len("db.damaged-YYYYmmddHHMMSS")
    assert damaged_env.contents() == damaged_env.NEW
    assert_tidy(damaged_env, kept.name)


@pytest.mark.parametrize("stop_at", SWAP_STEPS)
def test_a_damaged_database_survives_an_interruption(stop_at: str, damaged_env: Staged) -> None:
    with pytest.raises(KeyboardInterrupt):
        swap_in(damaged_env.root, True, crash_at(stop_at))
    recover_restore(damaged_env.root)
    if stop_at in BEFORE_COMMIT:
        folder = damaged_env.root / "db"
        assert not damaged_copies(damaged_env.root)
    else:
        (folder,) = damaged_copies(damaged_env.root)
    assert (folder / "scribe.db").read_bytes() == b"damaged" * 100


def test_a_second_damaged_database_does_not_replace_the_first(
    damaged_env: Staged, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("scribe.storage.restore._timestamp", lambda: "20260101000000")
    swap_in(damaged_env.root, True)
    damaged_env.stage()
    swap_in(damaged_env.root, True)
    assert [p.name for p in damaged_copies(damaged_env.root)] == [
        "db.damaged-20260101000000",
        "db.damaged-20260101000000-1",
    ]


@pytest.mark.parametrize(
    "folder",
    [
        "db.old",
        "files.old",
        "restore-staging/files",
        "restore-leftovers/20260101000000/files.old",
        "db.damaged-20260101000000",
        "db.damaged-20260101000000-1",
    ],
)
def test_paths_in_restore_folders_are_hidden_from_logs(folder: str, tmp_path: Path) -> None:
    redactor = Redactor()
    redactor.set_private_root(tmp_path / "files", *private_folders(tmp_path))
    for path in (tmp_path / folder / "standup.flac", tmp_path / folder / "q3" / "standup.flac"):
        assert "standup" not in redactor.redact(f"cannot remove {path!r}", logging.WARNING)
    assert "standup" in redactor.redact(f"{tmp_path / 'logs' / 'standup'}", logging.WARNING)


def test_the_journal_is_small_json(staged_env: Staged) -> None:
    with pytest.raises(KeyboardInterrupt):
        swap_in(staged_env.root, True, crash_at("journal"))
    journal = json.loads((staged_env.root / "restore.journal").read_bytes())
    assert journal == {"phase": "swapping", "keep_damaged": True}
