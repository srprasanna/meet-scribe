"""The `calendar.sync` job kind: what it calls, how it ends, and that it stops when asked."""

import logging
import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scribe.core.calendar_sync import SyncReport
from scribe.core.ports import VendorFailed, VendorUnreachable
from scribe.jobs.base import JobCancelled, JobContext, Outcome
from scribe.jobs.kinds import builtin_job_kinds
from scribe.jobs.kinds.calendar_sync import CalendarSyncJob
from scribe.jobs.records import JobRecord, JobStatus
from scribe.jobs.registry import JobRegistry
from scribe.jobs.runner import JobRunner
from scribe.storage.database import Database
from scribe.storage.jobs import JobStore
from tests.jobs.clock import FakeClock
from tests.jobs.executors import InlineExecutor
from tests.storage.helpers import opened

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
WAIT_S = 5.0
SECRET_TITLE = "SECRET-TITLE"
UNEXPECTED = "The job failed unexpectedly."


class FakeSync:
    """Stands in for `CalendarSyncService`: scripted reports, a record of the calls."""

    def __init__(
        self,
        report: SyncReport | Exception | None = None,
        changed: bool = False,
    ) -> None:
        self.report = report if report is not None else SyncReport(1, 0, False)
        self.changed = changed
        self.calls: list[tuple[str, str | None, threading.Event | None]] = []

    def sync_all(self, cancelled: threading.Event | None = None) -> SyncReport:
        self.calls.append(("all", None, cancelled))
        if isinstance(self.report, Exception):
            raise self.report
        return self.report

    def sync_account(self, account_id: str, cancelled: threading.Event | None = None) -> bool:
        self.calls.append(("one", account_id, cancelled))
        if isinstance(self.report, Exception):
            raise self.report
        return self.changed


def context(payload: dict[str, str] | None = None) -> JobContext:
    return JobContext(job_id=1, payload=payload or {}, attempt=1, cancelled=threading.Event())


def test_without_a_payload_every_account_is_synced() -> None:
    sync = FakeSync()
    ctx = context()
    assert CalendarSyncJob(sync).execute(ctx) == Outcome("succeeded")
    assert sync.calls == [("all", None, ctx.cancelled)]


def test_with_an_account_only_that_account_is_synced() -> None:
    sync = FakeSync()
    ctx = context({"account_id": "abc123"})
    assert CalendarSyncJob(sync).execute(ctx) == Outcome("succeeded")
    assert sync.calls == [("one", "abc123", ctx.cancelled)]


def test_settings_are_the_designed_ones() -> None:
    s = CalendarSyncJob.settings
    assert (s.id, s.max_attempts, s.backoff_base_s, s.concurrency, s.timeout_s) == (
        "calendar.sync",
        3,
        60,
        1,
        120,
    )


@pytest.mark.parametrize(
    "report",
    [
        SyncReport(1, 0, True),
        SyncReport(0, 1, False),  # a plain failure of the one account is not the job's
        SyncReport(0, 0, False),  # nothing to do (no accounts, or all waiting for a retry)
        SyncReport(0, 1, False, blocked_on_user=1),  # one failed, one waiting
        SyncReport(1, 0, False, blocked_on_user=1),  # one fine, one waiting
    ],
)
def test_the_job_succeeds_unless_only_the_user_can_help(report: SyncReport) -> None:
    assert CalendarSyncJob(FakeSync(report)).execute(context()) == Outcome("succeeded")


def test_the_job_cannot_succeed_when_every_account_waits_for_the_user() -> None:
    outcome = CalendarSyncJob(FakeSync(SyncReport(0, 0, False, blocked_on_user=2))).execute(
        context()
    )
    assert outcome.kind == "failed"
    assert outcome.error == "Every calendar account needs you to reconnect it or approve access."


@pytest.mark.parametrize("error", [VendorUnreachable("down"), VendorFailed("boom")])
def test_a_vendor_failure_that_escapes_is_a_retry(error: Exception) -> None:
    outcome = CalendarSyncJob(FakeSync(error)).execute(context())
    assert outcome.kind == "retry"


def test_an_unexpected_error_is_a_retry_with_fixed_text_and_nothing_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    job = CalendarSyncJob(FakeSync(RuntimeError(SECRET_TITLE)))
    assert job.execute(context()) == Outcome("retry", UNEXPECTED)
    assert SECRET_TITLE not in caplog.text


