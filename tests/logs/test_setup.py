import errno
import logging
import os
import re
import time
from collections.abc import Iterator
from logging.handlers import RotatingFileHandler
from pathlib import Path

import pytest

from scribe.logs import setup
from scribe.logs.setup import setup_logging


@pytest.fixture(autouse=True)
def restore_root_logger() -> Iterator[None]:
    root = logging.getLogger()
    level, raise_exceptions = root.level, logging.raiseExceptions
    yield
    root.setLevel(level)
    logging.raiseExceptions = raise_exceptions


def _file_handler() -> RotatingFileHandler:
    return next(h for h in logging.getLogger().handlers if isinstance(h, RotatingFileHandler))


def test_info_is_written_and_debug_is_not(tmp_path: Path) -> None:
    h = setup_logging(tmp_path)
    log = logging.getLogger("scribe.t")
    log.info("kept")
    log.debug("dropped")
    h.close()
    text = (tmp_path / "core.log").read_text("utf-8")
    assert "INFO scribe.t kept" in text and "dropped" not in text
    assert re.match(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} INFO ", text)


def test_log_rotates_at_5_mb_with_7_backups_and_opens_late(tmp_path: Path) -> None:
    h = setup_logging(tmp_path)
    handler = _file_handler()
    assert (handler.maxBytes, handler.backupCount) == (5_000_000, 7)
    assert not (tmp_path / "core.log").exists()
    h.close()


def test_unwritable_log_does_not_raise(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "core.log").mkdir()
    h = setup_logging(tmp_path)
    logging.getLogger("scribe.t").error("still running")
    h.close()
    # stdout is the channel to the shell.
    assert capsys.readouterr().out == ""


def test_full_disk_does_not_raise_on_close(tmp_path: Path) -> None:
    h = setup_logging(tmp_path)
    logging.getLogger("scribe.t").info("first")

    def full() -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    stream = _file_handler().stream
    assert stream is not None
    stream.flush = full
    logging.getLogger("scribe.t").info("second")
    h.close()


def test_close_releases_the_file_and_reopen_writes_again(tmp_path: Path) -> None:
    h = setup_logging(tmp_path)
    log = logging.getLogger("scribe.t")
    log.info("before")
    h.close()
    (tmp_path / "core.log").unlink()
    log.info("while closed")
    h.reopen()
    log.info("after")
    h.close()
    text = (tmp_path / "core.log").read_text("utf-8")
    assert "after" in text and "while closed" not in text


def test_without_a_data_folder_no_file_is_written() -> None:
    before = list(logging.getLogger().handlers)
    h = setup_logging(None)
    assert logging.getLogger().handlers == before
    h.reopen()
    h.close()


DAY = 86400


def _old_log(path: Path) -> Path:
    path.write_text("old\n", "utf-8")
    then = time.time() - 15 * DAY
    os.utime(path, (then, then))
    return path


def _log_at(when: float, message: str) -> None:
    record = logging.makeLogRecord({"msg": message, "levelno": logging.INFO})
    record.created = when
    logging.getLogger().handle(record)


def test_old_logs_are_pruned_at_startup(tmp_path: Path) -> None:
    old = _old_log(tmp_path / "shell_old.log")
    h = setup_logging(tmp_path)
    assert not old.exists()
    h.close()


def test_logs_are_pruned_after_a_rollover(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(setup, "MAX_BYTES", 100)
    h = setup_logging(tmp_path)
    old = _old_log(tmp_path / "shell_old.log")
    log = logging.getLogger("scribe.t")
    log.info("a" * 60)
    assert old.exists()
    log.info("b" * 60)
    assert (tmp_path / "core.log.1").exists() and not old.exists()
    h.close()


def test_a_long_session_prunes_daily(tmp_path: Path) -> None:
    h = setup_logging(tmp_path)
    old = _old_log(tmp_path / "shell_old.log")
    start = time.time()
    _log_at(start + DAY - 60, "same day")
    assert old.exists()
    _log_at(start + DAY + 60, "next day")
    assert not old.exists()
    h.close()


def test_an_expired_open_core_log_is_replaced(tmp_path: Path) -> None:
    h = setup_logging(tmp_path)
    _log_at(time.time(), "stale")
    _log_at(time.time() + 15 * DAY, "fresh")
    h.close()
    text = (tmp_path / "core.log").read_text("utf-8")
    assert "fresh" in text and "stale" not in text


def test_without_a_data_folder_warnings_are_not_sent_unredacted_to_stderr(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Python's last-resort handler writes WARNING and above to stderr, with no redaction.
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [])
    h = setup_logging(None)
    logging.getLogger("scribe.t").warning("secret-looking text %s", "sk-abc123")
    h.close()
    captured = capsys.readouterr()
    assert captured.err == "" and captured.out == ""


def test_http_request_lines_are_not_logged(tmp_path: Path) -> None:
    """httpx2 logs each request's full URL at INFO; URLs can hold positions and addresses."""
    http_logger = logging.getLogger("httpx2")
    level = http_logger.level
    try:
        h = setup_logging(tmp_path)
        url = "https://x.test/calendars/SECRET%40example.test/events?q=SECRET"
        http_logger.info('HTTP Request: GET %s "HTTP/1.1 200 OK"', url)
        http_logger.warning("a warning stays")
        h.close()
        text = "".join(p.read_text("utf-8") for p in tmp_path.glob("*.log*"))
        assert "SECRET" not in text
        assert "a warning stays" in text
    finally:
        http_logger.setLevel(level)
