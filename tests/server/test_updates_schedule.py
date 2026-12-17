"""The update check is scheduled as the user chose, at startup and every 24 hours."""

import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx2
import pytest

from scribe.core.ports import DataUnavailable
from scribe.core.updates import AvailableUpdate
from scribe.jobs.records import JobStatus
from scribe.server.services import Services
from tests.jobs.clock import FakeClock
from tests.jobs.test_update_check import FEED_URL, feed, serving
from tests.server.conftest import ClientWith

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


@pytest.fixture
def begin() -> Iterator[Callable[[Services], None]]:
    """Declares the recurring jobs and starts the runner, which is stopped after the test."""
    started: list[Services] = []

    def go(services: Services) -> None:
        services.schedule_jobs()
        services.jobs.start()
        started.append(services)

    yield go
    for services in started:
        services.jobs.stop()


def settle(services: Services) -> None:
    """Waits for the jobs the last tick started."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if all(
            job.status not in (JobStatus.RUNNING,) for job in services.job_store.list(limit=100)
        ):
            return
        time.sleep(0.01)
    raise AssertionError("jobs did not finish")


def test_checks_turned_off_make_no_request(
    client_with: ClientWith, tmp_path: Path, begin: Callable[[Services], None]
) -> None:
    seen: list[httpx2.Request] = []
    clock = FakeClock(NOW)
    client, services = client_with(
        tmp_path, clock=clock.now, update_feed=FEED_URL, http=serving(feed("newer"), seen=seen)
    )
    assert client.put("/updates/settings", json={"auto_check": False}).status_code == 204
    begin(services)
    for _ in range(3):
        clock.advance(timedelta(days=1))
        services.jobs.tick()
        settle(services)
    assert seen == []
    assert services.updates.view().available is None


def test_turning_auto_check_back_on_reschedules(
    client_with: ClientWith, tmp_path: Path, begin: Callable[[Services], None]
) -> None:
    seen: list[httpx2.Request] = []
    clock = FakeClock(NOW)
    client, services = client_with(
        tmp_path, clock=clock.now, update_feed=FEED_URL, http=serving(feed("newer"), seen=seen)
    )
    client.put("/updates/settings", json={"auto_check": False})
    begin(services)
    services.jobs.tick()
    settle(services)
    assert seen == []
    assert client.put("/updates/settings", json={"auto_check": True}).status_code == 204
    services.jobs.tick()
    settle(services)
    assert len(seen) == 1
    assert services.updates.view().available == AvailableUpdate(
        "v0.2.0", "Faster start.\n\n- Fixes a crash."
    )
    clock.advance(timedelta(hours=23))
    services.jobs.tick()
    settle(services)
    assert len(seen) == 1
    clock.advance(timedelta(hours=1))
    services.jobs.tick()
    settle(services)
    assert len(seen) == 2


def test_the_first_check_is_due_at_startup(
    client_with: ClientWith, tmp_path: Path, begin: Callable[[Services], None]
) -> None:
    seen: list[httpx2.Request] = []
    _, services = client_with(tmp_path, update_feed=FEED_URL, http=serving(feed("same"), seen=seen))
    begin(services)
    services.jobs.tick()
    settle(services)
    assert len(seen) == 1


def test_turning_checks_off_stops_a_running_schedule(
    client_with: ClientWith, tmp_path: Path, begin: Callable[[Services], None]
) -> None:
    seen: list[httpx2.Request] = []
    clock = FakeClock(NOW)
    client, services = client_with(
        tmp_path, clock=clock.now, update_feed=FEED_URL, http=serving(feed("same"), seen=seen)
    )
    begin(services)
    services.jobs.tick()
    settle(services)
    assert len(seen) == 1
    assert client.put("/updates/settings", json={"auto_check": False}).status_code == 204
    clock.advance(timedelta(days=2))
    services.jobs.tick()
    settle(services)
    assert len(seen) == 1


def test_restore_brings_the_schedule_in_step_with_the_restored_choice(
    client_with: ClientWith, tmp_path: Path, begin: Callable[[Services], None]
) -> None:
    seen: list[httpx2.Request] = []
    clock = FakeClock(NOW)
    client, services = client_with(
        tmp_path / "data",
        clock=clock.now,
        update_feed=FEED_URL,
        http=serving(feed("same"), seen=seen),
    )
    assert client.put("/updates/settings", json={"auto_check": False}).status_code == 204
    backup = tmp_path / "backup.zip"
    assert client.post("/data/backup", json={"destination": str(backup)}).json()["ok"]
    assert client.put("/updates/settings", json={"auto_check": True}).status_code == 204
    begin(services)
    services.jobs.tick()
    settle(services)
    assert len(seen) == 1
    assert client.post("/data/restore", json={"source": str(backup)}).json()["ok"]
    clock.advance(timedelta(days=2))
    services.jobs.tick()
    settle(services)
    assert len(seen) == 1  # the restored choice is off


def test_delete_all_brings_the_schedule_in_step_with_the_default(
    client_with: ClientWith, tmp_path: Path, begin: Callable[[Services], None]
) -> None:
    seen: list[httpx2.Request] = []
    clock = FakeClock(NOW)
    client, services = client_with(
        tmp_path / "data",
        clock=clock.now,
        update_feed=FEED_URL,
        http=serving(feed("same"), seen=seen),
    )
    assert client.put("/updates/settings", json={"auto_check": False}).status_code == 204
    begin(services)
    services.jobs.tick()
    settle(services)
    assert seen == []
    assert client.post("/data/delete", json={"confirm": True}).json()["ok"]
    clock.advance(timedelta(days=2))
    services.jobs.tick()
    settle(services)
    assert len(seen) == 1  # fresh data checks again


def test_a_due_check_makes_no_request_when_the_choice_is_off_whatever_the_schedule(
    client_with: ClientWith, tmp_path: Path, begin: Callable[[Services], None]
) -> None:
    seen: list[httpx2.Request] = []
    client, services = client_with(
        tmp_path, update_feed=FEED_URL, http=serving(feed("newer"), seen=seen)
    )
    assert client.put("/updates/settings", json={"auto_check": False}).status_code == 204
    begin(services)
    # Something re-enabled the schedule, as a startup that could not read the choice does.
    services.jobs.enable_schedule("updates.check", "default")
    services.jobs.tick()
    settle(services)
    assert seen == []
    assert services.updates.view().available is None


def test_startup_without_readable_data_makes_no_request_when_the_choice_is_off(
    client_with: ClientWith,
    tmp_path: Path,
    begin: Callable[[Services], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[httpx2.Request] = []
    client, services = client_with(
        tmp_path, update_feed=FEED_URL, http=serving(feed("newer"), seen=seen)
    )
    assert client.put("/updates/settings", json={"auto_check": False}).status_code == 204
    real = services.updates.auto_check
    calls = {"n": 0}

    def flaky() -> bool:
        calls["n"] += 1
        if calls["n"] == 1:
            raise DataUnavailable("not readable yet")
        return real()

    monkeypatch.setattr(services.updates, "auto_check", flaky)
    begin(services)  # the sync sees DataUnavailable and turns the schedule on
    services.jobs.tick()
    settle(services)
    assert seen == []


def test_a_restart_checks_at_once_though_the_stored_check_is_hours_away(
    client_with: ClientWith, tmp_path: Path, begin: Callable[[Services], None]
) -> None:
    seen: list[httpx2.Request] = []
    clock = FakeClock(NOW)
    _, services = client_with(
        tmp_path, clock=clock.now, update_feed=FEED_URL, http=serving(feed("same"), seen=seen)
    )
    begin(services)
    services.jobs.tick()
    settle(services)
    assert len(seen) == 1
    clock.advance(timedelta(hours=4))
    services.jobs.tick()
    settle(services)
    assert len(seen) == 1  # the stored rhythm: the next one is 20 hours away
    services.schedule_jobs()  # a start of the core, over the same database
    services.jobs.tick()
    settle(services)
    assert len(seen) == 2
    services.jobs.tick()
    settle(services)
    assert len(seen) == 2


def test_a_restart_with_a_due_check_runs_it_once(
    client_with: ClientWith, tmp_path: Path, begin: Callable[[Services], None]
) -> None:
    seen: list[httpx2.Request] = []
    clock = FakeClock(NOW)
    _, services = client_with(
        tmp_path, clock=clock.now, update_feed=FEED_URL, http=serving(feed("same"), seen=seen)
    )
    begin(services)
    services.jobs.tick()
    settle(services)
    clock.advance(timedelta(hours=25))
    services.schedule_jobs()
    services.jobs.tick()
    settle(services)
    assert len(seen) == 2


def test_a_restart_with_checks_off_runs_nothing(
    client_with: ClientWith, tmp_path: Path, begin: Callable[[Services], None]
) -> None:
    seen: list[httpx2.Request] = []
    clock = FakeClock(NOW)
    client, services = client_with(
        tmp_path, clock=clock.now, update_feed=FEED_URL, http=serving(feed("same"), seen=seen)
    )
    begin(services)
    services.jobs.tick()
    settle(services)
    assert client.put("/updates/settings", json={"auto_check": False}).status_code == 204
    clock.advance(timedelta(hours=4))
    services.schedule_jobs()
    services.jobs.tick()
    settle(services)
    assert len(seen) == 1
