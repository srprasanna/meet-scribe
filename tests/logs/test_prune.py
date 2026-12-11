import os
import time
from pathlib import Path

import pytest

from scribe.logs.prune import prune_logs


def make(path: Path, age_days: float, size: int = 1) -> Path:
    path.write_bytes(b"x" * size)
    then = time.time() - age_days * 86400
    os.utime(path, (then, then))
    return path


def test_removes_older_than_14_days(tmp_path: Path) -> None:
    old = make(tmp_path / "shell_old.log", age_days=15)
    new = make(tmp_path / "core.log", age_days=13)
    prune_logs(tmp_path, time.time())
    assert not old.exists() and new.exists()


def test_removes_oldest_first_over_size(tmp_path: Path) -> None:
    a, b, c = (
        make(tmp_path / n, age_days=d, size=10)
        for n, d in [("a.log", 3), ("b.log", 2), ("c.log", 1)]
    )
    prune_logs(tmp_path, time.time(), max_bytes=20)
    assert [p.exists() for p in (a, b, c)] == [False, True, True]


def test_locked_file_is_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    make(tmp_path / "a.log", age_days=20)

    def locked(*_a: object, **_k: object) -> None:
        raise PermissionError

    monkeypatch.setattr(Path, "unlink", locked)
    prune_logs(tmp_path, time.time())


def test_a_locked_file_still_counts_so_the_next_oldest_goes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = make(tmp_path / "a.log", age_days=3, size=10)
    b = make(tmp_path / "b.log", age_days=2, size=10)
    c = make(tmp_path / "c.log", age_days=1, size=10)
    unlink = Path.unlink

    def a_is_locked(path: Path, missing_ok: bool = False) -> None:
        if path == a:
            raise PermissionError
        unlink(path, missing_ok)

    monkeypatch.setattr(Path, "unlink", a_is_locked)
    prune_logs(tmp_path, time.time(), max_bytes=20)
    assert [p.exists() for p in (a, b, c)] == [True, False, True]


def test_rotated_core_files_are_pruned_and_other_things_are_left(tmp_path: Path) -> None:
    backup = make(tmp_path / "core.log.7", age_days=20)
    other = make(tmp_path / "notes.txt", age_days=20)
    folder = tmp_path / "old.log"
    folder.mkdir()
    os.utime(folder, (0, 0))
    prune_logs(tmp_path, time.time())
    assert not backup.exists() and other.exists() and folder.is_dir()


def test_the_shells_open_file_is_emptied_not_removed(tmp_path: Path) -> None:
    # The shell holds it open: removed, its later entries would go nowhere.
    shell = make(tmp_path / "shell.log", age_days=20, size=10)
    with shell.open("ab") as held:
        os.utime(shell, (0, 0))
        prune_logs(tmp_path, time.time())
        held.write(b"later")
    assert shell.read_bytes() == b"later"


def test_the_shells_open_file_is_emptied_when_over_size(tmp_path: Path) -> None:
    shell = make(tmp_path / "shell.log", age_days=3, size=10)
    new = make(tmp_path / "core.log", age_days=1, size=10)
    prune_logs(tmp_path, time.time(), max_bytes=10)
    assert shell.stat().st_size == 0 and new.stat().st_size == 10


def test_missing_folder_does_not_raise(tmp_path: Path) -> None:
    prune_logs(tmp_path / "gone", time.time())
