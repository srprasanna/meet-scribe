import errno
import logging
import re
from collections.abc import Iterator
from logging.handlers import RotatingFileHandler
from pathlib import Path

import pytest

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
