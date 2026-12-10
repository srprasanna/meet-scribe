"""A backup of the user's data (design D11): one zip of the database and every file it lists.

Layout: `manifest.json`, `db/scribe.db` and `files/<path>`. Secrets are in neither, so none are
copied. The zip is built under another name and renamed only when complete.
"""

import json
import logging
import os
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from itertools import count
from pathlib import Path
from typing import BinaryIO
from zipfile import ZIP_DEFLATED, ZipFile

from scribe import __version__
from scribe.core.datadir import DataPaths
from scribe.core.ports import DataUnavailable
from scribe.storage.database import Database
from scribe.storage.files import FileStore, discard, sync_folder

log = logging.getLogger(__name__)

FORMAT = 1

_INSIDE = "A backup cannot be saved inside the app's data folder. Choose another place."
_MISSING = "The backup was not made, because some files are missing or cannot be read."
_NO_DATA = "The backup was not made, because the app's data cannot be used."
_NOT_SAVED = (
    "The backup could not be saved. Check that there is enough free space and that the place you "
    "chose can be written to, then try again."
)


@dataclass(frozen=True)
class BackupResult:
    ok: bool
    error: str | None = None
    """Safe to show."""
    missing: list[str] = field(default_factory=list[str])
    """Listed files that could not be included, relative to the files folder."""


class _Unreadable(Exception):
    def __init__(self, name: str) -> None:
        super().__init__()
        self.name = name


def create_backup(db: Database, files: FileStore, root: Path, destination: Path) -> BackupResult:
    """Saves a backup as `destination`, replacing what is there only if all of it succeeds."""
    try:
        paths = DataPaths(root)
        folder = destination.parent.resolve()
        # Both where the name is and, if it is a link, where it leads.
        if _is_inside(
            (folder, destination.resolve()), (root, paths.db_dir, files.files_dir, paths.logs)
        ):
            return BackupResult(False, _INSIDE)
        with db.locked():  # so that the database and the list of files are of one moment
            with db.transaction() as conn:
                version = conn.execute("PRAGMA user_version").fetchone()[0]
            listed = files.list_files()
            if missing := [file.path for file in listed if file.missing]:
                log.warning("The backup failed: %d files are missing", len(missing))
                return BackupResult(False, _MISSING, missing)
            _write(
                db, files.files_dir, version, [f.path for f in listed], folder / destination.name
            )
    except _Unreadable as error:
        log.warning("The backup failed: a file could not be read")
        return BackupResult(False, _MISSING, [error.name])
    except DataUnavailable:
        log.warning("The backup failed: the data cannot be used")
        return BackupResult(False, _NO_DATA)
    except Exception as error:
        log.warning("The backup failed: %s", type(error).__name__)  # its text can hold paths
        log.debug("Why the backup failed", exc_info=True)
        return BackupResult(False, _NOT_SAVED)
    log.info("Backup saved")
    return BackupResult(True)


def _write(
    db: Database, files_dir: Path, version: int, names: Sequence[str], destination: Path
) -> None:
    assert db.path  # a database that can be used has one
    # In the data folder, so that nothing but the backup is ever put where the user chose.
    snapshot = db.path.with_name(f"backup-{uuid.uuid4().hex}.tmp")
    manifest = {
        "format": FORMAT,
        "schema_version": version,
        "app_version": __version__,
        "files": list(names),
    }
    partial: Path | None = None
    try:
        db.snapshot(snapshot)
        partial, out = _create_partial(destination)
        with out:
            # Files are stored as they are: audio hardly compresses.
            with ZipFile(out, "w", strict_timestamps=False) as archive:
                archive.writestr("manifest.json", json.dumps(manifest), ZIP_DEFLATED)
                archive.write(snapshot, "db/scribe.db", ZIP_DEFLATED)
                for name in names:
                    _add(archive, files_dir / name, name)
            out.flush()
            os.fsync(out.fileno())  # or a power cut could leave an incomplete backup in place
        os.replace(partial, destination)
        partial = None
    finally:
        if partial:
            discard(partial)
        discard(snapshot)
    try:
        sync_folder(destination.parent)
    except OSError as error:  # the backup is in place, so this is not a failure to report
        log.debug("Could not sync the folder of the backup: %s", error.strerror)


def _add(archive: ZipFile, source: Path, name: str) -> None:
    try:
        archive.write(source, f"files/{name}")
    except OSError:
        # The error does not say which side failed.
        if _can_read(source):
            raise
        raise _Unreadable(name) from None


def _can_read(path: Path) -> bool:
    try:
        if not path.is_file():
            return False
        with path.open("rb") as file:
            while file.read(1 << 20):
                pass
    except OSError:
        return False
    return True


def _create_partial(destination: Path) -> tuple[Path, BinaryIO]:
    """A new file beside `destination`; one already there is someone else's and is left alone."""
    for number in count():
        suffix = f".partial-{number}" if number else ".partial"
        partial = destination.with_name(destination.name + suffix)
        try:
            return partial, partial.open("xb")
        except FileExistsError:
            continue
    raise AssertionError("unreachable")


def _is_inside(places: Sequence[Path], folders: Sequence[Path]) -> bool:
    """Whether any of `places` is, or is under, any of `folders`.

    Folders are compared as the file system knows them, not by their names, which can differ in
    case or go through links.
    """
    owned = [status for folder in folders if (status := _status(folder))]
    return any(
        os.path.samestat(status, other)
        for place in places
        for candidate in (place, *place.parents)
        if (status := _status(candidate))
        for other in owned
    )


def _status(path: Path) -> os.stat_result | None:
    try:
        return path.stat()
    except OSError:
        return None