def test_the_log_holds_counts_only(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    CalendarSyncJob(FakeSync(SyncReport(2, 1, True, 1))).execute(context())
    CalendarSyncJob(FakeSync(changed=True)).execute(context({"account_id": "abc123"}))
    assert "2 calendar accounts" in caplog.text
    assert SECRET_TITLE not in caplog.text


def test_builtin_kinds_register_the_job_only_with_a_service() -> None:
    store = JobStore.__new__(JobStore)  # never used: kinds only keep it
    without = builtin_job_kinds(store, lambda: NOW)
    assert "calendar.sync" not in JobRegistry(without).ids()
    with_service = builtin_job_kinds(store, lambda: NOW, calendar_sync=FakeSync())  # type: ignore[arg-type]
    assert "calendar.sync" in JobRegistry(with_service).ids()


# --- With a runner. ---


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = opened(tmp_path)
    yield database
    database.close()


@pytest.fixture
def store(db: Database) -> JobStore:
    return JobStore(db)


def runner_for(store: JobStore, sync: FakeSync, clock: FakeClock) -> JobRunner:
    return JobRunner(
        store,
        JobRegistry([CalendarSyncJob(sync)]),
        clock=clock.now,
        executor=InlineExecutor(),
        tick_s=3600.0,
        jitter=lambda: 1.0,
    )


def only(store: JobStore) -> JobRecord:
    (job,) = store.list("calendar.sync")
    return job


def test_an_unexpected_error_is_retried_per_the_settings_with_fixed_text(store: JobStore) -> None:
    clock = FakeClock(NOW)
    runner = runner_for(store, FakeSync(RuntimeError(SECRET_TITLE)), clock)
    runner.submit("calendar.sync")
    for _ in range(3):
        runner.tick()
        clock.advance(timedelta(hours=1))
    job = only(store)
    assert (job.status, job.attempts, job.last_error) == (JobStatus.FAILED, 3, UNEXPECTED)
    assert SECRET_TITLE not in repr(job)


def test_a_job_for_accounts_that_all_need_the_user_fails_at_once(store: JobStore) -> None:
    sync = FakeSync(SyncReport(0, 0, False, blocked_on_user=1))
    runner = runner_for(store, sync, FakeClock(NOW))
    runner.submit("calendar.sync")
    runner.tick()
    job = only(store)
    assert (job.status, job.attempts) == (JobStatus.FAILED, 1)


def test_a_long_gap_catches_up_with_one_run(store: JobStore) -> None:
    clock = FakeClock(NOW)
    sync = FakeSync()
    runner = runner_for(store, sync, clock)
    runner.schedule_every("calendar.sync", "all", 5)
    runner.tick()
    assert len(sync.calls) == 1
    clock.advance(timedelta(days=3))  # asleep, or the app was closed
    runner.tick()
    runner.tick()
    assert len(sync.calls) == 2  # one run, not one per missed slot


# --- Pausing. ---


class SlowSync(FakeSync):
    """Two calendars; waits on `release` between them, and writes only if not cancelled."""

    def __init__(self) -> None:
        super().__init__()
        self.started = threading.Event()
        self.release = threading.Event()
        self.written: list[str] = []
        self.cancel_seen = threading.Event()

    def sync_all(self, cancelled: threading.Event | None = None) -> SyncReport:
        assert cancelled is not None
        self.written.append("first")
        self.started.set()
        while not self.release.wait(0.01):
            if cancelled.is_set():
                self.cancel_seen.set()
                break
        if cancelled.is_set():
            self.cancel_seen.set()
            raise JobCancelled  # the service stops before the next write
        self.written.append("second")
        return SyncReport(1, 0, True)


def wait_until(condition: Callable[[], bool]) -> None:
    pause = threading.Event()
    for _ in range(int(WAIT_S / 0.01)):
        if condition():
            return
        pause.wait(0.01)
    raise AssertionError("not reached in time")


def test_paused_stops_a_running_sync_and_nothing_is_written_after_the_cancel(
    store: JobStore,
) -> None:
    sync = SlowSync()
    runner = JobRunner(
        store,
        JobRegistry([CalendarSyncJob(sync)]),
        clock=FakeClock(NOW).now,
        tick_s=3600.0,
        pause_timeout_s=WAIT_S,
        jitter=lambda: 1.0,
    )
    runner.start()
    try:
        job = runner.submit("calendar.sync")
        runner.tick()
        assert sync.started.wait(WAIT_S)
        with runner.paused():
            assert sync.cancel_seen.is_set()
            inside = store.get(job.id)
            assert inside is not None
            # existing semantics: the stopped job goes back to pending without using an attempt
            assert (inside.status, inside.attempts) == (JobStatus.PENDING, 0)
        assert sync.written == ["first"]
    finally:
        runner.stop()
    assert sync.written == ["first"]


def test_a_sync_the_timeout_stopped_is_not_a_success() -> None:
    class Quick(CalendarSyncJob):
        settings = replace(CalendarSyncJob.settings, timeout_s=0.05)

    class Hangs(FakeSync):
        def sync_all(self, cancelled: threading.Event | None = None) -> SyncReport:
            assert cancelled is not None and cancelled.wait(WAIT_S)
            return SyncReport(0, 0, False)

    assert Quick(Hangs()).execute(context()) == Outcome("retry", "The job took too long.")
