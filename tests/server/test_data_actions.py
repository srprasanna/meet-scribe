"""Backup, restore and delete all over HTTP. Only temporary folders and a fake credential store."""

import io
import logging
import threading
from collections.abc import Callable
from pathlib import Path
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from scribe.jobs.base import JobKind
from scribe.jobs.records import JobStatus
from scribe.jobs.registry import JobRegistry
from scribe.jobs.runner import JobRunner
from scribe.server.app import create_app
from scribe.server.services import Services
from scribe.storage.files import FileStore
from tests.fakes.recording import FakeRecording
from tests.jobs.fake_kind import FakeKind, Stubborn, TouchesSettings
from tests.server.conftest import TOKEN, ClientWith

CHOSEN = "quarterly review backup.zip"
MEETING = "board meeting.flac"
ROUTES = ["/data/backup", "/data/restore", "/data/delete"]


def store(services: Services) -> FileStore:
    assert services.files is not None
    return services.files


Running = tuple[TestClient, Services]


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "data"


@pytest.fixture
def running(client_with: ClientWith, root: Path) -> Running:
    client, services = client_with(root)
    services.db.set("theme", "dark")
    store(services).add("recording", MEETING, io.BytesIO(b"audio"))
    services.vault.save("vendor/key", "sk-" + "a1" * 20)
    return client, services


def assert_nothing_changed(services: Services, root: Path) -> None:
    assert services.db.get("theme") == "dark"
    assert (root / "files" / MEETING).read_bytes() == b"audio"
    assert services.vault.read("vendor/key")


def test_backup(running: Running, tmp_path: Path) -> None:
    client, _ = running
    destination = tmp_path / CHOSEN
    response = client.post("/data/backup", json={"destination": str(destination)})
    assert response.status_code == 200
    assert response.json() == {"ok": True, "error": None, "missing": []}
    with ZipFile(destination) as archive:
        assert f"files/{MEETING}" in archive.namelist()


def test_a_backup_names_the_missing_files(running: Running, root: Path, tmp_path: Path) -> None:
    client, _ = running
    (root / "files" / MEETING).unlink()
    response = client.post("/data/backup", json={"destination": str(tmp_path / CHOSEN)})
    assert response.status_code == 200
    body = response.json()
    assert (body["ok"], body["missing"]) == (False, [MEETING])
    assert body["error"]
    assert not (tmp_path / CHOSEN).exists()


def test_restore(running: Running, root: Path, tmp_path: Path) -> None:
    client, services = running
    source = tmp_path / CHOSEN
    assert client.post("/data/backup", json={"destination": str(source)}).json()["ok"]
    services.db.set("theme", "light")
    response = client.post("/data/restore", json={"source": str(source)})
    assert response.status_code == 200
    assert response.json() == {"ok": True, "error": None}
    assert services.db.get("theme") == "dark"


def test_a_refused_restore_says_why(running: Running, root: Path, tmp_path: Path) -> None:
    client, services = running
    source = tmp_path / CHOSEN
    source.write_bytes(b"not a zip")
    response = client.post("/data/restore", json={"source": str(source)})
    assert response.status_code == 200
    assert response.json() == {
        "ok": False,
        "error": "This file is not a complete, readable backup.",
    }
    assert_nothing_changed(services, root)


def test_delete(running: Running, root: Path) -> None:
    client, services = running
    response = client.post("/data/delete", json={"confirm": True})
    assert response.status_code == 200
    assert response.json() == {
        "ok": True,
        "remaining": [],
        "credentials_remain": False,
        "credentials_problem": None,
    }
    assert services.db.get("theme") is None
    assert not (root / "files" / MEETING).exists()


@pytest.mark.parametrize("body", [{"confirm": False}, {}, {"confirm": 1}, {"confirm": "true"}])
def test_delete_without_confirmation(running: Running, root: Path, body: dict[str, object]) -> None:
    client, services = running
    assert client.post("/data/delete", json=body).status_code == 422
    assert_nothing_changed(services, root)


def test_delete_refused_while_recording(client_with: ClientWith, root: Path) -> None:
    client, services = client_with(root, recording=FakeRecording(active=True))
    services.db.set("theme", "dark")
    response = client.post("/data/delete", json={"confirm": True})
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "delete-refused" and "recording" in body["detail"]
    assert services.db.get("theme") == "dark"


