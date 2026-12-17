"""Recordings and other large files (design D2): the files sit in the data folder, and the
database holds their details and location.

Names and paths of files say what a meeting was, so they are kept out of errors and logs.
"""

import errno
import json
import logging
import ntpath
import os
import shutil
import sqlite3
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import count
from pathlib import Path, PurePath
from typing import Any, BinaryIO

from scribe.storage.database import Database, present

log = logging.getLogger(__name__)

_PARTIAL = ".part"


class FileSaveFailed(Exception):
    """A file could not be saved. The message names no path and is safe to show."""


@dataclass(frozen=True)
class StoredFile:
    id: int
    kind: str
    path: str
    """Relative to the files folder, `/`-separated."""
    size: int
    created_at: str
    """ISO 8601, UTC."""
    details: dict[str, Any]
    missing: bool
    """It is no longer there, or cannot be read."""


class FileStore:
    """Operations raise `DataUnavailable` when the database cannot be used."""

    def __init__(self, db: Database, files_dir: Path) -> None:
        self._db = db
        self.files_dir = files_dir
        # For creating, renaming and removing partial files. Windows refuses to create a name that
        # another thread is just renaming or removing.
        self._names = threading.Lock()
        # Many files can be saved at once, but none while `paused`.
        self._gate = threading.Condition()
        self._saving = 0
        self._paused = False

    @contextmanager
    def paused(self) -> Iterator[None]:
        """Waits for the files being saved, and keeps new ones waiting until the block ends. For
        replacing the files folder. One caller at a time. Lock order: `ProviderService.paused`,
        which can wait for the user, `JobRunner.paused`, `Onboarding.paused`, then this, then
        `Database.locked`.
        """
        with self._gate:
            self._gate.wait_for(lambda: not self._paused)
            self._paused = True
        try:
            with self._gate:
                self._gate.wait_for(lambda: not self._saving)
            yield
        finally:
            with self._gate:
                self._paused = False
                self._gate.notify_all()

    def add(
        self, kind: str, name: str, source: BinaryIO, details: Mapping[str, Any] = {}
    ) -> StoredFile:
        """Saves what `source` holds as `name`, or with a number added if that is taken.

        Nothing is listed, and nothing is left behind, unless all of it was saved.
        """
        check_name(name)
        text = json.dumps(dict(details), allow_nan=False)
        try:
            with self._saving_now():
                with self._db.transaction():
                    pass  # no files beside data that cannot be used
                return self._save(kind, name, source, text)
        except OSError as error:
            reason = error.strerror or type(error).__name__  # `str(error)` has the path
        except sqlite3.Error as error:
            reason = str(error)
        # Raised out here so that the original error, and its path, is not attached.
        raise FileSaveFailed(f"Could not save the file: {reason}")

    def list_files(self) -> list[StoredFile]:
        with self._db.transaction() as conn:
            rows = conn.execute(
                "SELECT id, kind, path, size, created_at, details FROM files ORDER BY id"
            ).fetchall()
        return [
            StoredFile(
                id, kind, path, size, created_at, json.loads(details), self._is_missing(path)
            )
            for id, kind, path, size, created_at, details in rows
        ]

    @contextmanager
    def _saving_now(self) -> Iterator[None]:
        with self._gate:
            self._gate.wait_for(lambda: not self._paused)
            self._saving += 1
        try:
            yield
        finally:
            with self._gate:
                self._saving -= 1
                self._gate.notify_all()

    def _save(self, kind: str, name: str, source: BinaryIO, details: str) -> StoredFile:
        with self._names:
            path, partial, file = self._reserve(name)
        target = self.files_dir / path
        unlisted: Path | None = partial  # what to remove if this does not finish
        try:
            with file:
                shutil.copyfileobj(source, file)
                file.flush()
                os.fsync(file.fileno())
                size = file.tell()
            with self._names:
                _publish(partial, target)
            unlisted = target
            sync_folder(self.files_dir)
            created_at = datetime.now(UTC).isoformat()
            with self._db.transaction() as conn:
                row = conn.execute(
                    "INSERT INTO files(kind, path, size, created_at, details)"
                    " VALUES (?, ?, ?, ?, ?) RETURNING id",
                    (kind, path, size, created_at, details),
                ).fetchone()
            unlisted = None
        finally:
            if unlisted:
                with self._names:
                    discard(unlisted)
        return StoredFile(row[0], kind, path, size, created_at, json.loads(details), False)

    def _reserve(self, name: str) -> tuple[str, Path, BinaryIO]:
        """A free name, its partial file and that file open for writing.

        Only one caller can create a partial file, so holding it holds the name. Hold `_names`.
        """
        stem, suffix = PurePath(name).stem, PurePath(name).suffix
        for number in count():
            candidate = f"{stem}-{number}{suffix}" if number else name
            partial = self.files_dir / (candidate + _PARTIAL)
            try:
                file = partial.open("xb")
            except FileExistsError:
                continue
            free = False
            try:
                free = not present(self.files_dir / candidate) and not self._is_listed(candidate)
            finally:
                if not free:
                    file.close()
                    discard(partial)
            if free:
                return candidate, partial, file
        raise AssertionError("unreachable")

    def _is_listed(self, path: str) -> bool:
        """A missing file keeps its name. Case is ignored, as Windows does."""
        with self._db.transaction() as conn:
            rows = conn.execute("SELECT path FROM files").fetchall()
        return path.casefold() in {row[0].casefold() for row in rows}

    def _is_missing(self, path: str) -> bool:
        file = self.files_dir / path
        try:
            if not file.is_file():  # first, as opening a pipe would wait for ever
                return True
            with file.open("rb"):
                return False
        except OSError:
            return True


def check_name(name: str) -> None:
    """Refuses, on every system, what is not a plain file name on Windows or Linux."""
    if (
        not _is_text(name)
        or name in ("", ".", "..")
        or any(character in name for character in "/\\:")
        or ntpath.isreserved(name)  # device names, odd characters, a final dot or space
        or name.lower().endswith(_PARTIAL)  # ours, for a file still being written
    ):
        raise ValueError("Not a usable file name")


def _is_text(name: str) -> bool:
    """False for a name with bytes that were never text, which the database cannot hold."""
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _publish(partial: Path, target: Path) -> None:
    """Gives the finished file its name, never replacing another file."""
    try:
        os.link(partial, target)  # unlike renaming on POSIX, fails if the name is taken
    except FileExistsError:
        raise
    except OSError:  # no hard links here
        if present(target):
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST)) from None
        os.rename(partial, target)
    else:
        discard(partial)


def sync_folder(folder: Path) -> None:
    """Makes a new name in `folder` survive a power cut. Windows cannot open a folder to do so."""
    if os.name == "nt":
        return
    descriptor = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    except OSError as error:
        if error.errno != errno.EINVAL:  # a file system that cannot sync folders
            raise
    finally:
        os.close(descriptor)


def discard(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as error:
        log.warning("Could not remove an unfinished file: %s", error.strerror)
        log.debug("The unfinished file is %s", path)
