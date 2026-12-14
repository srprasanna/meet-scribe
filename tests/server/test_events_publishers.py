"""What publishes events: job status changes and the updates routes."""

import threading
from pathlib import Path

from scribe.events.models import CoreEvent, JobChanged, SettingsChanged, UpdateChanged
from scribe.jobs.base import JobSettings
from scribe.jobs.records import JobStatus
from scribe.server.services import Services
from tests.jobs.fake_kind import FakeKind
from tests.server.conftest import ClientWith
from tests.server.test_jobs_routes import only_fake


def capture(services: Services) -> list[CoreEvent]:
    seen: list[CoreEvent] = []
    services.events.publish = seen.append  # type: ignore[method-assign]
    return seen


def test_job_status_change_publishes_job_changed(client_with: ClientWith, tmp_path: Path) -> None:
    _, services = client_with(tmp_path / "data", job_kinds=only_fake)
    seen = capture(services)
    done = threading.Event()
    publish = services.events.publish

    def watch(event: CoreEvent) -> None:
        publish(event)
        if isinstance(event, JobChanged) and event.status is JobStatus.SUCCEEDED:
            done.set()

    services.events.publish = watch  # type: ignore[method-assign]
    services.jobs.start()
    try:
        job = services.jobs.submit("fake")
        services.jobs.tick()
        assert done.wait(5)
    finally:
        services.jobs.stop()
    assert all(isinstance(e, JobChanged) and e.job_id == job.id and e.kind == "fake" for e in seen)
    statuses = [e.status for e in seen if isinstance(e, JobChanged)]
    assert statuses[0] is JobStatus.PENDING
    assert JobStatus.RUNNING in statuses
    assert statuses[-1] is JobStatus.SUCCEEDED
    assert statuses.index(JobStatus.RUNNING) < statuses.index(JobStatus.SUCCEEDED)


def test_failed_job_event_has_no_error_text(client_with: ClientWith, tmp_path: Path) -> None:
    _, services = client_with(
        tmp_path / "data",
        job_kinds=lambda store, clock: [
            FakeKind(
                raises=ValueError("secret detail"),
                settings=JobSettings(id="fake", name="Fake", max_attempts=1),
            )
        ],
    )
    seen = capture(services)
    done = threading.Event()
    publish = services.events.publish

    def watch(event: CoreEvent) -> None:
        publish(event)
        if isinstance(event, JobChanged) and event.status is JobStatus.FAILED:
            done.set()

    services.events.publish = watch  # type: ignore[method-assign]
    services.jobs.start()
    try:
        services.jobs.submit("fake")
        services.jobs.tick()
        assert done.wait(5)
    finally:
        services.jobs.stop()
    assert "secret detail" not in "".join(e.model_dump_json() for e in seen)


def test_saving_update_settings_publishes_settings_changed(
    client_with: ClientWith, tmp_path: Path
) -> None:
    client, services = client_with(tmp_path)
    seen = capture(services)
    assert client.put("/updates/settings", json={"auto_check": False}).status_code == 204
    assert seen == [SettingsChanged(area="updates")]


def test_a_refused_save_publishes_nothing(client_with: ClientWith) -> None:
    client, services = client_with(None)
    seen = capture(services)
    assert client.put("/updates/settings", json={"auto_check": False}).status_code == 409
    assert seen == []


def test_posting_check_result_publishes_update_changed(
    client_with: ClientWith, tmp_path: Path
) -> None:
    client, services = client_with(tmp_path)
    seen = capture(services)
    body = {"ok": True, "available": {"version": "9.9.9"}}
    assert client.post("/updates/result", json=body).status_code == 204
    assert seen == [UpdateChanged()]
