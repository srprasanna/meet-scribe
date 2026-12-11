"""Keeps the log folder, the shell's files included, within its age and size limits."""

import contextlib
import os
import re
import stat
from pathlib import Path

MAX_AGE_DAYS = 14
# Leaves room inside the 50 MB limit for the two active files of 5 MB each to grow.
MAX_TOTAL_BYTES = 40 * 1024 * 1024

# "x.log", and the core's rotated "core.log.1".
_LOG_NAME = re.compile(r"\.log(\.\d+)?$")
# The running shell holds this one open: removed, its later entries would be lost.
_SHELL_ACTIVE = "shell.log"


def prune_logs(
    logs_dir: Path,
    now: float,
    max_age_days: int = MAX_AGE_DAYS,
    max_bytes: int = MAX_TOTAL_BYTES,
) -> None:
    """Removes expired log files, then the oldest ones until the rest fit. Never raises."""
    files: list[tuple[float, int, Path]] = []
    with contextlib.suppress(OSError):
        for path in logs_dir.iterdir():
            if not _LOG_NAME.search(path.name):
                continue
            with contextlib.suppress(OSError):
                info = path.lstat()
                if stat.S_ISREG(info.st_mode):
                    files.append((info.st_mtime, info.st_size, path))
    total = sum(size for _, size, _ in files)
    oldest_allowed = now - max_age_days * 86400
    for modified, size, path in sorted(files):
        if modified >= oldest_allowed and total <= max_bytes:
            break
        # A file in use may refuse (Windows): it stays, and still counts.
        with contextlib.suppress(OSError):
            if path.name == _SHELL_ACTIVE:
                os.truncate(path, 0)
            else:
                path.unlink()
            total -= size
