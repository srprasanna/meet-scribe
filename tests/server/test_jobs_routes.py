"""Reading and cancelling background jobs over HTTP."""

from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from scribe.jobs.base import JobKind
from scribe.jobs.records import JobStatus
from scribe.jobs.registry import JobRegistry
from scribe.jobs.runner import JobRunner
from scribe.server.services import Services
from scribe.storage.jobs import JobStore
from tests.jobs.executors import InlineExecutor
from tests.jobs.fake_kind import FakeKind
from tests.server.conftest import ClientWith


def only_fake(store: JobStore, clock: Callable[[], datetime]) -> list[JobKind]:
    return [FakeKind()]


def running(client_with: ClientWith, tmp_path: Path) -> tuple[TestClient, Services]:
    return client_with(tmp_path / "data", job_kinds=only_fake)


def test_list_and_get(client_with: ClientWith, tmp_path: Path) -> None:
    client, services = running(client_with, tmp_path)
    first = services.jobs.submit("fake", {"secret": "never shown"})
    second = services.jobs.submit("fake", run_at=services.clock() + timedelta(hours=1))

    listed = client.get("/jobs")
    assert listed.status_code == 200
    body = listed.json()
    assert [job["id"] for job in body] == [second.id, first.id]
    assert set(body[0]) == {
        "id",
        "kind",
        "status",
        "attempts",
        "last_error",
        "run_at",
        "started_at",
        "finished_at",
        "schedule_id",
    }
    assert "never shown" not in listed.text

    one = client.get(f"/jobs/{first.id}")
    assert one.status_code == 200
    assert (one.json()["kind"], one.json()["status"], one.json()["attempts"]) == (
        "fake",
        "pending",
        0,
    )


def test_list_filters(client_with: ClientWith, tmp_path: Path) -> None:
    client, services = running(client_with, tmp_path)
    kept = services.jobs.submit("fake")
    services.jobs.cancel(services.jobs.submit("fake").id)
    assert [j["id"] for j in client.get("/jobs", params={"status": "pending"}).json()] == [kept.id]
    assert client.get("/jobs", params={"kind": "other"}).json() == []
    assert len(client.get("/jobs", params={"limit": 1}).json()) == 1
    assert client.get("/jobs", params={"limit": 501}).status_code == 422
    assert client.get("/jobs", params={"limit": 0}).status_code == 422
    assert client.get("/jobs", params={"status": "sleeping"}).status_code == 422


def test_unknown_job_is_404(client_with: ClientWith, tmp_path: Path) -> None:
    client, _ = running(client_with, tmp_path)
    for response in (client.get("/jobs/999"), client.post("/jobs/999/cancel")):
        assert response.status_code == 404
        assert response.json()["code"] == "unknown-job"


def test_cancel_pending(client_with: ClientWith, tmp_path: Path) -> None:
    client, services = running(client_with, tmp_path)
    job = services.jobs.submit("fake")
    response = client.post(f"/jobs/{job.id}/cancel")
    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"
    stored = services.job_store.get(job.id)
    assert stored is not None and stored.status is JobStatus.CANCELLED


def test_cancel_finished_is_409(client_with: ClientWith, tmp_path: Path) -> None:
    client, services = running(client_with, tmp_path)
    # One that runs each job as soon as it is claimed, on this thread.
    services.jobs = JobRunner(
        services.job_store, JobRegistry([FakeKind()]), services.clock, executor=InlineExecutor()
    )
    job = services.jobs.submit("fake")
    services.jobs.tick()
    response = client.post(f"/jobs/{job.id}/cancel")
    assert response.status_code == 409
    assert response.json()["code"] == "job-finished"
    stored = services.job_store.get(job.id)
    assert stored is not None and stored.status is JobStatus.SUCCEEDED


def test_jobs_need_a_data_folder(client_with: ClientWith) -> None:
    client, _ = client_with(None)
    response = client.get("/jobs")
    assert response.status_code == 409
    assert response.json()["code"] == "data-unavailable"
