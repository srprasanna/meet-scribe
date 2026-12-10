"""What the HTTP layer needs to serve requests, built once at startup from the environment."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import get_args

from scribe.core.datadir import DataPaths, InstallType

DATA_DIR_ENV = "SCRIBE_DATA_DIR"
INSTALL_TYPE_ENV = "SCRIBE_INSTALL_TYPE"


@dataclass
class Services:
    paths: DataPaths | None
    data_problem: str | None
    install_type: InstallType


def build_services(env: Mapping[str, str]) -> Services:
    """Never raises for an unusable data folder: the core still serves and reports it."""
    install_type: InstallType = next(
        (name for name in get_args(InstallType) if name == env.get(INSTALL_TYPE_ENV)), "unknown"
    )
    root = env.get(DATA_DIR_ENV)
    if not root:
        # No fallback folder: data must never end up somewhere the user does not expect.
        return Services(None, f"No data folder: {DATA_DIR_ENV} is not set", install_type)
    paths = DataPaths(Path(root))
    return Services(paths, paths.prepare(), install_type)
