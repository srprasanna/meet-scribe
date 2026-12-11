"""Opens a folder in the file manager: File Explorer on Windows, `xdg-open` on Linux."""

import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

TIMEOUT = 10  # seconds
_STARTFILE: Callable[[Path], object] | None = getattr(os, "startfile", None)


class SystemFolderOpener:
    def __init__(
        self,
        platform: str = sys.platform,
        run: Callable[..., Any] = subprocess.run,
        startfile: Callable[[Path], object] | None = _STARTFILE,
        env: Mapping[str, str] = os.environ,
    ) -> None:
        self._platform = platform
        self._run = run
        self._startfile = startfile
        self._env = env

    def open(self, path: Path) -> None:
        if self._platform == "win32":
            if self._startfile is None:
                raise OSError("Opening folders is not available")
            self._startfile(path)
            return
        # Never a shell, and the path is the only argument.
        try:
            self._run(
                ["xdg-open", str(path)],
                env=self._desktop_env(),
                check=True,
                timeout=TIMEOUT,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except subprocess.SubprocessError as error:
            raise OSError(f"The file manager did not open: {type(error).__name__}") from None

    def _desktop_env(self) -> dict[str, str]:
        """Undoes the frozen core's library path, which would break the desktop's programs."""
        env = dict(self._env)
        original = env.pop("LD_LIBRARY_PATH_ORIG", None)
        env.pop("LD_LIBRARY_PATH", None)
        if original:  # an empty one would be a path to the current folder
            env["LD_LIBRARY_PATH"] = original
        return env