@pytest.mark.parametrize("path", ["backup.zip", "..\\backup.zip", "./backup.zip", "", "C:b.zip"])
@pytest.mark.parametrize(
    ("route", "field"), [("/data/backup", "destination"), ("/data/restore", "source")]
)
def test_only_absolute_paths(
    running: Running,
    root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    field: str,
    path: str,
) -> None:
    client, services = running
    monkeypatch.chdir(tmp_path)
    assert client.post(route, json={field: path}).status_code == 422
    assert not list(tmp_path.glob("*.zip"))
    assert_nothing_changed(services, root)


def test_a_path_with_a_null_is_rejected(running: Running, tmp_path: Path) -> None:
    client, _ = running
    destination = str(tmp_path / "a\0b.zip")
    assert client.post("/data/backup", json={"destination": destination}).status_code == 422


def test_chosen_names_are_not_logged(
    running: Running, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    client, _ = running
    caplog.set_level(logging.DEBUG)
    folder = tmp_path / "private folder"
    folder.mkdir()
    saved, bad = folder / CHOSEN, folder / "other meeting.zip"
    bad.write_bytes(b"not a zip")
    client.post("/data/backup", json={"destination": str(saved)})
    client.post("/data/backup", json={"destination": str(folder / "gone" / CHOSEN)})
    client.post("/data/restore", json={"source": str(saved)})
    client.post("/data/restore", json={"source": str(bad)})
    client.post("/data/restore", json={"source": str(folder / "absent meeting.zip")})
    # The test's own HTTP client logs addresses, which hold no chosen path.
    seen = [record for record in caplog.records if record.levelno >= logging.INFO]
    assert seen
    for record in seen:
        text = logging.Formatter().format(record)
        assert "private folder" not in text and "meeting" not in text
        assert "quarterly" not in text


@pytest.mark.parametrize("route", ROUTES)
def test_the_token_is_needed(running: Running, root: Path, tmp_path: Path, route: str) -> None:
    client, services = running
    body = {"confirm": True, "destination": str(tmp_path / CHOSEN), "source": str(tmp_path)}
    response = client.post(route, json=body, headers={"Authorization": "Bearer wrong"})
    assert response.status_code == 401
    assert_nothing_changed(services, root)


@pytest.mark.parametrize("route", ROUTES)
def test_without_services_is_503(tmp_path: Path, route: str) -> None:
    client = TestClient(create_app(TOKEN), headers={"Authorization": f"Bearer {TOKEN}"})
    body = {"confirm": True, "destination": str(tmp_path / CHOSEN), "source": str(tmp_path)}
    response = client.post(route, json=body)
    assert response.status_code == 503
    assert response.json()["code"] == "services-unavailable"


def test_without_a_data_folder(client_with: ClientWith, tmp_path: Path) -> None:
    client, _ = client_with(None)
    backup = client.post("/data/backup", json={"destination": str(tmp_path / CHOSEN)})
    assert (backup.status_code, backup.json()["code"]) == (503, "services-unavailable")
    restored = client.post("/data/restore", json={"source": str(tmp_path / CHOSEN)})
    assert restored.json()["ok"] is False
    deleted = client.post("/data/delete", json={"confirm": True})
    assert (deleted.status_code, deleted.json()["code"]) == (409, "delete-refused")


def in_thread(work: Callable[[], int]) -> tuple[threading.Thread, list[int]]:
    done: list[int] = []
    thread = threading.Thread(target=lambda: done.append(work()), daemon=True)
    thread.start()
    return thread, done


@pytest.mark.parametrize("route", ROUTES)
def test_other_requests_are_answered_while_one_waits_for_the_data(
    running: Running, tmp_path: Path, route: str
) -> None:
    client, services = running
    body = {"confirm": True, "destination": str(tmp_path / CHOSEN), "source": str(tmp_path / "x")}
    with client:  # one event loop for every request
        with services.db.locked():
            waiting, answered = in_thread(lambda: client.post(route, json=body).status_code)
            waiting.join(0.3)
            assert waiting.is_alive()
            others, statuses = in_thread(
                lambda: max(client.get(path).status_code for path in ("/health", "/data"))
            )
            others.join(5)
            assert statuses == [200]
        waiting.join(10)
    assert answered == [200]


def test_data_requests_are_answered_while_delete_waits_for_the_credential_store(
    running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, services = running
    waiting_on_store, release = threading.Event(), threading.Event()
    remove_all = services.vault.remove_all

    def slow_remove_all() -> None:
        waiting_on_store.set()
        release.wait(10)
        remove_all()

    monkeypatch.setattr(services.vault, "remove_all", slow_remove_all)
    with client:
        deleting, answered = in_thread(
            lambda: client.post("/data/delete", json={"confirm": True}).status_code
        )
        try:
            assert waiting_on_store.wait(5)
            others, statuses = in_thread(
                lambda: max(
                    client.get(path).status_code
                    for path in ("/health", "/updates/settings", "/onboarding")
                )
            )
            others.join(5)
            assert statuses == [200]
        finally:
            release.set()
        deleting.join(10)
    assert answered == [200]
    assert services.db.get("theme") is None


def runner_with(services: Services, kind: JobKind, pause_timeout_s: float = 5.0) -> JobRunner:
    services.jobs = JobRunner(
        services.job_store,
        JobRegistry([kind]),
        services.clock,
        tick_s=3600.0,
        pause_timeout_s=pause_timeout_s,
    )
    return services.jobs


def test_delete_all_refused_while_job_stuck(running: Running, root: Path) -> None:
    client, services = running
    kind = Stubborn()
    runner = runner_with(services, kind, pause_timeout_s=0.2)
    runner.start()
    try:
        job = runner.submit("stubborn")
        runner.tick()
        assert kind.started.wait(5)
        response = client.post("/data/delete", json={"confirm": True})
        assert response.status_code == 409
        assert response.json() == {
            "code": "delete-refused",
            "detail": "A background task is still running. Try again in a moment.",
            "missing": [],
        }
        assert_nothing_changed(services, root)
        assert services.job_store.get(job.id) is not None
    finally:
        kind.release.set()
        runner.stop()


def test_delete_all_proceeds_after_job_stops(running: Running, root: Path) -> None:
    client, services = running
    kind = TouchesSettings()
    kind.services = services
    runner = runner_with(services, kind)
    runner.start()
    try:
        runner.submit("touch")
        runner.tick()
        assert kind.inside.wait(5)  # inside `onboarding.changing()`
        deleting, answered = in_thread(
            lambda: client.post("/data/delete", json={"confirm": True}).status_code
        )
        deleting.join(5)
        assert not deleting.is_alive(), "delete-all deadlocked with the job"
        assert answered == [200]
        # Whatever the stopped job wrote went with the old data.
        assert services.db.get("touched") is None
        assert services.db.get("updates.last_success") is None
        assert services.job_store.list() == []
        assert not (root / "files" / MEETING).exists()
        # Jobs are claimed again.
        kind.release.set()
        job = runner.submit("touch")
        runner.tick()
        assert _settled(services, job.id)
    finally:
        kind.release.set()
        runner.stop()
    assert services.db.get("touched") == 1


def _settled(services: Services, job_id: int) -> bool:
    for _ in range(500):
        job = services.job_store.get(job_id)
        if job is not None and job.status is JobStatus.SUCCEEDED:
            return True
        threading.Event().wait(0.01)
    return False


def test_delete_all_waits_for_a_backup_while_jobs_wait_for_the_database(running: Running) -> None:
    """A scheduler pass or a job's result blocked on the database (held, as by a backup) is not
    a job that will not stop: delete-all waits for it however long, then goes ahead.
    """
    client, services = running
    release = threading.Event()
    kind = FakeKind(block=release)
    runner = runner_with(services, kind, pause_timeout_s=0.2)
    runner.start()
    try:
        runner.submit("fake")
        runner.tick()
        with services.db.locked():  # as a backup in progress holds it
            release.set()  # the job ends; storing its result waits for the database
            ticking, _ = in_thread(lambda: (runner.tick(), 0)[1])  # a pass waits too
            ticking.join(0.1)
            deleting, answered = in_thread(
                lambda: client.post("/data/delete", json={"confirm": True}).status_code
            )
            deleting.join(0.6)  # three times the pause timeout
            assert deleting.is_alive() and answered == []
        deleting.join(10)
        ticking.join(10)
    finally:
        runner.stop()
    assert answered == [200]
    assert services.db.get("theme") is None
