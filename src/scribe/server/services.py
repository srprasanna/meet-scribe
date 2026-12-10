"""What the HTTP layer needs to serve requests, built once at startup from the environment."""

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
from scribe.storage.database import Database
from scribe.storage.files import FileStore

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
    data_problem = paths.prepare() if paths else f"No data folder: {DATA_DIR_ENV} is not set"
    db = Database(paths.database if paths else None)
    if data_problem:
        db.mark_unwritable(data_problem)
    else:
        db.open()
    files = FileStore(db, paths.files) if paths else None
    return Services(paths, data_problem, install_type, tray, vault, db, files, NeverRecording())
