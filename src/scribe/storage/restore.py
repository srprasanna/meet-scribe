"""Replacing the user's data with a backup (design D19).

The chosen file, and the database in it, are untrusted: `stage_restore` unpacks and checks them in
a staging folder beside the current data, which it does not touch. `swap_in` then moves the current
`db/` and `files/` aside and the staged ones in, noting how far it got in a journal, from which
`recover_restore` undoes or finishes what was interrupted:

- no journal: the current data is in use;
- "swapping": whatever has a `.old` copy is replaced by that copy, back to the old data;
- "swapped": the restored data is in use, and only now may the old copy be deleted.

The old data and the restored are never mixed. Names in a backup say what a meeting was, so they
are kept out of errors and logs.
"""

import json
import logging
import os
import shutil
import sqlite3
import struct
import zlib
from collections.abc import Callable, Sequence
from contextlib import closing
from datetime import UTC, datetime
from itertools import count
from pathlib import Path
from typing import Any, cast
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

from scribe.core.datadir import DataPaths
from scribe.core.ports import RecordingState
from scribe.storage.backup import FORMAT, is_inside
from scribe.storage.database import Database, DataState, present
from scribe.storage.files import check_name, discard, sync_folder
from scribe.storage.migrator import SCRIPT_LOCATION, latest_generation, migrate

log = logging.getLogger(__name__)

STAGING = "restore-staging"
JOURNAL = "restore.journal"
SWAP_STEPS = ("journal", "db-aside", "files-aside", "db-in", "files-in", "commit", "cleanup")

