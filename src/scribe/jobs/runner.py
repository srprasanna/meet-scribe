"""Runs stored jobs on worker threads, never on the HTTP event loop (design D3).

A scheduler thread calls `tick` every `tick_s` seconds. Each pass turns due schedules into jobs
(one job per due schedule, however many slots were missed), then claims due pending jobs per kind
up to the kind's concurrency limit, in one transaction, and hands them to the executor. What a run
means for the stored job is decided here from the kind's `Outcome`.

Jobs that were running when the app stopped run again after the next start, without using an
attempt, so the work of every kind must be safe to repeat. The same holds for jobs stopped while
the data is deleted or replaced (`paused`, design D4).
"""

import logging
import random
import threading
from collections.abc import Callable, Generator, Mapping
from concurrent.futures import Executor, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from time import monotonic
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from scribe.core.ports import DataUnavailable
from scribe.jobs.base import JobContext, JobKind, Outcome
from scribe.jobs.records import JobRecord, JobStatus, ScheduleRecord
from scribe.jobs.registry import JobRegistry
from scribe.storage.jobs import JobStore

_log = logging.getLogger(__name__)

_FINISHED = frozenset({JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED})
_STOP_WAIT_S = 5.0
_BUSY = "A background task is still running. Try again in a moment."


def utc_now() -> datetime:
    return datetime.now(UTC)


def _ignore(record: JobRecord) -> None:
    return None


class UnknownJobKind(LookupError):
    """This version of the app has no job kind by that id."""


class JobNotFound(LookupError):
    """There is no job with that id."""


class JobFinished(Exception):
    """The job has already finished, so it cannot be cancelled."""


class JobsBusy(Exception):
    """A running job did not stop in time, so the data must not be deleted or replaced yet. The
    message is safe to show.
    """


@dataclass(frozen=True)
class _Every:
    minutes: int


@dataclass(frozen=True)
class _Daily:
    at: str
    """Local time "HH:MM"."""
    zone: str
    """IANA name."""


type _Timing = _Every | _Daily


def _next_daily(timing: _Daily, now: datetime) -> datetime:
    """The first `timing.at` in its zone strictly after `now`, in UTC. Uses the zone's rules for
    each day, so it stays at the same local time across daylight saving changes.
    """
    zone = ZoneInfo(timing.zone)
    at = time.fromisoformat(timing.at)
    day = now.astimezone(zone).date()
    for offset in range(3):
        slot = datetime.combine(day + timedelta(days=offset), at, tzinfo=zone).astimezone(UTC)
        if slot > now:
            return slot
    raise AssertionError("a daily slot is always within three local days")


def _ceiling(timing: _Timing, now: datetime) -> datetime:
    """The latest `next_run_at` that is not more than one interval ahead of `now`."""
    match timing:
        case _Every(minutes):
            return now + timedelta(minutes=minutes)
        case _Daily():
            return _next_daily(timing, now)


