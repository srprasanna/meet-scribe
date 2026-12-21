"""Writes the core's log to `core.log` in the data folder.

Nothing here may write to stdout, which carries the shell protocol.
"""

import contextlib
import logging
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from scribe.logs.prune import prune_logs
from scribe.logs.redact import REDACTOR, RedactingFormatter, Redactor

LOG_FILE = "core.log"
MAX_BYTES = 5_000_000
BACKUPS = 7
PRUNE_EVERY = 86400  # seconds
FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


class _QuietFileHandler(RotatingFileHandler):
    """Prunes the log folder when created, after each rollover and daily in long sessions."""

    def __init__(self, logs_dir: Path) -> None:
        # delay: the file is opened on the first entry, where a failure is handled.
        super().__init__(
            logs_dir / LOG_FILE,
            maxBytes=MAX_BYTES,
            backupCount=BACKUPS,
            encoding="utf-8",
            delay=True,
        )
        self._logs_dir = logs_dir
        self._prune(time.time())

    def _prune(self, now: float) -> None:
        self._pruned_at = now
        prune_logs(self._logs_dir, now)

    def emit(self, record: logging.LogRecord) -> None:
        if record.created - self._pruned_at > PRUNE_EVERY:
            # Closed first, so that an expired core.log is not removed from under the stream.
            stream, self.stream = self.stream, None
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()
            self._prune(record.created)
        super().emit(record)

    def doRollover(self) -> None:
        super().doRollover()
        self._prune(time.time())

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
        handler = _QuietFileHandler(self._logs_dir)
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
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    # httpx2 logs every request's full URL at INFO; calendar URLs can hold sync positions and
    # (Google calendar ids) email addresses, so only its warnings are kept.
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    # With no handler at all Python's last resort writes WARNING and above to stderr, unredacted.
    if not any(isinstance(h, logging.NullHandler) for h in root.handlers):
        root.addHandler(logging.NullHandler())
    return LoggingHandle(logs_dir, redactor)
