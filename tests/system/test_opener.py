import subprocess
from pathlib import Path
from typing import Any

import pytest

from scribe.system.opener import SystemFolderOpener


def test_windows_uses_startfile(tmp_path: Path) -> None:
    seen: list[Path] = []
    SystemFolderOpener("win32", startfile=seen.append).open(tmp_path)
    assert seen == [tmp_path]


def test_windows_without_startfile_fails(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        SystemFolderOpener("win32", startfile=None).open(tmp_path)


def test_linux_restores_library_path(tmp_path: Path) -> None:
    calls: list[tuple[Any, Any]] = []
    env = {"LD_LIBRARY_PATH": "/tmp/_MEI1", "LD_LIBRARY_PATH_ORIG": "/usr/lib/x", "HOME": "/h"}
    SystemFolderOpener("linux", run=lambda *a, **k: calls.append((a, k)), env=env).open(tmp_path)
    args, kwargs = calls[0]
    assert args[0] == ["xdg-open", str(tmp_path)]
    assert kwargs["env"]["LD_LIBRARY_PATH"] == "/usr/lib/x" and kwargs["check"]
    assert "LD_LIBRARY_PATH_ORIG" not in kwargs["env"]
    assert kwargs["timeout"] == 10 and not kwargs.get("shell")
    assert kwargs["stdout"] == subprocess.DEVNULL and kwargs["stderr"] == subprocess.DEVNULL
    assert "capture_output" not in kwargs
    assert env["LD_LIBRARY_PATH"] == "/tmp/_MEI1"  # the core's own is untouched


def test_linux_removes_library_path_without_original(tmp_path: Path) -> None:
    calls: list[tuple[Any, Any]] = []
    env = {"LD_LIBRARY_PATH": "/tmp/_MEI1", "HOME": "/h"}
    SystemFolderOpener("linux", run=lambda *a, **k: calls.append((a, k)), env=env).open(tmp_path)
    assert "LD_LIBRARY_PATH" not in calls[0][1]["env"]
    assert calls[0][1]["env"]["HOME"] == "/h"


@pytest.mark.parametrize(
    "error",
    [
        subprocess.CalledProcessError(3, "xdg-open"),
        subprocess.TimeoutExpired("xdg-open", 10),
        FileNotFoundError("xdg-open"),
    ],
)
def test_linux_failures_are_oserrors(tmp_path: Path, error: Exception) -> None:
    def run(*args: Any, **kwargs: Any) -> None:
        raise error

    with pytest.raises(OSError):
        SystemFolderOpener("linux", run=run, env={}).open(tmp_path)


def test_linux_empty_original_removes_the_library_path(tmp_path: Path) -> None:
    calls: list[tuple[Any, Any]] = []
    env = {"LD_LIBRARY_PATH": "/tmp/_MEI1", "LD_LIBRARY_PATH_ORIG": ""}
    SystemFolderOpener("linux", run=lambda *a, **k: calls.append((a, k)), env=env).open(tmp_path)
    assert "LD_LIBRARY_PATH" not in calls[0][1]["env"]