# The folders that a restore replaces, and what is added to their names while it does.
_PARTS = ("db", "files")
_OLD = ".old"
DAMAGED_KEPT = "db.damaged-"
# Old copies found with no journal to say what they are: kept, out of the way of a new swap.
_LEFTOVERS = "restore-leftovers"
_SWAPPING = "swapping"
_SWAPPED = "swapped"
# Every name a restore can leave in the data folder, besides the folders it replaces and
# those starting `DAMAGED_KEPT`.
LEFT_BY_RESTORE = (JOURNAL, JOURNAL + ".new", STAGING, _LEFTOVERS, "db" + _OLD, "files" + _OLD)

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
_UNFINISHED = (
    "An earlier restore could not be finished, so another cannot be started yet. Close other "
    "programs that may be using the app's data folder, then restart the app. Nothing has been "
    "deleted."
)
NOT_SWAPPED = (
    "The backup was not restored, because the app's data could not be replaced. Close other "
    "programs that may be using the data folder, then try again. Nothing has been deleted."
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


class RecoveryFailed(Exception):
    """An unfinished restore could not be undone or tidied up, so the data must not be used.
    Nothing is lost: it can be tried again. The message names no path.
    """


def refused(message: str) -> RestoreRefused:
    """The refusal to raise, having logged why. `message` must be one that names nothing."""
    log.warning("The backup was refused: %s", message)
    return RestoreRefused(message)


def refuse_if_recording(recording: RecordingState) -> None:
    if recording.is_recording():
        raise refused(_RECORDING)


def refuse_if_inside(source: Path, root: Path) -> None:
    """A backup in the data folder would be removed along with what it replaces."""
    try:
        inside = is_inside((source.resolve(),), (root,))
    except OSError, ValueError:  # ValueError: a null in the path
        raise refused(_INVALID) from None
    if inside:
        raise refused(_INSIDE)


def stage_restore(source: Path, root: Path, db_state: DataState, recording: RecordingState) -> Path:
    """Unpacks `source` into `root / STAGING`, holding `db/` and `files/`, checked and upgraded.

    `db_state` is that of the current data. Raises `RestoreRefused`. Nothing is left behind unless
    all of it succeeds. Must not run twice at once.
    """
    refuse_if_recording(recording)
    if db_state is DataState.NEWER:
        raise refused(_NEWER_DATA)
    refuse_if_inside(source, root)
    staging = root / STAGING
    done = False
    try:
        _remove(staging)
        _stage(source, root, staging)
        done = True
    except RestoreRefused as refusal:
        log.warning("The backup was refused: %s", refusal)
        raise
    except _UNREADABLE:
        log.debug("Why the backup was refused", exc_info=True)
        raise refused(_INVALID) from None
    except Exception as error:
        log.warning("The backup could not be unpacked: %s", type(error).__name__)
        log.debug("Why the backup could not be unpacked", exc_info=True)
        raise RestoreRefused(_NOT_UNPACKED) from None
    finally:
        if not done:
            _discard(staging)
    return staging


def private_folders(root: Path) -> tuple[Path, ...]:
    """Where a restore can put meeting files, for the log redactor. A final "*" is a wildcard."""
    names = (*(part + _OLD for part in _PARTS), STAGING, _LEFTOVERS, DAMAGED_KEPT + "*")
    return tuple(root / name for name in names)


def swap_in(root: Path, keep_damaged: bool, step: Callable[[str], None] = lambda _: None) -> None:
    """Replaces `db/` and `files/` in `root` with the staged ones. The database must be closed.

    Returns once the restored data is in use. If it raises an `Exception`, the old data is back in
    use, unless that failed too, which `recover_restore` then reports. `step` is called after each
    of `SWAP_STEPS`. With `keep_damaged` the old `db/` is kept as `db.damaged-<time>`.
    """
    if present(root / JOURNAL):
        raise RecoveryFailed("An earlier restore has not been finished.")
    staging = root / STAGING
    if not all((staging / part).is_dir() for part in _PARTS):
        raise RecoveryFailed("There is no complete staged backup to restore.")
    _set_aside_leftovers(root)  # or undoing this swap would take one for the current data
    for part in _PARTS:
        # So that undoing can tell: a part with no old copy has not been moved.
        (root / part).mkdir(exist_ok=True)
    try:
        _write_journal(root, _SWAPPING, keep_damaged)
        step("journal")
        for part in _PARTS:
            os.rename(root / part, root / (part + _OLD))
            step(f"{part}-aside")
        for part in _PARTS:
            os.rename(staging / part, root / part)
            step(f"{part}-in")
        # The renames must be on disk before the journal says they happened.
        sync_folder(staging)
        sync_folder(root)
        _write_journal(root, _SWAPPED, keep_damaged)
        step("commit")
    except Exception:
        committed = False
        try:
            journal = _read_journal(root)
            committed = journal is not None and journal[0] == _SWAPPED
            recover_restore(root)
        except Exception:
            log.error("The restore could not be undone or finished yet")
            log.debug("Why the restore could not be undone or finished", exc_info=True)
        if not committed:
            raise
        log.warning("The restore met an error after it had taken effect")
        return
    _finish(root, keep_damaged)
    step("cleanup")


def recover_restore(root: Path) -> None:
    """Undoes or finishes an interrupted restore. Run it before the database is opened and before
    anything is staged. Raises only `RecoveryFailed`.
    """
    try:
        _recover(root)
    except RecoveryFailed:
        raise
    except Exception as error:
        log.debug("Why the unfinished restore could not be dealt with", exc_info=True)
        # Not `str(error)`, which can hold paths.
        reason = getattr(error, "strerror", None) or type(error).__name__
        raise RecoveryFailed(f"An unfinished restore could not be dealt with: {reason}") from error


def finish_earlier_restore(root: Path) -> None:
    """Raises `RestoreRefused` unless nothing of an earlier restore is left in the way."""
    try:
        recover_restore(root)
        pending = present(root / JOURNAL)  # something is still holding the old data
    except RecoveryFailed, OSError:
        raise refused(_UNFINISHED) from None
    if pending:
        raise refused(_UNFINISHED)


def _recover(root: Path) -> None:
    try:
        journal = _read_journal(root)
    except NotADirectoryError:  # no data folder, so nothing in it
        return
    if journal is None:
        _check_nothing_is_stranded(root)
        _discard(root / STAGING)
    elif journal[0] == _SWAPPING:
        _undo(root)
    elif all((root / part).is_dir() for part in _PARTS):
        _finish(root, keep_damaged=journal[1])
    else:
        raise RecoveryFailed("A restore was completed, but the restored data is not all there.")
    discard(root / (JOURNAL + ".new"))


def _undo(root: Path) -> None:
    """Can be interrupted and run again: a part with no old copy is already as it was."""
    for part in _PARTS:
        old = root / (part + _OLD)
        if present(old):
            _remove(root / part)  # the restored copy, which the backup still holds
            os.rename(old, root / part)
    sync_folder(root)
    _discard(root / STAGING)
    (root / JOURNAL).unlink()
    log.warning("An unfinished restore was undone")


def _finish(root: Path, keep_damaged: bool) -> None:
    """Removes what the restore replaced. The journal says "swapped", and stays until it is done.

    Failure is not raised: the restored data is complete and can be used.
    """
    try:
        sync_folder(root)  # nothing goes until "swapped" is certainly on disk
        old = root / ("db" + _OLD)
        if keep_damaged and present(old):
            os.rename(old, _free(root, DAMAGED_KEPT + _timestamp()))
        for part in _PARTS:
            _remove(root / (part + _OLD))
        _discard(root / STAGING)
        (root / JOURNAL).unlink()
    except OSError as error:
        log.warning("Could not yet remove the data from before the restore: %s", error.strerror)
        log.debug("Why the old data could not be removed", exc_info=True)


def _check_nothing_is_stranded(root: Path) -> None:
    """Old copies with no journal are left alone. But if current data is missing beside one, using
    what is there could mix the two, or put an empty database in place of the user's.
    """
    if not any(_holds_anything(root / (part + _OLD)) for part in _PARTS):
        return
    paths = DataPaths(root)
    if not (present(paths.database) and present(paths.files)):
        raise RecoveryFailed(
            "A restore left the earlier data aside and there is no record of how far it got."
        )


def _holds_anything(path: Path) -> bool:
    if not present(path):
        return False
    return not path.is_dir() or any(path.iterdir())


def _set_aside_leftovers(root: Path) -> None:
    left = [root / (part + _OLD) for part in _PARTS if present(root / (part + _OLD))]
    if not left:
        return
    (root / _LEFTOVERS).mkdir(exist_ok=True)
    folder = _free(root / _LEFTOVERS, _timestamp())
    folder.mkdir()
    for old in left:
        os.rename(old, folder / old.name)
    log.warning("Data left by an earlier restore was moved to %s", _LEFTOVERS)


def _free(folder: Path, name: str) -> Path:
    """A path in `folder` that nothing has: `name`, or `name` with a number."""
    for number in count():
        path = folder / (f"{name}-{number}" if number else name)
        if not present(path):
            return path
    raise AssertionError("unreachable")


def _timestamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%d%H%M%S")


def _write_journal(root: Path, phase: str, keep_damaged: bool) -> None:
    new = root / (JOURNAL + ".new")
    with new.open("wb") as file:
        file.write(json.dumps({"phase": phase, "keep_damaged": keep_damaged}).encode())
        file.flush()
        os.fsync(file.fileno())
    os.replace(new, root / JOURNAL)
    sync_folder(root)


def _read_journal(root: Path) -> tuple[str, bool] | None:
    """The phase and `keep_damaged`, or None if there is certainly no journal. Raises otherwise."""
    path = root / JOURNAL
    if not present(path):
        return None
    with path.open("rb") as file:
        parsed: object = json.loads(file.read(1024))
    if isinstance(parsed, dict):
        journal = cast("dict[str, object]", parsed)
        phase, keep = journal.get("phase"), journal.get("keep_damaged")
        if phase in (_SWAPPING, _SWAPPED) and isinstance(keep, bool):
            return str(phase), keep
    raise RecoveryFailed("The record of an unfinished restore cannot be understood.")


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
    if version > latest_generation(SCRIPT_LOCATION):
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
    """Refuses a database holding anything but what the app's own revisions create.

    SQLite would run another's triggers, views and constraints, so this comes before any use of
    the database: reading the list of them runs none.

    Alembic's `alembic_version` table and its primary-key index are left out of the comparison on
    both sides (D9): backups made by v0.1.x lack them, and their SQL text is Alembic's to change.
    The table, if there, is checked by its shape instead. Anything else with those names or on
    that table, such as a trigger, view or index, is still compared and so refused.
    """
    try:
        with closing(sqlite3.connect(database)) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > latest_generation(SCRIPT_LOCATION):
                raise RestoreRefused(_NEWER_BACKUP)
            if version < 1:
                raise RestoreRefused(_DAMAGED)
            found = _schema(conn)
            if not _alembic_table_is_sound(conn, found):
                raise RestoreRefused(_INVALID)
    except sqlite3.Error as error:
        raise RestoreRefused(_DAMAGED) from error
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as conn:
        migrate(conn, SCRIPT_LOCATION, target=version)
        expected = _schema(conn)
    if _without_alembic(found) != _without_alembic(expected):
        raise RestoreRefused(_INVALID)


def _schema(conn: sqlite3.Connection) -> list[tuple[Any, ...]]:
    return conn.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY name, type"
    ).fetchall()