def _next_slot(timing: _Timing, due: datetime, now: datetime) -> datetime:
    """The next slot strictly after `now`, keeping the rhythm of `due`, skipping missed slots."""
    match timing:
        case _Every(minutes):
            step = timedelta(minutes=minutes)
            return due + ((now - due) // step + 1) * step
        case _Daily():
            return _next_daily(timing, now)


def _first_slot(timing: _Timing, now: datetime) -> datetime:
    match timing:
        case _Every():
            return now
        case _Daily():
            return _next_daily(timing, now)


def _timing_of(schedule: ScheduleRecord) -> _Timing | None:
    if schedule.every_minutes is not None and schedule.every_minutes >= 1:
        return _Every(schedule.every_minutes)
    if schedule.daily_at is not None and schedule.zone is not None:
        try:
            ZoneInfo(schedule.zone)
            time.fromisoformat(schedule.daily_at)
        except ZoneInfoNotFoundError, ValueError:
            return None
        return _Daily(schedule.daily_at, schedule.zone)
    return None


def _columns(timing: _Timing) -> dict[str, Any]:
    match timing:
        case _Every(minutes):
            return {"every_minutes": minutes, "daily_at": None, "zone": None}
        case _Daily(at, zone):
            return {"every_minutes": None, "daily_at": at, "zone": zone}


class JobRunner:
    """Schedules, claims, runs, retries and cancels jobs.

    State shared between threads (`_running`, `_settling`, `_cancel_asked`, `_asked_to_stop`,
    `_interrupting`, `_pauses`) is guarded by `_lock`; `_idle` is notified whenever a job leaves
    `_running` or starts settling. Passes over the store (`tick`, applying schedule declarations)
    are serialised by `_pass_lock`.
    """

    def __init__(
        self,
        store: JobStore,
        registry: JobRegistry,
        clock: Callable[[], datetime] = utc_now,
        on_change: Callable[[JobRecord], None] = _ignore,
        executor: Executor | None = None,
        tick_s: float = 1.0,
        pause_timeout_s: float = 30.0,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        self._store = store
        self._registry = registry
        self._clock = clock
        self._on_change = on_change
        self._executor = executor
        self._owns_executor = False
        self._tick_s = tick_s
        self._pause_timeout_s = pause_timeout_s
        self._jitter = jitter

        self._lock = threading.Lock()
        self._idle = threading.Condition(self._lock)
        self._running: dict[int, JobContext] = {}
        self._settling: set[int] = set()
        """Running jobs whose work has ended, while their result is stored."""
        self._cancel_asked: set[int] = set()
        """Running jobs the user cancelled."""
        self._asked_to_stop: set[int] = set()
        """Running jobs the runner asked to stop for a pause."""
        self._interrupting = False
        """Set while stopping. A run the runner asked to stop (here or for a pause) that ends
        cancelled, or wanting a retry, goes back to pending without using an attempt, unless the
        user cancelled it."""
        self._pauses = 0
        """How many `paused` blocks are open; nothing is claimed while any is."""

        self._pass_lock = threading.RLock()
        self._declared: dict[tuple[str, str], _Timing] = {}
        self._enabled: dict[tuple[str, str], bool] = {}
        self._needs_recovery = True
        self._declarations_pending = True
        self._unavailable_logged = False

        self._started = False
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None

    # Lifecycle

    def start(self) -> None:
        """Recovers interrupted jobs, fails jobs of unknown kinds, applies the declared schedules
        and starts the scheduler thread. Calling it again does nothing.
        """
        with self._lock:
            if self._started:
                return
            self._started = True
        if self._executor is None:
            workers = sum(self._registry.limits().values()) + 1
            self._executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="job")
            self._owns_executor = True
        with self._pass_lock:
            self._declarations_pending = True
            try:
                self._prepare(self._clock())
            except DataUnavailable:
                self._note_unavailable()
        self._thread = threading.Thread(target=self._loop, name="job-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stops the scheduler, asks running jobs to stop and waits up to 5 s for them. Jobs that
        stop because of this go back to pending and run again after the next start.
        """
        with self._lock:
            if not self._started or self._stopping.is_set():
                return
            self._interrupting = True
            for ctx in self._running.values():
                ctx.cancelled.set()
        self._stopping.set()
        deadline = monotonic() + _STOP_WAIT_S
        if self._thread is not None:
            self._thread.join(timeout=_STOP_WAIT_S)
        if self._owns_executor and self._executor is not None:
            self._executor.shutdown(wait=False)
        with self._idle:
            self._idle.wait_for(lambda: not self._running, timeout=max(deadline - monotonic(), 0.0))

    @contextmanager
    def paused(self) -> Generator[None]:
        """Keeps jobs from running while the stored data is deleted or replaced.

        Stops claiming, asks every running job to stop and waits up to `pause_timeout_s` for their
        work to end; they go back to pending without using an attempt. If one does not stop in
        time, claiming goes on and `JobsBusy` is raised before the block runs. Waiting for the
        database is not counted: a scheduler pass under way, and storing the result of work that
        has ended, are waited for however long they take, as they only wait for the database's
        lock (held, for example, by a backup) and then end. When the block ends, the data may
        be new: every remembered schedule is written to it again, and jobs it holds as running are
        made pending, before claiming goes on.

        Holds no lock during the block (a count, and a wait on `_idle`). Lock order, everywhere:
        `ProviderService.paused`, `CalendarAccountService.paused`, this, `Onboarding.paused`,
        `FileStore.paused`, `Database.locked`. A calendar sync that records an account state
        while the calendar accounts are paused has it dropped at once, so it still stops in
        time; only one that began waiting for their gate just before the pause can be kept
        until this times out, and the data operation is then refused, never deadlocked. It
        comes before `Onboarding.paused` because a job can be inside
        `Onboarding.changing()`, which must be left to end before onboarding is paused; delete-all
        enters it before removing the credentials, so that a refusal leaves everything in place.
        The caller holds `ProviderService`'s lock for the whole pause, so a job kind must not
        call a `ProviderService` method that takes it (`test`, `save`, `remove`) without first
        checking `ctx.cancelled`: it would wait until the pause times out and is refused.
        """
        with self._lock:
            self._pauses += 1
            for job_id, ctx in self._running.items():
                self._asked_to_stop.add(job_id)
                ctx.cancelled.set()
        stopped = False
        try:
            # A pass under way may still hand out what it claimed; later ones see the count.
            # Not timed: it can only be waiting for the database.
            with self._pass_lock:
                pass
            with self._idle:
                # Only work still under way counts against the time allowed.
                if self._idle.wait_for(
                    lambda: self._running.keys() <= self._settling,
                    timeout=self._pause_timeout_s,
                ):
                    self._idle.wait_for(lambda: not self._running)
                    stopped = True
        finally:
            if not stopped:
                with self._lock:
                    self._pauses -= 1
        if not stopped:
            _log.info("jobs: a running job did not stop in time for a data operation")
            raise JobsBusy(_BUSY)
        try:
            yield
        finally:
            self._resume()

    def _resume(self) -> None:
        with self._lock:
            self._pauses -= 1
            if self._pauses:
                return
        with self._pass_lock:
            self._needs_recovery = True
            self._declarations_pending = True
            if self._stopping.is_set():
                return
            try:
                self._prepare(self._clock())
            except DataUnavailable:
                self._note_unavailable()

    def _loop(self) -> None:
        while not self._stopping.wait(self._tick_s):
            try:
                self.tick()
            except Exception:
                _log.warning("a pass of the job scheduler failed", exc_info=True)

    # Passes

    def tick(self) -> None:
        """One pass: materialise due schedules, claim due jobs, hand them to the executor."""
        with self._pass_lock:
            with self._lock:
                paused = self._pauses > 0
            if paused or self._stopping.is_set():
                return
            now = self._clock()
            try:
                self._prepare(now)
                self._materialise(now)
                claimed = self._store.claim_due(now, self._registry.limits())
            except DataUnavailable:
                self._note_unavailable()
                return
            self._unavailable_logged = False
            for job in claimed:
                self._changed(job)
                self._dispatch(job)

    def _prepare(self, now: datetime) -> None:
        if self._needs_recovery:
            recovered = self._store.recover_interrupted(now)
            failed = self._store.fail_unknown_kinds(self._registry.ids(), now)
            self._needs_recovery = False
            if recovered or failed:
                _log.info(
                    "jobs: %s interrupted to run again, %s of unknown kinds failed",
                    recovered,
                    failed,
                )
        if self._declarations_pending:
            self._apply_declarations(now)
            self._declarations_pending = False

    def _note_unavailable(self) -> None:
        if not self._unavailable_logged:
            _log.debug("jobs wait: the app's data cannot be used")
            self._unavailable_logged = True

    def _materialise(self, now: datetime) -> None:
        known = self._registry.ids()
        for schedule in self._store.list_schedules():
            if not schedule.enabled:
                continue
            timing = _timing_of(schedule)
            if timing is None:
                _log.debug("schedule %s has no usable timing", schedule.id)
                continue
            ceiling = _ceiling(timing, now)
            if schedule.next_run_at > ceiling:  # the clock moved back
                self._store.set_next_run(schedule.id, ceiling)
                continue
            if schedule.next_run_at > now:
                continue
            job = self._store.add_job(
                schedule.kind, {}, schedule.next_run_at, now, schedule_id=schedule.id
            )
            self._store.set_next_run(schedule.id, _next_slot(timing, schedule.next_run_at, now))
            if job is None:
                continue
            if schedule.kind not in known:
                self._store.fail_unknown_kinds(known, now)
                job = self._store.get(job.id) or job
            self._changed(job)

    def _dispatch(self, job: JobRecord) -> None:
        kind = self._registry.get(job.kind)
        if kind is None:  # claim_due only claims kinds in the registry
            return
        ctx = JobContext(job.id, job.payload, job.attempts, threading.Event())
        with self._lock:
            self._running[job.id] = ctx
            if self._pauses:
                self._asked_to_stop.add(job.id)
            if self._interrupting or self._pauses or job.id in self._cancel_asked:
                ctx.cancelled.set()
        executor = self._executor
        if executor is None:
            self._settle(job, kind, ctx, Outcome("interrupted"))
            raise RuntimeError("start the job runner, or give it an executor, before a tick")
        try:
            executor.submit(self._work, job, kind, ctx)
        except RuntimeError:  # the executor has been shut down
            self._settle(job, kind, ctx, Outcome("interrupted"))

    def _work(self, job: JobRecord, kind: JobKind, ctx: JobContext) -> None:
        _log.debug("job %s (%s) attempt %s started", job.id, job.kind, job.attempts)
        self._settle(job, kind, ctx, kind.execute(ctx))

    def _settle(self, job: JobRecord, kind: JobKind, ctx: JobContext, outcome: Outcome) -> None:
        with self._lock:
            self._settling.add(job.id)
            self._idle.notify_all()
            user_cancelled = job.id in self._cancel_asked
            stopped = self._interrupting or job.id in self._asked_to_stop
        # Asked to stop, a job may end with a retry: its call to a vendor was cut short.
        if user_cancelled and outcome.kind == "retry":
            outcome = Outcome("cancelled")
        elif stopped and not user_cancelled and outcome.kind in ("cancelled", "retry"):
            outcome = Outcome("interrupted")
        record: JobRecord | None = None
        try:
            record = self._write_outcome(job, kind, outcome, self._clock())
        except DataUnavailable, LookupError:
            # Still `running` in the store: it runs again after the next start.
            _log.debug("job %s (%s): its result could not be stored", job.id, job.kind)
        finally:
            with self._lock:
                self._running.pop(job.id, None)
                self._cancel_asked.discard(job.id)
                self._asked_to_stop.discard(job.id)
                self._settling.discard(job.id)
                self._idle.notify_all()
        if record is not None:
            self._changed(record)

    def _write_outcome(
        self, job: JobRecord, kind: JobKind, outcome: Outcome, now: datetime
    ) -> JobRecord:
        store = self._store
        match outcome.kind:
            case "succeeded":
                _log.debug("job %s (%s) attempt %s succeeded", job.id, job.kind, job.attempts)
                return store.finish(job.id, JobStatus.SUCCEEDED, None, now)
            case "cancelled":
                _log.debug("job %s (%s) attempt %s cancelled", job.id, job.kind, job.attempts)
                return store.finish(job.id, JobStatus.CANCELLED, None, now)
            case "interrupted":
                return store.requeue(job.id, now, job.last_error, now, count_attempt=False)
            case "failed":
                _log.info("job %s (%s) failed at attempt %s", job.id, job.kind, job.attempts)
                return store.finish(job.id, JobStatus.FAILED, outcome.error, now)
            case "retry":
                if job.attempts >= kind.settings.max_attempts:
                    _log.info("job %s (%s) failed at attempt %s", job.id, job.kind, job.attempts)
                    return store.finish(job.id, JobStatus.FAILED, outcome.error, now)
                delay = kind.retry_delay(job.attempts, self._jitter)
                _log.debug("job %s (%s) attempt %s will be retried", job.id, job.kind, job.attempts)
                return store.requeue(job.id, now + delay, outcome.error, now, count_attempt=True)

    def _changed(self, record: JobRecord) -> None:
        try:
            self._on_change(record)
        except Exception:
            _log.debug("a job change listener failed", exc_info=True)

    # One-off jobs

    def submit(
        self,
        kind: str,
        payload: Mapping[str, Any] | None = None,
        run_at: datetime | None = None,
    ) -> JobRecord:
        """Adds a pending job, due at `run_at` (now when None)."""
        if self._registry.get(kind) is None:
            raise UnknownJobKind(f"There is no job kind {kind!r}.")
        now = self._clock()
        job = self._store.add_job(kind, payload or {}, run_at or now, now)
        if job is None:  # only a schedule's job can already exist
            raise AssertionError("a job without a schedule is always added")
        self._changed(job)
        return job

    def cancel(self, job_id: int) -> JobRecord:
        """A pending job is cancelled at once. A running one is asked to stop and is returned as
        it is now; it becomes cancelled when it stops, or keeps its result if it finishes anyway.
        """
        job = self._store.get(job_id)
        if job is None:
            raise JobNotFound(f"There is no job {job_id}.")
        if job.status is JobStatus.PENDING:
            if self._store.cancel_pending(job_id, self._clock()):
                cancelled = self._store.get(job_id)
                if cancelled is None:
                    raise JobNotFound(f"There is no job {job_id}.")
                self._changed(cancelled)
                return cancelled
            job = self._store.get(job_id)  # claimed meanwhile
            if job is None:
                raise JobNotFound(f"There is no job {job_id}.")
        if job.status in _FINISHED:
            raise JobFinished("The job has already finished.")
        with self._lock:
            self._cancel_asked.add(job_id)
            ctx = self._running.get(job_id)
            if ctx is not None:
                ctx.cancelled.set()
        return job

    # Recurring jobs

    def schedule_every(self, kind: str, key: str, minutes: int) -> None:
        """A run every `minutes`, the first one now. Declaring the same timing again keeps the
        stored rhythm; a new timing starts over.
        """
        if minutes < 1:
            raise ValueError("a schedule runs at most once a minute")
        self._declare(kind, key, _Every(minutes))

    def schedule_daily(self, kind: str, key: str, at: time, zone: ZoneInfo) -> None:
        """A run each day at `at`, local time in `zone`."""
        if at.tzinfo is not None or at.second or at.microsecond:
            raise ValueError("the time of day is a local hour and minute")
        self._declare(kind, key, _Daily(f"{at.hour:02d}:{at.minute:02d}", zone.key))

    def disable_schedule(self, kind: str, key: str) -> None:
        self._set_enabled(kind, key, False)

    def enable_schedule(self, kind: str, key: str) -> None:
        self._set_enabled(kind, key, True)

    def make_due(self, kind: str, key: str) -> None:
        """Brings a declared schedule's next run forward to now, if it is later. A schedule that is
        already due is left as it is, so it runs once. Nothing else about the rhythm changes.
        """
        with self._pass_lock:
            now = self._clock()
            try:
                for schedule in self._store.list_schedules():
                    if (schedule.kind, schedule.key) == (kind, key) and schedule.next_run_at > now:
                        self._store.set_next_run(schedule.id, now)
            except DataUnavailable:
                self._note_unavailable()

    def _declare(self, kind: str, key: str, timing: _Timing) -> None:
        if self._registry.get(kind) is None:
            raise UnknownJobKind(f"There is no job kind {kind!r}.")
        with self._pass_lock:
            self._declared[kind, key] = timing
            self._reapply()

    def _set_enabled(self, kind: str, key: str, enabled: bool) -> None:
        with self._pass_lock:
            self._enabled[kind, key] = enabled
            self._reapply()

    def _reapply(self) -> None:
        """Hold `_pass_lock`. If the data cannot be used now, the next pass applies them."""
        self._declarations_pending = True
        try:
            self._apply_declarations(self._clock())
        except DataUnavailable:
            self._note_unavailable()
            return
        self._declarations_pending = False

    def _apply_declarations(self, now: datetime) -> None:
        """Writes every remembered declaration to the store; also after the data was replaced."""
        stored = {(s.kind, s.key): s for s in self._store.list_schedules()}
        for (kind, key), timing in self._declared.items():
            current = stored.get((kind, key))
            if current is not None and _timing_of(current) == timing:
                next_run_at = current.next_run_at
            else:
                next_run_at = _first_slot(timing, now)
            self._store.upsert_schedule(kind, key, now, **_columns(timing), next_run_at=next_run_at)
        for (kind, key), enabled in self._enabled.items():
            self._store.set_schedule_enabled(kind, key, enabled)
