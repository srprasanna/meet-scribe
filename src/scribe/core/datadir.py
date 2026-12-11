"""The app's data folder (design D9) and how this copy was installed (design D17).

The shell chooses the folder. The core owns only the subfolders below: the webview keeps its
own data in the same root, so the root is never deleted wholesale.
"""

import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

InstallType = Literal["nsis", "msi", "appimage", "deb", "unknown"]


@dataclass(frozen=True)
class DataPaths:
    root: Path

    @property
    def db_dir(self) -> Path:
        return self.root / "db"

    @property
    def database(self) -> Path:
        return self.db_dir / "scribe.db"

    @property
    def files(self) -> Path:
        return self.root / "files"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    def prepare(self) -> str | None:
        """Creates the folders and checks they can be used. Returns the problem, if any."""
        try:
            # logs comes early, so that an unusable db or files folder still leaves a log.
            for folder in (self.root, self.logs, self.db_dir, self.files):
                folder.mkdir(parents=True, exist_ok=True)
                next(folder.iterdir(), None)
                # Not tempfile: on Windows it retries almost endlessly when access is denied.
                probe = folder / f".probe-{uuid.uuid4().hex}"
                probe.touch(exist_ok=False)
                probe.unlink()
        except OSError as error:
            return f"Cannot use the data folder {self.root}: {error.strerror or error}"
        return None
