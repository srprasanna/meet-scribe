"""Unpacking and checking a backup before it can replace the user's data (design D19).

The chosen file, and the database in it, are untrusted. Everything happens in a staging folder
beside the current data, which is not touched here. Names in a backup say what a meeting was, so
they are kept out of errors and logs.
"""

import json
import logging
import os
import shutil
import sqlite3
import struct
import zlib
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
from typing import Any, cast
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

from scribe.core.ports import RecordingState
from scribe.storage.backup import FORMAT, is_inside
from scribe.storage.database import Database, DataState
from scribe.storage.files import check_name, sync_folder
from scribe.storage.migrations import MIGRATIONS

log = logging.getLogger(__name__)

STAGING = "restore-staging"

_MANIFEST = "manifest.json"
_DATABASE = "db/scribe.db"
# Far above what a real list of files needs.
_MANIFEST_LIMIT = 16 * 1024 * 1024

_RECORDING = (
    "A backup cannot be restored while a recording is in progress. "
    "Stop the recording, then try again."
)
_NEWER_DATA = (
    "A backup cannot be restored over data written by a newer version of the app. "
    "Update the app first."
)
_INVALID = "This file is not a complete, readable backup."
_NEWER_BACKUP = "This backup was made by a newer version of the app. Update the app to restore it."
_DAMAGED = "This backup cannot be restored, because the database in it is damaged."
_NOT_UPGRADED = "This backup was made by an older version of the app and could not be upgraded."
_INSIDE = "Move the backup out of the app's data folder, then choose it again."
_NO_SPACE = (
    "There is not enough free space to restore this backup. Free some space on the disk that "
    "holds the app's data folder, then try again."
)
_NOT_UNPACKED = (
    "The backup could not be unpacked. Check that the file can still be read and that there is "
    "enough free space on the disk that holds the app's data folder, then try again."
)
# What reading a file that is not a sound zip, or not the manifest we wrote, can raise.
_UNREADABLE = (
    BadZipFile,
    zlib.error,
    struct.error,
    EOFError,
    NotImplementedError,
    ValueError,
    RecursionError,
)


class RestoreRefused(Exception):
    """The backup was not restored. The message is safe to show."""


def stage_restore(source: Path, root: Path, db_state: DataState, recording: RecordingState) -> Path:
    """Unpacks `source` into `root / STAGING`, holding `db/` and `files/`, checked and upgraded.

    `db_state` is that of the current data. Raises `RestoreRefused`. Nothing is left behind unless
    all of it succeeds. Must not run twice at once.
    """
    if recording.is_recording():
        raise RestoreRefused(_RECORDING)
    if db_state is DataState.NEWER:
        raise RestoreRefused(_NEWER_DATA)
    staging = root / STAGING
    # A backup in there would be removed along with what an earlier attempt left.
    if is_inside((source.resolve(),), (staging,)):
        raise RestoreRefused(_INSIDE)
    done = False
    try:
        _remove(staging)
        _stage(source, root, staging)
        done = True
    except RestoreRefused:
        log.warning("The backup was refused")
        raise
    except _UNREADABLE:
        log.warning("The backup was refused: it is not a sound backup")
        log.debug("Why the backup was refused", exc_info=True)
        raise RestoreRefused(_INVALID) from None
    except Exception as error:
        log.warning("The backup could not be unpacked: %s", type(error).__name__)
        log.debug("Why the backup could not be unpacked", exc_info=True)
        raise RestoreRefused(_NOT_UNPACKED) from None
    finally:
        if not done:
            _discard(staging)
    return staging


def _stage(source: Path, root: Path, staging: Path) -> None:
    with ZipFile(source) as archive:
        entries = _entries(archive)
        names = _listed(archive, entries)
        wanted = [_DATABASE, *(f"files/{name}" for name in names)]
        if any(name not in entries for name in wanted):
            raise RestoreRefused(_INVALID)
        chosen = [entries[name] for name in wanted]
        if not all(map(_is_plain, chosen)):
            raise RestoreRefused(_INVALID)
        # No entry yields more than it declares. Upgrading copies the database once more.
        needed = sum(info.file_size for info in chosen) + entries[_DATABASE].file_size
        if needed > shutil.disk_usage(root).free:
            raise RestoreRefused(_NO_SPACE)
        for folder in (staging, staging / "db", staging / "files"):
            folder.mkdir()
        for name, info in zip(wanted, chosen, strict=True):
            _extract(archive, info, staging / name)
    database = staging / "db" / "scribe.db"
    _check_schema(database)
    _open_and_check(database, names)
    # So that what is later renamed into place survives a power cut.
    for folder in (staging / "db", staging / "files", staging, root):
        sync_folder(folder)


