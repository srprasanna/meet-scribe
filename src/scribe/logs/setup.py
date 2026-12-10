"""Writes the core's log to `core.log` in the data folder.

Nothing here may write to stdout, which carries the shell protocol.
"""

import contextlib
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from scribe.logs.redact import REDACTOR, RedactingFormatter, Redactor

LOG_FILE = "core.log"
MAX_BYTES = 5_000_000
BACKUPS = 7
FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


class _QuietFileHandler(RotatingFileHandler):
    def handleError(self, record: logging.LogRecord) -> None:
        """An entry that cannot be written is dropped: logging must never stop the app."""


class LoggingHandle:
    def __init__(self, logs_dir: Path | None, redactor: Redactor) -> None:
        self._logs_dir = logs_dir
        self._redactor = redactor
        self._handler: logging.Handler | None = None
        self.reopen()

    def reopen(self) -> None:
        self.close()
        if self._logs_dir is None:
            return
        # delay: the file is opened on the first entry, where a failure is handled.
        handler = _QuietFileHandler(
            self._logs_dir / LOG_FILE,
            maxBytes=MAX_BYTES,
            backupCount=BACKUPS,
            encoding="utf-8",
            delay=True,
        )
        handler.setFormatter(RedactingFormatter(FORMAT, self._redactor))
        logging.getLogger().addHandler(handler)
        self._handler = handler

    def close(self) -> None:
        """Releases the file, so that it can be deleted (Windows keeps open files)."""
        handler, self._handler = self._handler, None
        if handler is None:
            return
        logging.getLogger().removeHandler(handler)
        # Closing flushes, which fails on a full disk.
        with contextlib.suppress(OSError):
            handler.close()


def setup_logging(logs_dir: Path | None, redactor: Redactor = REDACTOR) -> LoggingHandle:
    """Logs INFO and above to `logs_dir`; with None (no data folder) there is no file."""
    logging.raiseExceptions = False
    logging.getLogger().setLevel(logging.INFO)
    return LoggingHandle(logs_dir, redactor)
