import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn

from scribe.server import run


@pytest.fixture(autouse=True)
def by_hand_with_data_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("SCRIBE_CORE_TOKEN", raising=False)  # no stdin watcher
    monkeypatch.setenv("SCRIBE_DATA_DIR", str(tmp_path))
    root = logging.getLogger()
    level, raise_exceptions = root.level, logging.raiseExceptions
    yield
    root.setLevel(level)
    logging.raiseExceptions = raise_exceptions


def test_server_errors_reach_the_log_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(*_args: object, **_kwargs: object) -> None:
        logging.getLogger("uvicorn.error").error("request blew up")

    monkeypatch.setattr(uvicorn.Server, "run", fake_run)
    assert run.serve() == 0
    text = (tmp_path / "logs" / "core.log").read_text("utf-8")
    assert "ERROR uvicorn.error request blew up" in text


def test_unexpected_failure_is_logged_and_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("kaboom")

    monkeypatch.setattr(uvicorn.Server, "run", broken)
    with pytest.raises(RuntimeError, match="kaboom"):
        run.serve()
    text = (tmp_path / "logs" / "core.log").read_text("utf-8")
    assert "CRITICAL scribe.server.run" in text and "RuntimeError: kaboom" in text


def test_the_token_and_meeting_paths_are_redacted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_run(*_args: object, **_kwargs: object) -> None:
        log = logging.getLogger("uvicorn.error")
        log.error("rejected core-token-for-this-test")
        log.error("lost %s", tmp_path / "files" / "standup.flac")

    monkeypatch.setenv("SCRIBE_CORE_TOKEN", "core-token-for-this-test")
    monkeypatch.setattr(run, "_watch_stdin", lambda _server: None)
    monkeypatch.setattr(uvicorn.Server, "run", fake_run)
    assert run.serve() == 0
    text = (tmp_path / "logs" / "core.log").read_text("utf-8")
    assert "ERROR uvicorn.error rejected" in text and "ERROR uvicorn.error lost" in text
    assert "core-token-for-this-test" not in text and "standup" not in text


def test_data_folder_problem_is_logged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "db").write_text("not a folder")
    monkeypatch.setattr(uvicorn.Server, "run", lambda *_args, **_kwargs: None)
    assert run.serve() == 0
    text = (tmp_path / "logs" / "core.log").read_text("utf-8")
    assert "WARNING scribe.server.run Cannot use the data folder" in text


def test_database_problem_is_logged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "db").mkdir()
    (tmp_path / "db" / "scribe.db").write_bytes(b"garbage" * 100)
    monkeypatch.setattr(uvicorn.Server, "run", lambda *_args, **_kwargs: None)
    assert run.serve() == 0
    text = (tmp_path / "logs" / "core.log").read_text("utf-8")
    assert "WARNING scribe.server.run The database" in text
