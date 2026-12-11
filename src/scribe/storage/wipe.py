"""Removing the app's data (local-data: delete all).

Only what the app makes in the data folder is removed: the webview keeps its own data there too.
A link or junction is removed itself and never followed. Names of files say what a meeting was,
so they are returned to be shown but are not logged.
"""

import logging
import os
import re
import stat
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from scribe.core.datadir import DataPaths
from scribe.storage.restore import DAMAGED_KEPT, JOURNAL, LEFT_BY_RESTORE

log = logging.getLogger(__name__)

# Held open by the running shell: removed, its later entries would be lost, so it is emptied.
_SHELL_LOG = "logs/shell.log"
# Left in the root if the check that the folder can be written to is interrupted.
_PROBE = re.compile(r"\.probe-[0-9a-f]{32}")
_DATABASE = "scribe.db"
# What SQLite plays into the database beside it.
_SIDECARS = (_DATABASE + "-journal", _DATABASE + "-wal")


class DeleteRefused(Exception):
    """Nothing was deleted. The message is safe to show."""


@dataclass(frozen=True)
class DeleteResult:
    ok: bool
    """Everything was removed."""
    remaining: list[str]
    """What could not be removed, relative to the data folder and `/`-separated. "." means that
    the folder could not be searched.
    """
    credentials_remain: bool
    credentials_problem: str | None = None
    """Why, safe to show."""


def remove_data(paths: DataPaths) -> list[str]:
    """Removes all the app owns in the data folder, carrying on past what cannot be removed, and
    returns that. The folders `db`, `files` and `logs` themselves stay. The database and the log
    must be closed.
    """
    root = paths.root
    left: list[str] = []
    # The journal first: left beside an old copy, it would bring that copy back at the next start.
    journals = (JOURNAL, JOURNAL + ".new")
    for name in journals:
        _remove_owned(root / name, name, left)
    try:
        found = sorted(
            entry.name
            for entry in root.iterdir()
            if entry.name.startswith(DAMAGED_KEPT) or _PROBE.fullmatch(entry.name)
        )
    except FileNotFoundError, NotADirectoryError:  # no data folder, so nothing in it
        found = []
    except OSError:
        found = []
        left.append(".")
    # The files before the database: interrupted, a database then lists missing files, rather
    # than files being left with no database, which reads as lost data.
    _clear(paths.files, "files", left)
    for name in (*(name for name in LEFT_BY_RESTORE if name not in journals), *found):
        _remove_owned(root / name, name, left)
    _clear(paths.db_dir, "db", left)
    _clear(paths.logs, "logs", left)
    # A name that is not text could not be sent to be shown.
    return [name.encode("utf-8", "replace").decode() for name in left]


def _clear(folder: Path, name: str, left: list[str]) -> None:
    """Empties one of the folders that the app keeps."""
    try:
        if _is_link(folder) or not stat.S_ISDIR(folder.lstat().st_mode):
            _remove_owned(folder, name, left)
            return
        _empty(folder, name, left)
        # Windows can accept a removal that it has not carried out.
        for entry in folder.iterdir():
            inner = f"{name}/{entry.name}"
            if inner != _SHELL_LOG and not any(
                other == inner or other.startswith(inner + "/") for other in left
            ):
                left.append(inner)
    except FileNotFoundError, NotADirectoryError:
        return
    except OSError as error:
        _kept(name, error, left)


def _remove_owned(path: Path, name: str, left: list[str]) -> None:
    """As `_remove`, for what the app itself made. If that is now a link, the app wrote through
    it, so what it leads to is data that remains.
    """
    try:
        leads_on = _is_link(path) and _holds_something(path)
    except OSError:
        leads_on = False  # `_remove` meets the same and reports it
    _remove(path, name, left)
    if leads_on and name not in left:
        left.append(name)


def _remove(path: Path, name: str, left: list[str]) -> None:
    try:
        status = path.lstat()
        if path.is_junction():
            path.rmdir()
        elif stat.S_ISDIR(status.st_mode):
            before = len(left)
            _empty(path, name, left)
            if len(left) == before:
                path.rmdir()
        # Not a link, nor a file with another name elsewhere: emptying would reach that.
        elif name == _SHELL_LOG and _is_sole_file(status):
            _despite_read_only(path, status, lambda: os.truncate(path, 0))
        else:
            _despite_read_only(path, status, lambda: path.unlink(missing_ok=True))
    except FileNotFoundError, NotADirectoryError:
        return
    except OSError as error:
        _kept(name, error, left)


def _is_sole_file(status: os.stat_result) -> bool:
    """A regular file, not a link, with no other name."""
    return stat.S_ISREG(status.st_mode) and status.st_nlink == 1


def _despite_read_only(path: Path, status: os.stat_result, remove: Callable[[], None]) -> None:
    """Windows never removes or empties a read-only file, so the attribute is cleared and it is
    tried once more. Not with another name elsewhere, which would lose the attribute too.
    """
    try:
        remove()
    except PermissionError:
        read_only = not status.st_mode & stat.S_IWRITE
        if not (sys.platform == "win32" and read_only and _is_sole_file(status)):
            raise
        path.chmod(stat.S_IWRITE)
        remove()


def _removal_order(entry: Path) -> tuple[int, str]:
    """In `db`: what is only of use with the database, then it, then what SQLite keeps beside it.
    Interrupted, no copy is left without the database, which would read as lost data.
    """
    if entry.name == _DATABASE:
        return 1, entry.name
    return 2 if entry.name.startswith(_DATABASE + "-") else 0, entry.name


def _empty(folder: Path, name: str, left: list[str]) -> None:
    # If the database stays, what belongs to it stays with it.
    entries = sorted(folder.iterdir(), key=_removal_order if name == "db" else None)
    for entry in entries:
        inner = f"{name}/{entry.name}"
        if name == "db" and entry.name in _SIDECARS and f"db/{_DATABASE}" in left:
            left.append(inner)
        else:
            _remove(entry, inner, left)


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _holds_something(link: Path) -> bool:
    try:
        if not stat.S_ISDIR(link.stat().st_mode):
            return True
        return any(link.iterdir())
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _kept(name: str, error: OSError, left: list[str]) -> None:
    log.debug("Could not remove %s: %s", name, error.strerror)
    left.append(name)