# The rows of Alembic's own table and of its primary-key index, by (type, name).
_ALEMBIC_ROWS = frozenset(
    {("table", "alembic_version"), ("index", "sqlite_autoindex_alembic_version_1")}
)


def _without_alembic(schema: list[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
    return [row for row in schema if (row[0], row[1]) not in _ALEMBIC_ROWS]


def _alembic_table_is_sound(conn: sqlite3.Connection, schema: list[tuple[Any, ...]]) -> bool:
    """True if there is no `alembic_version` table, or it has the shape Alembic gives it: the
    single column `version_num`, NOT NULL and the primary key, holding at most one row.
    """
    if ("table", "alembic_version") not in {(row[0], row[1]) for row in schema}:
        return True
    # `table_xinfo`, unlike `table_info`, also lists hidden and generated columns.
    columns = conn.execute("PRAGMA table_xinfo(alembic_version)").fetchall()
    # (cid, name, type, notnull, dflt_value, pk, hidden)
    if [(c[1], c[3], c[5]) for c in columns] != [("version_num", 1, 1)]:
        return False
    return conn.execute("SELECT count(*) FROM alembic_version").fetchone()[0] <= 1


def _open_and_check(database: Path, names: Sequence[str]) -> None:
    """Checks and upgrades the staged database as the app would, then checks what it lists."""
    db = Database(database, SCRIPT_LOCATION)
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