def _entries(archive: ZipFile) -> dict[str, ZipInfo]:
    """Every entry by name, refusing the backup if any name is unsafe on Windows or Linux."""
    entries: dict[str, ZipInfo] = {}
    seen: set[str] = set()
    for info in archive.infolist():
        name = info.orig_filename  # `filename` has been cut at a null and, on Windows, rewritten
        bare = name.removesuffix("/")  # a folder
        for part in bare.split("/"):
            check_name(part)
        if name != info.filename or bare.casefold() in seen:
            raise RestoreRefused(_INVALID)
        seen.add(bare.casefold())
        entries[name] = info
    return entries


def _is_plain(info: ZipInfo) -> bool:
    """Stored or deflated, with no password: others could unpack without limit into memory."""
    return info.compress_type in (ZIP_STORED, ZIP_DEFLATED) and not info.flag_bits & 1


def _listed(archive: ZipFile, entries: dict[str, ZipInfo]) -> list[str]:
    """The names of the files that the manifest lists."""
    info = entries.get(_MANIFEST)
    if info is None or not _is_plain(info):
        raise RestoreRefused(_INVALID)
    with archive.open(info) as file:
        content = file.read(_MANIFEST_LIMIT + 1)
    if len(content) > _MANIFEST_LIMIT:
        raise RestoreRefused(_INVALID)
    parsed: object = json.loads(content)
    if not isinstance(parsed, dict):
        raise RestoreRefused(_INVALID)
    manifest = cast("dict[str, Any]", parsed)
    format_, version = manifest.get("format"), manifest.get("schema_version")
    if type(format_) is not int or format_ < FORMAT:
        raise RestoreRefused(_INVALID)
    if format_ > FORMAT:
        raise RestoreRefused(_NEWER_BACKUP)
    if type(version) is not int or version < 1:
        raise RestoreRefused(_INVALID)
    if version > len(MIGRATIONS):
        raise RestoreRefused(_NEWER_BACKUP)
    listed: object = manifest.get("files")
    if not isinstance(listed, list):
        raise RestoreRefused(_INVALID)
    names: list[str] = []
    for name in cast("list[object]", listed):
        if not isinstance(name, str):
            raise RestoreRefused(_INVALID)
        check_name(name)
        names.append(name)
    if len({name.casefold() for name in names}) != len(names):
        raise RestoreRefused(_INVALID)
    return names


def _extract(archive: ZipFile, info: ZipInfo, target: Path) -> None:
    with archive.open(info) as source, target.open("xb") as out:
        shutil.copyfileobj(source, out, 1 << 20)
        if out.tell() != info.file_size:
            raise RestoreRefused(_INVALID)
        out.flush()
        os.fsync(out.fileno())


def _check_schema(database: Path) -> None:
    """Refuses a database holding anything but what the app's own steps create.

    SQLite would run another's triggers, views and constraints, so this comes before any use of
    the database: reading the list of them runs none.
    """
    try:
        with closing(sqlite3.connect(database)) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > len(MIGRATIONS):
                raise RestoreRefused(_NEWER_BACKUP)
            if version < 1:
                raise RestoreRefused(_DAMAGED)
            found = _schema(conn)
    except sqlite3.Error as error:
        raise RestoreRefused(_DAMAGED) from error
    with closing(sqlite3.connect(":memory:")) as conn:
        for step in MIGRATIONS[:version]:
            for statement in step:
                conn.execute(statement)
        if found != _schema(conn):
            raise RestoreRefused(_INVALID)


def _schema(conn: sqlite3.Connection) -> list[tuple[Any, ...]]:
    return conn.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY name, type"
    ).fetchall()


def _open_and_check(database: Path, names: Sequence[str]) -> None:
    """Checks and upgrades the staged database as the app would, then checks what it lists."""
    db = Database(database, MIGRATIONS)
    try:
        db.open()
        if db.state is not DataState.OK:
            log.debug("The staged database cannot be used: %s", db.problem)
            if db.state is DataState.DAMAGED:
                raise RestoreRefused(_DAMAGED)
            if db.state is DataState.UPGRADE_FAILED:
                raise RestoreRefused(_NOT_UPGRADED)
            raise RestoreRefused(_NOT_UNPACKED)
        with db.transaction() as conn:
            paths = [row[0] for row in conn.execute("SELECT path FROM files")]
    finally:
        db.close()
    # The listed names are plain, so this also refuses a path that leads out of the files folder.
    if not set(paths) <= set(names):
        raise RestoreRefused(_INVALID)


def _remove(path: Path) -> None:
    """Removes what is at `path`. A link is removed itself, never what it leads to."""
    if path.is_junction():
        path.rmdir()
    elif path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _discard(staging: Path) -> None:
    try:
        _remove(staging)
    except OSError as error:  # the next attempt removes it first
        log.warning("Could not remove an unfinished restore: %s", error.strerror)
