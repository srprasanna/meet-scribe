import json
import logging
import os
import subprocess
import sys
import urllib.request
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import pytest

from scribe.server import run
from scribe.server.services import Services, build_services
from tests.fakes.builtins import FAKE_BUILTIN_ENV, FAKE_MS_CLIENT_ID
from tests.fakes.credentials import FakeBackend
from tests.fakes.openers import FakeUrlOpener


@pytest.fixture(autouse=True)
def leave_logging_as_it_was() -> Iterator[None]:
    """`serve` sets up logging for the whole process."""
    root = logging.getLogger()
    level, raise_exceptions = root.level, logging.raiseExceptions
    yield
    root.setLevel(level)
    logging.raiseExceptions = raise_exceptions


def test_sidecar_prints_ready_serves_health_and_exits_on_stdin_close() -> None:
    proc = subprocess.Popen(
        [sys.executable, "-m", "scribe"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "SCRIBE_CORE_TOKEN": "tok"},
    )
    try:
        assert proc.stdout is not None and proc.stdin is not None
        line = proc.stdout.readline()
        assert line.startswith("READY ")
        ready = json.loads(line.removeprefix("READY "))
        assert "token" not in ready
        req = urllib.request.Request(
            f"http://127.0.0.1:{ready['port']}/health", headers={"Authorization": "Bearer tok"}
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            assert json.load(resp)["status"] == "ok"
        proc.stdin.close()
        # The second line. Read after closing stdin, so a missing one is EOF, not a hang.
        assert proc.stdout.readline().startswith("TRAY ")
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()


def test_sidecar_exits_when_stdin_is_null_device() -> None:
    # Regression: on Windows, NUL reports isatty() == True, so an isatty-gated watchdog never
    # started and the core ran forever (CI bundle job hit its 60 s timeout).
    proc = subprocess.Popen(
        [sys.executable, "-m", "scribe"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "SCRIBE_CORE_TOKEN": "tok"},
    )
    try:
        assert proc.stdout is not None
        assert proc.stdout.readline().startswith("READY ")
        assert proc.wait(timeout=15) == 0
    finally:
        if proc.poll() is None:
            proc.kill()


@pytest.mark.parametrize("writable", [True, False])
def test_sidecar_prepares_data_folder_and_serves_even_when_it_cannot(
    tmp_path: Path, writable: bool
) -> None:
    root = tmp_path / "data"
    if not writable:
        root.write_text("not a folder")
    proc = subprocess.Popen(
        [sys.executable, "-m", "scribe"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "SCRIBE_CORE_TOKEN": "tok", "SCRIBE_DATA_DIR": str(root)},
    )
    try:
        assert proc.stdout is not None and proc.stdin is not None
        ready = json.loads(proc.stdout.readline().removeprefix("READY "))
        req = urllib.request.Request(
            f"http://127.0.0.1:{ready['port']}/health", headers={"Authorization": "Bearer tok"}
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            assert json.load(resp)["status"] == "ok"
        assert (root / "logs").is_dir() is writable
        proc.stdin.close()
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()


@pytest.mark.parametrize("log_writable", [True, False])
def test_sidecar_logs_to_a_file_and_keeps_stdout_for_the_protocol(
    tmp_path: Path, log_writable: bool
) -> None:
    log_file = tmp_path / "logs" / "core.log"
    if not log_writable:
        log_file.mkdir(parents=True)
    proc = subprocess.Popen(
        [sys.executable, "-m", "scribe"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "SCRIBE_CORE_TOKEN": "tok", "SCRIBE_DATA_DIR": str(tmp_path)},
    )
    try:
        assert proc.stdout is not None and proc.stdin is not None
        ready = json.loads(proc.stdout.readline().removeprefix("READY "))
        req = urllib.request.Request(
            f"http://127.0.0.1:{ready['port']}/health", headers={"Authorization": "Bearer tok"}
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            assert json.load(resp)["status"] == "ok"
        proc.stdin.close()
        # The default menu follows READY without anything having to change first.
        lines = proc.stdout.read().splitlines()
        assert lines and all(line.startswith("TRAY ") for line in lines)
        items = json.loads(lines[0].removeprefix("TRAY "))["items"]
        assert [i["label"] for i in items] == ["Open", "Settings", "Quit"]
        assert proc.wait(timeout=10) == 0
        if log_writable:
            assert " INFO scribe.server.run " in log_file.read_text("utf-8")
    finally:
        if proc.poll() is None:
            proc.kill()


def test_publishing_to_a_departed_reader_still_exits_cleanly() -> None:
    # Unsent bytes left in stdout's buffer would fail again at exit (code 120), which fails
    # CI's `scribe-core | head -n 1` under pipefail.
    child = (
        "import sys\n"
        "from scribe.server.services import build_services\n"
        "services = build_services({})\n"
        "print('READY', flush=True)\n"
        "sys.stdin.readline()\n"
        "services.tray.publish()\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", child],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None and proc.stdin is not None
        proc.stdout.readline()
        proc.stdout.close()
        proc.stdin.write("go\n")
        proc.stdin.close()
        assert proc.wait(timeout=15) == 0
        # No handlers in this child, so Python sends warnings to stderr.
        assert proc.stderr is not None
        assert "Could not write to the shell" in proc.stderr.read()
    finally:
        if proc.poll() is None:
            proc.kill()


def test_services_can_close_and_reopen_the_log(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    served: list[Services] = []

    def serve_nothing(services: Services) -> int:
        served.append(services)
        return 0

    monkeypatch.setenv("SCRIBE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(run, "_run", serve_nothing)
    monkeypatch.setattr(run.REDACTOR, "set_private_root", lambda *paths: None)
    assert run.serve() == 0
    assert served[0].logging is not None


def test_an_empty_token_is_treated_as_absent_so_the_ready_line_says_the_real_one() -> None:
    proc = subprocess.Popen(
        [sys.executable, "-m", "scribe"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "SCRIBE_CORE_TOKEN": ""},
    )
    try:
        assert proc.stdout is not None
        ready = json.loads(proc.stdout.readline().removeprefix("READY "))
        assert ready["token"]
        req = urllib.request.Request(
            f"http://127.0.0.1:{ready['port']}/health",
            headers={"Authorization": f"Bearer {ready['token']}"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            assert json.load(resp)["status"] == "ok"
    finally:
        proc.kill()


def test_a_failing_sender_close_does_not_skip_the_rest_of_the_shutdown() -> None:
    closed: list[str] = []

    class Step:
        def __init__(self, name: str, fail: bool = False) -> None:
            self._name, self._fail = name, fail

        def _do(self) -> None:
            closed.append(self._name)
            if self._fail:
                raise RuntimeError("boom")

        close = stop = _do

    services = SimpleNamespace(
        events=Step("events"),
        stop_calendar=Step("calendar", fail=True).stop,
        sender=Step("sender", fail=True),
        stop_startup=Step("startup").stop,
        jobs=Step("jobs"),
        close_calendar_http=Step("calendar client").stop,
        db=Step("db"),
    )
    logs = Step("logs")
    run._shut_down(cast(Services, services), cast(Any, logs))
    assert closed == [
        "events",
        "calendar",
        "sender",
        "startup",
        "jobs",
        "calendar client",
        "db",
        "logs",
    ]


def test_build_services_gives_sign_in_the_builtin_registrations_of_its_environment() -> None:
    opener = FakeUrlOpener()
    services = replace(build_services(FAKE_BUILTIN_ENV, backend=FakeBackend()), url_opener=opener)
    assert services.calendar_accounts is not None
    try:
        session = services.calendar_accounts.begin_sign_in(
            "microsoft", {}, use_own_registration=False
        )
    finally:
        services.calendar_accounts.close()
    assert opener.urls == [session.url]
    assert parse_qs(urlsplit(session.url).query)["client_id"] == [FAKE_MS_CLIENT_ID]
