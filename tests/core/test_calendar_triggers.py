"""Requests for a calendar sync: no duplicate queueing, and no lost connect trigger."""

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from scribe.core.calendar_triggers import SyncTrigger
from scribe.jobs.base import JobContext, JobKind, JobSettings
from scribe.jobs.records import JobStatus
from scribe.jobs.registry import JobRegistry
from scribe.jobs.runner import JobRunner
from scribe.storage.database import Database
from scribe.storage.jobs import JobStore
from tests.jobs.clock import FakeClock
from tests.jobs.executors import ManualExecutor
from tests.storage.helpers import opened

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


class Quiet(JobKind):
    settings = JobSettings(id="calendar.sync", name="Calendar sync", concurrency=1)

    def run(self, ctx: JobContext) -> None:
        return None


class Rig:
    def __init__(self, db: Database) -> None:
        self.store = JobStore(db)
        self.executor = ManualExecutor()
        self.runner = JobRunner(
            self.store,
            JobRegistry([Quiet()]),
            clock=FakeClock(NOW).now,
            executor=self.executor,
            tick_s=3600.0,
            jitter=lambda: 1.0,
        )
        self.trigger = SyncTrigger(self.runner, self.store)

    def jobs(self, status: JobStatus) -> list[dict[str, Any]]:
        return [j.payload for j in self.store.list("calendar.sync", status)]

    def start_one(self) -> None:
        """Claims the pending job; the manual executor keeps it running."""
        self.runner.tick()


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = opened(tmp_path)
    yield database
    database.close()


@pytest.fixture
def rig(db: Database) -> Rig:
    return Rig(db)


def test_a_request_queues_one_job_for_every_account(rig: Rig) -> None:
    assert rig.trigger.request() is True
    assert rig.jobs(JobStatus.PENDING) == [{}]


def test_a_request_for_an_account_names_only_its_id(rig: Rig) -> None:
    assert rig.trigger.request("abc123") is True
    assert rig.jobs(JobStatus.PENDING) == [{"account_id": "abc123"}]


def test_a_second_request_while_one_is_queued_adds_nothing(rig: Rig) -> None:
    assert rig.trigger.request() is True
    assert rig.trigger.request() is False
    assert rig.trigger.request("abc123") is False  # covered by the all-accounts job
    assert len(rig.store.list("calendar.sync")) == 1


def test_the_same_account_twice_is_one_job(rig: Rig) -> None:
    assert rig.trigger.request("abc123") is True
    assert rig.trigger.request("abc123") is False
    assert len(rig.store.list("calendar.sync")) == 1


def test_another_account_widens_the_queued_job_instead_of_being_lost(rig: Rig) -> None:
    rig.trigger.request("abc123")
    assert rig.trigger.request("def456") is True
    assert rig.jobs(JobStatus.PENDING) == [{}]
    assert rig.jobs(JobStatus.CANCELLED) == [{"account_id": "abc123"}]


def test_a_request_for_all_widens_a_queued_account_job(rig: Rig) -> None:
    rig.trigger.request("abc123")
    assert rig.trigger.request() is True
    assert rig.jobs(JobStatus.PENDING) == [{}]


def test_a_wake_or_network_request_while_one_runs_is_dropped(rig: Rig) -> None:
    rig.trigger.request()
    rig.start_one()
    assert rig.jobs(JobStatus.RUNNING) == [{}]
    assert rig.trigger.request() is False
    assert rig.jobs(JobStatus.PENDING) == []


def test_a_connect_while_a_sync_runs_queues_one_follow_up(rig: Rig) -> None:
    rig.trigger.request()
    rig.start_one()  # it may have listed the accounts before this one was added
    assert rig.trigger.request("abc123") is True
    assert rig.trigger.request("abc123") is False
    assert rig.trigger.request("def456") is True  # widened into the same single follow-up
    assert rig.jobs(JobStatus.PENDING) == [{}]
    rig.start_one()  # concurrency 1: the follow-up waits for the running job
    assert len(rig.jobs(JobStatus.RUNNING)) == 1


def test_after_a_job_finished_a_request_queues_again(rig: Rig) -> None:
    rig.trigger.request()
    rig.start_one()
    rig.executor.run_all()
    assert rig.jobs(JobStatus.SUCCEEDED) == [{}]
    assert rig.trigger.request() is True


def test_ensure_schedule_is_every_five_minutes_and_idempotent(rig: Rig) -> None:
    rig.trigger.ensure_schedule()
    rig.trigger.ensure_schedule()
    (schedule,) = rig.store.list_schedules()
    assert (schedule.kind, schedule.key, schedule.every_minutes) == ("calendar.sync", "all", 5)


def test_calling_the_trigger_swallows_the_answer(rig: Rig) -> None:
    rig.trigger(None)
    rig.trigger(None)
    rig.trigger("abc123")
    assert len(rig.store.list("calendar.sync", JobStatus.PENDING)) == 1


def test_calling_the_trigger_never_raises(rig: Rig, caplog: pytest.LogCaptureFixture) -> None:
    class Broken(SyncTrigger):
        def request(self, account_id: str | None = None) -> bool:
            raise RuntimeError("SECRET-TITLE")

    Broken(rig.runner, rig.store)("abc123")
    assert "SECRET-TITLE" not in caplog.text
