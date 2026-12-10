"""What the HTTP layer needs to serve requests, built once at startup from the environment."""

import logging
import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import get_args

from scribe.core.datadir import DataPaths, InstallType
from scribe.core.tray import TrayMenu

log = logging.getLogger(__name__)

DATA_DIR_ENV = "SCRIBE_DATA_DIR"
INSTALL_TYPE_ENV = "SCRIBE_INSTALL_TYPE"


@dataclass
class Services:
    paths: DataPaths | None
    data_problem: str | None
    install_type: InstallType
    tray: TrayMenu


def _print_line(line: str) -> None:
    """stdout is the channel to the shell, which reads it line by line."""
    try:
        print(line, flush=True)
    except OSError:
        # The unsent bytes stay buffered and would fail again at exit, so give them somewhere to go.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        log.warning("Could not write to the shell; further output to stdout is discarded")
        raise


def build_services(env: Mapping[str, str], emit: Callable[[str], None] = _print_line) -> Services:
    """Never raises for an unusable data folder: the core still serves and reports it."""
    install_type: InstallType = next(
        (name for name in get_args(InstallType) if name == env.get(INSTALL_TYPE_ENV)), "unknown"
    )
    tray = TrayMenu(emit)
    root = env.get(DATA_DIR_ENV)
    if not root:
        # No fallback folder: data must never end up somewhere the user does not expect.
        return Services(None, f"No data folder: {DATA_DIR_ENV} is not set", install_type, tray)
    paths = DataPaths(Path(root))
    return Services(paths, paths.prepare(), install_type, tray)
