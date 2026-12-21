"""Requests for a calendar sync: no duplicate queueing, and no lost connect trigger."""

import contextlib
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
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


class Other(JobKind):
    settings = JobSettings(id="other.kind", name="Other", concurrency=1)

    def run(self, ctx: JobContext) -> None:
        return None


class Rig:
    def __init__(self, db: Database) -> None:
        self.store = JobStore(db)
        self.executor = ManualExecutor()
        self.runner = JobRunner(
            self.store,
            JobRegistry([Quiet(), Other()]),
            clock=FakeClock(NOW).now,
            executor=self.executor,
            tick_s=3600.0,
            jitter=lambda: 1.0,
        )
        self.trigger = SyncTrigger(self.runner, self.store, clock=lambda: NOW)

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


# --- Other kinds of job are none of its business. ---


def test_a_pending_job_of_another_kind_does_not_swallow_a_request(rig: Rig) -> None:
    other = rig.runner.submit("other.kind")
    assert rig.trigger.request() is True
    assert rig.trigger.request("abc123") is False  # the all-accounts job covers it
    assert rig.jobs(JobStatus.PENDING) == [{}]
    assert rig.store.get(other.id).status is JobStatus.PENDING  # type: ignore[union-attr]


def test_a_running_job_of_another_kind_does_not_drop_a_request(rig: Rig) -> None:
    rig.runner.submit("other.kind")
    rig.start_one()
    assert [j.kind for j in rig.store.list(status=JobStatus.RUNNING)] == ["other.kind"]
    assert rig.trigger.request() is True
    assert rig.jobs(JobStatus.PENDING) == [{}]


def test_widening_never_cancels_another_kinds_job(rig: Rig) -> None:
    other = rig.runner.submit("other.kind")
    rig.trigger.request("abc123")
    assert rig.trigger.request("def456") is True
    assert rig.store.get(other.id).status is JobStatus.PENDING  # type: ignore[union-attr]
    assert [j.kind for j in rig.store.list(status=JobStatus.CANCELLED)] == ["calendar.sync"]


# --- A retry waiting out its backoff does not hold back a connect. ---


def later(minutes: int = 2) -> datetime:
    return NOW + timedelta(minutes=minutes)


def test_a_connect_is_not_absorbed_by_a_job_waiting_for_a_retry(rig: Rig) -> None:
    waiting = rig.runner.submit("calendar.sync", {"account_id": "abc123"}, run_at=later())
    assert rig.trigger.request("abc123") is True
    assert rig.jobs(JobStatus.PENDING) == [{"account_id": "abc123"}]
    assert rig.store.get(waiting.id).status is JobStatus.CANCELLED  # type: ignore[union-attr]
    (fresh,) = rig.store.list("calendar.sync", JobStatus.PENDING)
    assert fresh.run_at <= NOW


def test_a_waiting_retry_for_another_account_is_widened_into_the_new_job(rig: Rig) -> None:
    rig.runner.submit("calendar.sync", {"account_id": "abc123"}, run_at=later())
    assert rig.trigger.request("def456") is True
    assert rig.jobs(JobStatus.PENDING) == [{}]


def test_a_wake_request_is_still_covered_by_a_job_waiting_for_a_retry(rig: Rig) -> None:
    rig.runner.submit("calendar.sync", {}, run_at=later())
    assert rig.trigger.request() is False
    assert len(rig.jobs(JobStatus.PENDING)) == 1


# --- Requests from two threads at once. ---


def race(rig: Rig, first: str | None, second: str | None) -> list[bool]:
    """Both requests have read the pending jobs before either writes (bounded wait)."""
    barrier = threading.Barrier(2, timeout=0.5)
    real = rig.store.list

    def list_then_meet(*args: Any, **kwargs: Any) -> Any:
        found = real(*args, **kwargs)
        # Broken when the other request is held back by the trigger's lock.
        with contextlib.suppress(threading.BrokenBarrierError):
            barrier.wait()
        return found

    rig.store.list = list_then_meet  # type: ignore[method-assign]
    results: dict[int, bool] = {}

    def call(slot: int, account_id: str | None) -> None:
        results[slot] = rig.trigger.request(account_id)

    threads = [
        threading.Thread(target=call, args=(0, first)),
        threading.Thread(target=call, args=(1, second)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    rig.store.list = real  # type: ignore[method-assign]
    return [results[0], results[1]]


def test_two_requests_at_once_queue_one_job(rig: Rig) -> None:
    results = race(rig, None, None)
    assert sorted(results) == [False, True]
    assert rig.jobs(JobStatus.PENDING) == [{}]


def test_an_account_and_an_all_request_at_once_end_with_one_covering_job(rig: Rig) -> None:
    race(rig, "abc123", None)
    assert rig.jobs(JobStatus.PENDING) == [{}]
