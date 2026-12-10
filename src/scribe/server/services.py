"""What the HTTP layer needs to serve requests, built once at startup from the environment."""

import contextlib
import logging
import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import get_args

from scribe.core.datadir import DataPaths, InstallType
from scribe.core.ports import CredentialBackend, NeverRecording, RecordingState, Vault
from scribe.core.tray import TrayMenu
from scribe.secrets.keyring_backend import KeyringBackend
from scribe.secrets.vault import KeyringVault
from scribe.storage.database import Database, DataState
from scribe.storage.files import FileStore
from scribe.storage.restore import (
    NOT_SWAPPED,
    RecoveryFailed,
    finish_earlier_restore,
    recover_restore,
    refuse_if_inside,
    refuse_if_recording,
    refused,
    stage_restore,
    swap_in,
)

log = logging.getLogger(__name__)

DATA_DIR_ENV = "SCRIBE_DATA_DIR"
INSTALL_TYPE_ENV = "SCRIBE_INSTALL_TYPE"


@dataclass
class Services:
    paths: DataPaths | None
    data_problem: str | None
    install_type: InstallType
    tray: TrayMenu
    vault: Vault
    db: Database
    files: FileStore | None
    """None when there is no data folder."""
    recording: RecordingState


def _print_line(line: str) -> None:
    """stdout is the channel to the shell, which reads it line by line."""
    try:
        print(line, flush=True)
    except OSError:
        # The unsent bytes stay buffered and would fail again at exit, so give them somewhere to go.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        log.warning("Could not write to the shell; further output to stdout is discarded")
        raise


def build_services(
    env: Mapping[str, str],
    emit: Callable[[str], None] = _print_line,
    backend: CredentialBackend | None = None,
) -> Services:
    """Never raises for an unusable data folder or database: the core still serves and reports it.

    The only place a vault is built: its lock works only if there is exactly one.
    """
    install_type: InstallType = next(
        (name for name in get_args(InstallType) if name == env.get(INSTALL_TYPE_ENV)), "unknown"
    )
    tray = TrayMenu(emit)
    # Neither opens the credential store until it is used.
    vault = KeyringVault(KeyringBackend() if backend is None else backend)
    root = env.get(DATA_DIR_ENV)
    # No fallback folder: data must never end up somewhere the user does not expect.
    paths = DataPaths(Path(root)) if root else None
    db = Database(paths.database if paths else None)
    if paths:
        data_problem = _open_data(paths, db)
    else:
        data_problem = f"No data folder: {DATA_DIR_ENV} is not set"
        db.mark_unwritable(data_problem)
    files = FileStore(db, paths.files) if paths else None
    return Services(paths, data_problem, install_type, tray, vault, db, files, NeverRecording())


def _open_data(paths: DataPaths, db: Database) -> str | None:
    """Deals with an interrupted restore, then opens the database. Returns the folder's problem."""
    try:
        recover_restore(paths.root)
    except RecoveryFailed as error:
        # Nothing is made or opened: an empty database could take the place of the user's data.
        with contextlib.suppress(OSError):
            paths.logs.mkdir(parents=True, exist_ok=True)
        db.mark_unwritable(str(error))
        return str(error)
    problem = paths.prepare()
    if problem:
        db.mark_unwritable(problem)
    else:
        db.open()
    return problem


def restore(services: Services, source: Path) -> None:
    """Replaces the database and files with those in the backup `source`.

    Raises `RestoreRefused`, with nothing deleted. Waits for a backup or for files being saved;
    other restores, and other uses of the data, wait for this one.
    """
    paths, files, db = services.paths, services.files, services.db
    if paths is None or files is None:
        raise refused("There is no data folder to restore a backup into.")
    refuse_if_recording(services.recording)  # a recording must not be waited for below
    refuse_if_inside(source, paths.root)  # before anything in there is removed
    with files.paused(), db.locked():
        if db.state is DataState.UNWRITABLE:
            # Look again: it may be readable now, and hold what must not be restored over.
            services.data_problem = _open_data(paths, db)
        state, problem = db.state, db.problem
        db.close()
        swapped = False
        try:
            finish_earlier_restore(paths.root)
            stage_restore(source, paths.root, state, services.recording)
            refuse_if_recording(services.recording)
            try:
                swap_in(paths.root, keep_damaged=state is not DataState.OK)
            except Exception as error:
                log.warning("The data could not be replaced: %s", type(error).__name__)
                log.debug("Why the data could not be replaced", exc_info=True)
                raise refused(NOT_SWAPPED) from None
            swapped = True
        finally:
            services.data_problem = _open_data(paths, db)
            # Damage found while running may not show when the database is opened again.
            if not swapped and state is DataState.DAMAGED and db.state is DataState.OK:
                db.mark_damaged(problem or "The database is damaged.")
    log.info("Backup restored")
