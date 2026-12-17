"""Pausing the job runner while the data is deleted or replaced (design D4)."""

import threading
from collections.abc import Callable, Iterator
from concurrent.futures import Executor
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import delete, select

from scribe.jobs.base import JobKind
from scribe.jobs.records import JobRecord, JobStatus
from scribe.jobs.registry import JobRegistry
from scribe.jobs.runner import JobRunner, JobsBusy
from scribe.server.services import DATA_DIR_ENV, Services, build_services
from scribe.storage.database import Database
from scribe.storage.jobs import JobStore
from scribe.storage.models import ScheduleRow, Setting
from tests.fakes.credentials import FakeBackend
from tests.jobs.clock import FakeClock
from tests.jobs.executors import InlineExecutor
from tests.jobs.fake_kind import FakeKind, Stubborn, TouchesSettings
from tests.storage.helpers import opened

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
WAIT_S = 5.0


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = opened(tmp_path)
    yield database
    database.close()


@pytest.fixture
def store(db: Database) -> JobStore:
    return JobStore(db)


def runner_for(
    store: JobStore,
    kinds: list[JobKind],
    pause_timeout_s: float = WAIT_S,
    executor: Executor | None = None,
) -> JobRunner:
    return JobRunner(
        store,
        JobRegistry(kinds),
        clock=FakeClock(NOW).now,
        executor=executor,
        tick_s=3600.0,
        pause_timeout_s=pause_timeout_s,
        jitter=lambda: 1.0,
    )


def wait_until(condition: Callable[[], bool]) -> None:
    pause = threading.Event()
    for _ in range(int(WAIT_S / 0.01)):
        if condition():
            return
        pause.wait(0.01)
    raise AssertionError("not reached in time")


def current(store: JobStore, job: JobRecord) -> JobRecord:
    record = store.get(job.id)
    assert record is not None
    return record


def test_paused_requests_stop_and_returns_attempt(store: JobStore) -> None:
    release = threading.Event()
    kind = FakeKind(block=release)
    runner = runner_for(store, [kind])
    runner.start()
    try:
        job = runner.submit("fake")
        runner.tick()
        wait_until(lambda: kind.runs == 1)
        with runner.paused():
            inside = current(store, job)
            assert (inside.status, inside.attempts) == (JobStatus.PENDING, 0)
        after = current(store, job)
        assert (after.status, after.attempts) == (JobStatus.PENDING, 0)
        release.set()
        runner.tick()
        wait_until(lambda: current(store, job).status is JobStatus.SUCCEEDED)
    finally:
        runner.stop()
    assert current(store, job).attempts == 1


def test_paused_refuses_when_job_will_not_stop(store: JobStore) -> None:
    stubborn, other = Stubborn(), FakeKind()
    runner = runner_for(store, [stubborn, other], pause_timeout_s=0.2)
    runner.start()
    try:
        runner.submit("stubborn")
        runner.tick()
        assert stubborn.started.wait(WAIT_S)
        entered = False
        with (
            pytest.raises(JobsBusy, match="A background task is still running"),
            runner.paused(),
        ):
            entered = True
        assert not entered
        # The flag is cleared: claims go on.
        job = runner.submit("fake")
        runner.tick()
        wait_until(lambda: current(store, job).status is JobStatus.SUCCEEDED)
    finally:
        stubborn.release.set()
        runner.stop()
    assert other.runs == 1


def test_no_claims_while_paused(store: JobStore) -> None:
    kind = FakeKind()
    runner = runner_for(store, [kind], executor=InlineExecutor())
    with runner.paused():
        job = runner.submit("fake")
        runner.tick()
        assert kind.runs == 0
        assert current(store, job).status is JobStatus.PENDING
    runner.tick()
    assert kind.runs == 1
    assert current(store, job).status is JobStatus.SUCCEEDED


def test_schedules_reapplied_after_pause(store: JobStore, db: Database) -> None:
    runner = runner_for(store, [FakeKind()], executor=InlineExecutor())
    runner.schedule_every("fake", "poll", minutes=30)
    runner.disable_schedule("fake", "poll")
    with runner.paused():
        with db.session() as session:  # as delete-all would
            session.execute(delete(ScheduleRow))
        assert store.list_schedules() == []
    (schedule,) = store.list_schedules()
    assert (schedule.key, schedule.every_minutes, schedule.enabled) == ("poll", 30, False)


def test_jobs_left_running_in_new_data_run_again_after_pause(store: JobStore) -> None:
    kind = FakeKind()
    runner = runner_for(store, [kind], executor=InlineExecutor())
    with runner.paused():
        # A restored backup taken while a job was running.
        added = store.add_job("fake", {}, NOW, NOW)
        assert added is not None
        store.claim_due(NOW, {"fake": 1})
    recovered = current(store, added)
    assert (recovered.status, recovered.attempts) == (JobStatus.PENDING, 0)
    runner.tick()
    assert current(store, added).status is JobStatus.SUCCEEDED


# Review Focus 1: a job inside `onboarding.changing()` or `UpdateService.record_result` when
# delete-all or restore pauses.


@pytest.fixture
def services(tmp_path: Path) -> Iterator[Services]:
    built = build_services(
        {DATA_DIR_ENV: str(tmp_path / "data")}, emit=lambda line: None, backend=FakeBackend()
    )
    yield built
    built.jobs.stop()
    built.db.close()


def settings_rows(db: Database) -> list[str]:
    with db.session() as session:
        return list(session.scalars(select(Setting.key)))


def test_job_calling_onboarding_changing_during_pause_does_not_deadlock(
    services: Services,
) -> None:
    kind = TouchesSettings()
    kind.services = services
    services.jobs = JobRunner(
        services.job_store, JobRegistry([kind]), clock=services.clock, tick_s=3600.0
    )
    files = services.files
    assert files is not None
    runner = services.jobs
    runner.start()
    job = runner.submit("touch")
    runner.tick()
    assert kind.inside.wait(WAIT_S)

    def pause_as_delete_all() -> None:
        with (
            services.providers.paused(),
            services.jobs.paused(),
            services.onboarding.paused(),
            files.paused(),
            services.db.locked(),
            services.db.session() as session,
        ):  # the data is replaced
            session.execute(delete(Setting))

    pausing = threading.Thread(target=pause_as_delete_all, daemon=True)
    pausing.start()
    pausing.join(WAIT_S)
    assert not pausing.is_alive(), "the pause deadlocked"

    assert settings_rows(services.db) == []
    interrupted = current(services.job_store, job)
    assert (interrupted.status, interrupted.attempts) == (JobStatus.PENDING, 0)

    kind.release.set()
    runner.tick()
    wait_until(lambda: current(services.job_store, job).status is JobStatus.SUCCEEDED)
    assert current(services.job_store, job).attempts == 1
    assert services.db.get("touched") == 1
