"""The job runner against a real database, a fake clock and executors that run when told to."""

import threading
from collections.abc import Callable, Iterator
from concurrent.futures import Executor
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any, ClassVar
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import delete

from scribe.core.ports import CredentialsRejected, VendorUnreachable
from scribe.jobs.base import JobCancelled, JobContext, JobKind, JobSettings
from scribe.jobs.records import JobRecord, JobStatus
from scribe.jobs.registry import JobRegistry
from scribe.jobs.runner import JobFinished, JobNotFound, JobRunner, UnknownJobKind
from scribe.storage.database import Database
from scribe.storage.jobs import JobStore
from scribe.storage.models import ScheduleRow
from tests.jobs.clock import FakeClock
from tests.jobs.executors import InlineExecutor, ManualExecutor
from tests.jobs.fake_kind import FakeKind
from tests.storage.helpers import opened

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
LONDON = ZoneInfo("Europe/London")


class Recorder(FakeKind):
    """Remembers which jobs ran, in order."""

    def __init__(self, order: list[int], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.order = order

    def run(self, ctx: JobContext) -> None:
        self.order.append(ctx.job_id)
        super().run(ctx)


class IgnoresCancel(JobKind):
    settings: ClassVar[JobSettings] = JobSettings(id="stubborn", name="Stubborn")

    def run(self, ctx: JobContext) -> None:
        return None


class WaitsForCancel(JobKind):
    """Stops only once asked; never blocks, so it suits the manual executor."""

    settings: ClassVar[JobSettings] = JobSettings(id="polite", name="Polite")

    def run(self, ctx: JobContext) -> None:
        if ctx.cancelled.is_set():
            raise JobCancelled


@dataclass
class Rig:
    store: JobStore
    clock: FakeClock
    changes: list[JobRecord]

    def runner(
        self,
        kinds: list[JobKind],
        executor: Executor | None = None,
        jitter: Callable[[], float] = lambda: 1.0,
    ) -> JobRunner:
        return JobRunner(
            self.store,
            JobRegistry(kinds),
            clock=self.clock.now,
            on_change=self.changes.append,
            executor=executor if executor is not None else InlineExecutor(),
            tick_s=3600.0,
            jitter=jitter,
        )


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = opened(tmp_path)
    yield database
    database.close()


@pytest.fixture
def rig(db: Database) -> Rig:
    return Rig(JobStore(db), FakeClock(NOW), [])


def status(rig: Rig, job: JobRecord) -> JobStatus:
    current = rig.store.get(job.id)
    assert current is not None
    return current.status


def test_submit_runs_at_due_time_not_before(rig: Rig) -> None:
    kind = FakeKind()
    runner = rig.runner([kind])
    job = runner.submit("fake", {"n": 1}, run_at=NOW + timedelta(minutes=5))
    assert job.status is JobStatus.PENDING and job.payload == {"n": 1}
    rig.clock.advance(timedelta(minutes=4, seconds=59))
    runner.tick()
    assert kind.runs == 0
    rig.clock.advance(timedelta(seconds=1))
    runner.tick()
    assert kind.runs == 1
    assert status(rig, job) is JobStatus.SUCCEEDED


def test_submit_without_time_is_due_now(rig: Rig) -> None:
    runner = rig.runner([FakeKind()])
    job = runner.submit("fake")
    assert job.run_at == NOW and job.payload == {}


def test_submit_unknown_kind_raises(rig: Rig) -> None:
    runner = rig.runner([FakeKind()])
    with pytest.raises(UnknownJobKind):
        runner.submit("nope")


def test_retry_with_backoff_then_failed_at_max_attempts(rig: Rig) -> None:
    kind = FakeKind(raises=VendorUnreachable("No answer."))
    runner = rig.runner([kind])
    job = runner.submit("fake")
    runner.tick()
    first = rig.store.get(job.id)
    assert first is not None
    assert (first.status, first.attempts, first.last_error) == (JobStatus.PENDING, 1, "No answer.")
    assert first.run_at == NOW + timedelta(seconds=60)

    rig.clock.advance(timedelta(seconds=60))
    runner.tick()
    second = rig.store.get(job.id)
    assert second is not None
    assert (second.status, second.attempts) == (JobStatus.PENDING, 2)
    assert second.run_at - first.run_at == timedelta(seconds=120)

    rig.clock.advance(timedelta(seconds=119))
    runner.tick()
    assert kind.runs == 2
    rig.clock.advance(timedelta(seconds=1))
    runner.tick()
    third = rig.store.get(job.id)
    assert third is not None
    assert (third.status, third.attempts, third.last_error) == (JobStatus.FAILED, 3, "No answer.")
    rig.clock.advance(timedelta(days=1))
    runner.tick()
    assert kind.runs == 3


def test_credentials_rejected_fails_after_one_attempt(rig: Rig) -> None:
    kind = FakeKind(raises=CredentialsRejected("The key was rejected."))
    runner = rig.runner([kind])
    job = runner.submit("fake")
    runner.tick()
    rig.clock.advance(timedelta(days=1))
    runner.tick()
    done = rig.store.get(job.id)
    assert done is not None
    assert (done.status, done.attempts, done.last_error) == (
        JobStatus.FAILED,
        1,
        "The key was rejected.",
    )
    assert kind.runs == 1


def test_concurrency_limit_per_kind(rig: Rig) -> None:
    order: list[int] = []
    executor = ManualExecutor()
    runner = rig.runner([Recorder(order)], executor)
    later = runner.submit("fake", run_at=NOW - timedelta(minutes=1))
    earlier = runner.submit("fake", run_at=NOW - timedelta(minutes=2))

    runner.tick()
    assert (status(rig, earlier), status(rig, later)) == (JobStatus.RUNNING, JobStatus.PENDING)
    runner.tick()
    assert status(rig, later) is JobStatus.PENDING
    assert len(executor.queued) == 1

    executor.run_all()
    assert status(rig, earlier) is JobStatus.SUCCEEDED
    runner.tick()
    assert status(rig, later) is JobStatus.RUNNING
    executor.run_all()
    assert order == [earlier.id, later.id]


def test_recover_interrupted_on_start(rig: Rig) -> None:
    kind = FakeKind()
    added = rig.store.add_job("fake", {}, NOW, NOW)
    assert added is not None
    (claimed,) = rig.store.claim_due(NOW, {"fake": 1})
    assert (claimed.status, claimed.attempts) == (JobStatus.RUNNING, 1)

    runner = rig.runner([kind])
    runner.start()
    try:
        recovered = rig.store.get(added.id)
        assert recovered is not None
        assert (recovered.status, recovered.attempts) == (JobStatus.PENDING, 0)
        runner.tick()
    finally:
        runner.stop()
    done = rig.store.get(added.id)
    assert done is not None
    assert (done.status, done.attempts) == (JobStatus.SUCCEEDED, 1)
    assert kind.runs == 1


def schedulers() -> int:
    return sum(thread.name == "job-scheduler" for thread in threading.enumerate())


def test_start_is_idempotent(db: Database) -> None:
    rig = Rig(JobStore(db), FakeClock(NOW), [])
    runner = JobRunner(rig.store, JobRegistry([FakeKind()]), clock=rig.clock.now, tick_s=3600.0)
    before = schedulers()
    runner.start()
    try:
        executor = runner._executor  # pyright: ignore[reportPrivateUsage]
        runner.start()
        assert schedulers() == before + 1
        assert runner._executor is executor  # pyright: ignore[reportPrivateUsage]
    finally:
        runner.stop()
    assert schedulers() == before


def scheduled_jobs(rig: Rig) -> list[JobRecord]:
    return sorted(
        (j for j in rig.store.list(limit=1000) if j.schedule_id is not None),
        key=lambda j: j.run_at,
    )


def test_every_n_minutes_next_slot(rig: Rig) -> None:
    runner = rig.runner([FakeKind()])
    runner.schedule_every("fake", "poll", minutes=30)
    runner.tick()
    assert [j.run_at for j in scheduled_jobs(rig)] == [NOW]

    rig.clock.advance(timedelta(minutes=29))
    runner.tick()
    assert len(scheduled_jobs(rig)) == 1
    rig.clock.advance(timedelta(minutes=2))  # a late tick keeps the rhythm
    runner.tick()
    assert [j.run_at for j in scheduled_jobs(rig)] == [NOW, NOW + timedelta(minutes=30)]
    (schedule,) = rig.store.list_schedules()
    assert schedule.next_run_at == NOW + timedelta(minutes=60)
    assert all(j.status is JobStatus.SUCCEEDED for j in scheduled_jobs(rig))


def test_declaring_again_keeps_the_rhythm(rig: Rig) -> None:
    runner = rig.runner([FakeKind()])
    runner.schedule_every("fake", "poll", minutes=30)
    runner.tick()
    rig.clock.advance(timedelta(minutes=10))
    again = rig.runner([FakeKind()])  # as at the next app start
    again.schedule_every("fake", "poll", minutes=30)
    (schedule,) = rig.store.list_schedules()
    assert schedule.next_run_at == NOW + timedelta(minutes=30)
    again.schedule_every("fake", "poll", minutes=60)  # new timing starts now
    (schedule,) = rig.store.list_schedules()
    assert schedule.next_run_at == NOW + timedelta(minutes=10)


def test_daily_at_runs_once_a_day_in_zone(rig: Rig) -> None:
    # British Summer Time starts at 01:00 UTC on Sunday 29 March 2026.
    rig.clock.advance(datetime(2026, 3, 28, 10, 0, tzinfo=UTC) - NOW)
    runner = rig.runner([FakeKind()])
    runner.schedule_daily("fake", "morning", at=time(9, 0), zone=LONDON)
    for _ in range(4 * 24 * 2):  # every half hour for four days
        runner.tick()
        rig.clock.advance(timedelta(minutes=30))
    runs = [j.run_at for j in scheduled_jobs(rig)]
    assert runs == [
        datetime(2026, 3, 29, 8, 0, tzinfo=UTC),  # 09:00 BST
        datetime(2026, 3, 30, 8, 0, tzinfo=UTC),
        datetime(2026, 3, 31, 8, 0, tzinfo=UTC),
        datetime(2026, 4, 1, 8, 0, tzinfo=UTC),
    ]
    assert all(r.astimezone(LONDON).time() == time(9, 0) for r in runs)


def test_daily_at_before_dst_is_nine_gmt(rig: Rig) -> None:
    rig.clock.advance(datetime(2026, 3, 27, 10, 0, tzinfo=UTC) - NOW)
    runner = rig.runner([FakeKind()])
    runner.schedule_daily("fake", "morning", at=time(9, 0), zone=LONDON)
    (schedule,) = rig.store.list_schedules()
    assert schedule.next_run_at == datetime(2026, 3, 28, 9, 0, tzinfo=UTC)
    assert (schedule.daily_at, schedule.zone) == ("09:00", "Europe/London")


def test_missed_slots_run_once(rig: Rig) -> None:
    runner = rig.runner([FakeKind()])
    runner.schedule_every("fake", "poll", minutes=30)
    runner.schedule_daily("fake", "morning", at=time(9, 0), zone=LONDON)
    runner.tick()
    rig.clock.advance(timedelta(days=3, minutes=10))  # app closed, or the clock jumped ahead
    runner.tick()
    runner.tick()
    jobs = scheduled_jobs(rig)
    poll, morning = sorted(rig.store.list_schedules(), key=lambda s: s.key != "poll")
    assert len([j for j in jobs if j.schedule_id == poll.id]) == 2
    assert len([j for j in jobs if j.schedule_id == morning.id]) == 1
    # the next run follows the normal rhythm
    assert poll.next_run_at == NOW + timedelta(days=3, minutes=30)
    assert morning.next_run_at == datetime(2026, 12, 18, 9, 0, tzinfo=UTC)


def test_clock_moved_back_does_not_stall_schedule(rig: Rig) -> None:
    runner = rig.runner([FakeKind()])
    runner.schedule_every("fake", "poll", minutes=30)
    runner.schedule_daily("fake", "morning", at=time(9, 0), zone=LONDON)
    runner.tick()
    rig.clock.advance(timedelta(days=-2))
    runner.tick()
    poll, morning = sorted(rig.store.list_schedules(), key=lambda s: s.key != "poll")
    back = NOW - timedelta(days=2)
    assert poll.next_run_at == back + timedelta(minutes=30)
    assert morning.next_run_at == datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
    rig.clock.advance(timedelta(minutes=30))
    runner.tick()
    assert back + timedelta(minutes=30) in [j.run_at for j in scheduled_jobs(rig)]


def test_disable_and_enable_schedule(rig: Rig) -> None:
    runner = rig.runner([FakeKind()])
    runner.schedule_every("fake", "poll", minutes=30)
    runner.disable_schedule("fake", "poll")
    runner.tick()
    assert scheduled_jobs(rig) == []
    runner.enable_schedule("fake", "poll")
    runner.tick()
    assert len(scheduled_jobs(rig)) == 1


def test_declarations_are_reapplied_on_start(rig: Rig, db: Database) -> None:
    runner = rig.runner([FakeKind()])
    runner.schedule_every("fake", "poll", minutes=30)
    runner.disable_schedule("fake", "poll")
    with db.session() as session:  # as if the data had been replaced
        session.execute(delete(ScheduleRow))
    runner.start()
    runner.stop()
    (schedule,) = rig.store.list_schedules()
    assert (schedule.key, schedule.every_minutes, schedule.enabled) == ("poll", 30, False)


def test_schedule_unknown_kind_raises(rig: Rig) -> None:
    runner = rig.runner([FakeKind()])
    with pytest.raises(UnknownJobKind):
        runner.schedule_every("nope", "k", minutes=5)
    with pytest.raises(UnknownJobKind):
        runner.schedule_daily("nope", "k", at=time(9), zone=LONDON)


def test_cancel_pending_never_runs(rig: Rig) -> None:
    kind = FakeKind()
    runner = rig.runner([kind])
    job = runner.submit("fake")
    cancelled = runner.cancel(job.id)
    assert cancelled.status is JobStatus.CANCELLED
    runner.tick()
    assert kind.runs == 0
    assert status(rig, job) is JobStatus.CANCELLED


def test_cancel_running_sets_event_and_ends_cancelled(rig: Rig) -> None:
    executor = ManualExecutor()
    runner = rig.runner([WaitsForCancel()], executor)
    job = runner.submit("polite")
    runner.tick()
    assert runner.cancel(job.id).status is JobStatus.RUNNING
    executor.run_all()
    done = rig.store.get(job.id)
    assert done is not None
    assert (done.status, done.finished_at) == (JobStatus.CANCELLED, NOW)


class AbortedByCancel(JobKind):
    """Its call to a vendor fails because the cancel aborted it."""

    settings: ClassVar[JobSettings] = JobSettings(id="aborted", name="Aborted")

    def run(self, ctx: JobContext) -> None:
        if ctx.cancelled.is_set():
            raise VendorUnreachable("The connection was closed.")


def test_cancel_running_job_that_ends_with_a_retry_is_cancelled(rig: Rig) -> None:
    executor = ManualExecutor()
    runner = rig.runner([AbortedByCancel()], executor)
    job = runner.submit("aborted")
    runner.tick()
    runner.cancel(job.id)
    executor.run_all()
    done = rig.store.get(job.id)
    assert done is not None
    assert (done.status, done.attempts) == (JobStatus.CANCELLED, 1)
    rig.clock.advance(timedelta(days=1))
    runner.tick()
    assert executor.queued == []


def test_cancel_running_job_that_finishes_anyway_is_succeeded(rig: Rig) -> None:
    executor = ManualExecutor()
    runner = rig.runner([IgnoresCancel()], executor)
    job = runner.submit("stubborn")
    runner.tick()
    runner.cancel(job.id)
    executor.run_all()
    assert status(rig, job) is JobStatus.SUCCEEDED


def test_cancel_finished_raises_job_finished(rig: Rig) -> None:
    runner = rig.runner([FakeKind()])
    job = runner.submit("fake")
    runner.tick()
    with pytest.raises(JobFinished):
        runner.cancel(job.id)
    assert status(rig, job) is JobStatus.SUCCEEDED


def test_cancel_unknown_raises_job_not_found(rig: Rig) -> None:
    runner = rig.runner([FakeKind()])
    with pytest.raises(JobNotFound):
        runner.cancel(12345)


def test_unknown_kind_job_fails_without_blocking_others(rig: Rig) -> None:
    kind = FakeKind()
    gone = rig.store.add_job("gone", {}, NOW, NOW)
    other = rig.store.add_job("fake", {}, NOW, NOW)
    assert gone is not None and other is not None
    rig.store.upsert_schedule("gone", "old", NOW, every_minutes=5, next_run_at=NOW)
    runner = rig.runner([kind])
    runner.start()
    try:
        runner.tick()
    finally:
        runner.stop()
    failed = rig.store.get(gone.id)
    assert failed is not None
    assert failed.status is JobStatus.FAILED
    assert (
        failed.last_error == "This kind of job is no longer available in this version of the app."
    )
    assert status(rig, other) is JobStatus.SUCCEEDED
    (from_schedule,) = scheduled_jobs(rig)
    assert (from_schedule.kind, from_schedule.status) == ("gone", JobStatus.FAILED)
    assert from_schedule.last_error == failed.last_error


def test_on_change_called_for_each_status_write(rig: Rig) -> None:
    runner = rig.runner([FakeKind(raises=VendorUnreachable("No answer."))])
    job = runner.submit("fake")
    runner.tick()
    other = runner.submit("fake", run_at=NOW + timedelta(days=1))
    runner.cancel(other.id)
    seen = [(r.id, r.status) for r in rig.changes]
    assert seen == [
        (job.id, JobStatus.PENDING),  # added
        (job.id, JobStatus.RUNNING),  # claimed
        (job.id, JobStatus.PENDING),  # requeued for a retry
        (other.id, JobStatus.PENDING),  # added
        (other.id, JobStatus.CANCELLED),
    ]


def test_on_change_errors_do_not_stop_the_runner(rig: Rig) -> None:
    def broken(record: JobRecord) -> None:
        raise RuntimeError("listener broke")

    kind = FakeKind()
    runner = JobRunner(
        rig.store,
        JobRegistry([kind]),
        clock=rig.clock.now,
        on_change=broken,
        executor=InlineExecutor(),
    )
    job = runner.submit("fake")
    runner.tick()
    assert status(rig, job) is JobStatus.SUCCEEDED


def test_tick_idles_when_data_unavailable(rig: Rig, db: Database) -> None:
    runner = rig.runner([FakeKind()])
    db.close()
    runner.tick()
    runner.tick()


def test_stop_returns_running_jobs_to_pending_without_an_attempt(rig: Rig) -> None:
    release = threading.Event()
    kind = FakeKind(block=release)
    runner = JobRunner(
        rig.store, JobRegistry([kind]), clock=rig.clock.now, tick_s=3600.0, jitter=lambda: 1.0
    )
    runner.start()
    job = runner.submit("fake")
    runner.tick()
    runner.stop()
    stopped = rig.store.get(job.id)
    assert stopped is not None
    assert (stopped.status, stopped.attempts) == (JobStatus.PENDING, 0)


class WhereAmI(JobKind):
    settings: ClassVar[JobSettings] = JobSettings(id="where", name="Where")

    def __init__(self) -> None:
        self.thread: threading.Thread | None = None
        self.done = threading.Event()

    def run(self, ctx: JobContext) -> None:
        self.thread = threading.current_thread()
        self.done.set()


def test_jobs_run_off_the_calling_thread(rig: Rig) -> None:
    kind = WhereAmI()
    runner = JobRunner(rig.store, JobRegistry([kind]), clock=rig.clock.now, tick_s=3600.0)
    runner.start()
    try:
        runner.submit("where")
        runner.tick()
        assert kind.done.wait(5.0)
    finally:
        runner.stop()
    assert kind.thread is not None
    assert kind.thread is not threading.current_thread()
