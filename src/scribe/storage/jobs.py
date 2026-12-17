"""Stored jobs and their recurring schedules (design D1).

Every method raises `DataUnavailable` when the database cannot be used, as `Database.get` does.
Times are aware datetimes outside and UTC ISO 8601 text inside. Payloads and errors hold no
secrets, transcript text or paths, so they can be listed and logged by id.
"""

import json
from collections import Counter
from collections.abc import Collection, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, update

from scribe.jobs.records import JobRecord, JobStatus, ScheduleRecord
from scribe.storage.database import Database
from scribe.storage.models import JobRow, ScheduleRow

_FINISHED = (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED)
_UNKNOWN_KIND = "This kind of job is no longer available in this version of the app."


def _text(moment: datetime) -> str:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("times must be timezone-aware")
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


def _optional_text(moment: datetime | None) -> str | None:
    return None if moment is None else _text(moment)


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text)


def _optional_time(text: str | None) -> datetime | None:
    return None if text is None else _time(text)


def _job(row: JobRow) -> JobRecord:
    return JobRecord(
        id=row.id,
        kind=row.kind,
        payload=json.loads(row.payload),
        status=JobStatus(row.status),
        run_at=_time(row.run_at),
        attempts=row.attempts,
        last_error=row.last_error,
        schedule_id=row.schedule_id,
        created_at=_time(row.created_at),
        started_at=_optional_time(row.started_at),
        finished_at=_optional_time(row.finished_at),
        updated_at=_time(row.updated_at),
    )


def _schedule(row: ScheduleRow) -> ScheduleRecord:
    return ScheduleRecord(
        id=row.id,
        kind=row.kind,
        key=row.key,
        every_minutes=row.every_minutes,
        daily_at=row.daily_at,
        zone=row.zone,
        next_run_at=_time(row.next_run_at),
        enabled=row.enabled,
    )


class JobStore:
    """Jobs and schedules in the database, each method one short transaction."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def add_job(
        self,
        kind: str,
        payload: Mapping[str, Any],
        run_at: datetime,
        now: datetime,
        schedule_id: int | None = None,
    ) -> JobRecord | None:
        """The new job, or None when the schedule already has a job for `run_at`."""
        text = json.dumps(dict(payload), allow_nan=False)  # before the session: refuse early
        run, stamp = _text(run_at), _text(now)
        with self._db.session() as session:
            if schedule_id is not None:
                taken = session.scalar(
                    select(JobRow.id).where(JobRow.schedule_id == schedule_id, JobRow.run_at == run)
                )
                if taken is not None:
                    return None
            row = JobRow(
                kind=kind,
                payload=text,
                status=JobStatus.PENDING.value,
                run_at=run,
                attempts=0,
                schedule_id=schedule_id,
                created_at=stamp,
                updated_at=stamp,
            )
            session.add(row)
            session.flush()
            return _job(row)

    def get(self, job_id: int) -> JobRecord | None:
        with self._db.session() as session:
            row = session.get(JobRow, job_id)
            return None if row is None else _job(row)

    def list(
        self, kind: str | None = None, status: JobStatus | None = None, limit: int = 100
    ) -> list[JobRecord]:
        """Newest first."""
        query = select(JobRow).order_by(JobRow.id.desc()).limit(limit)
        if kind is not None:
            query = query.where(JobRow.kind == kind)
        if status is not None:
            query = query.where(JobRow.status == status.value)
        with self._db.session() as session:
            return [_job(row) for row in session.scalars(query)]

    def claim_due(self, now: datetime, limits: Mapping[str, int]) -> list[JobRecord]:
        """Starts the pending jobs that are due, oldest first, in one transaction.

        Per kind at most `limits[kind]` run at once, counting those already running. Kinds not in
        `limits` are not claimed.
        """
        stamp = _text(now)
        with self._db.session() as session:
            running: Counter[str] = Counter()
            for kind, count in session.execute(
                select(JobRow.kind, func.count())
                .where(JobRow.status == JobStatus.RUNNING.value)
                .group_by(JobRow.kind)
            ):
                running[kind] = count
            due = session.scalars(
                select(JobRow)
                .where(
                    JobRow.status == JobStatus.PENDING.value,
                    JobRow.run_at <= stamp,
                    JobRow.kind.in_(list(limits)),
                )
                .order_by(JobRow.run_at, JobRow.id)
            ).all()
            claimed: list[JobRow] = []
            for row in due:
                if running[row.kind] >= limits[row.kind]:
                    continue
                running[row.kind] += 1
                row.status = JobStatus.RUNNING.value
                row.attempts += 1
                row.started_at = stamp
                row.updated_at = stamp
                claimed.append(row)
            session.flush()
            return [_job(row) for row in claimed]

    def finish(self, job_id: int, status: JobStatus, error: str | None, now: datetime) -> JobRecord:
        stamp = _text(now)
        with self._db.session() as session:
            row = _existing(session.get(JobRow, job_id), job_id)
            row.status = status.value
            row.last_error = error
            row.finished_at = stamp
            row.updated_at = stamp
            session.flush()
            return _job(row)

    def requeue(
        self,
        job_id: int,
        run_at: datetime,
        error: str | None,
        now: datetime,
        count_attempt: bool,
    ) -> JobRecord:
        """Back to pending for `run_at`. With `count_attempt` False the attempt is given back."""
        with self._db.session() as session:
            row = _existing(session.get(JobRow, job_id), job_id)
            row.status = JobStatus.PENDING.value
            row.run_at = _text(run_at)
            row.last_error = error
            row.updated_at = _text(now)
            if not count_attempt:
                row.attempts = max(row.attempts - 1, 0)
            session.flush()
            return _job(row)

    def recover_interrupted(self, now: datetime) -> int:
        """Running jobs found at startup were cut off: pending again, the attempt given back."""
        with self._db.session() as session:
            result = session.execute(
                update(JobRow)
                .where(JobRow.status == JobStatus.RUNNING.value)
                .values(
                    status=JobStatus.PENDING.value,
                    attempts=func.max(JobRow.attempts - 1, 0),
                    updated_at=_text(now),
                )
                .returning(JobRow.id)
            )
            return len(result.all())

    def cancel_pending(self, job_id: int, now: datetime) -> bool:
        stamp = _text(now)
        with self._db.session() as session:
            result = session.execute(
                update(JobRow)
                .where(JobRow.id == job_id, JobRow.status == JobStatus.PENDING.value)
                .values(status=JobStatus.CANCELLED.value, finished_at=stamp, updated_at=stamp)
                .returning(JobRow.id)
            )
            return result.first() is not None

    def fail_unknown_kinds(self, known: Collection[str], now: datetime) -> int:
        """Fails pending jobs of kinds this version no longer has, with a plain message."""
        stamp = _text(now)
        with self._db.session() as session:
            result = session.execute(
                update(JobRow)
                .where(JobRow.status == JobStatus.PENDING.value, JobRow.kind.not_in(list(known)))
                .values(
                    status=JobStatus.FAILED.value,
                    last_error=_UNKNOWN_KIND,
                    finished_at=stamp,
                    updated_at=stamp,
                )
                .returning(JobRow.id)
            )
            return len(result.all())

    def upsert_schedule(
        self,
        kind: str,
        key: str,
        now: datetime,
        *,
        every_minutes: int | None = None,
        daily_at: str | None = None,
        zone: str | None = None,
        next_run_at: datetime,
    ) -> ScheduleRecord:
        """Creates the schedule, or changes its timing; `enabled` is kept as it was."""
        due = _text(next_run_at)
        _text(now)  # the clock must be aware, as elsewhere
        with self._db.session() as session:
            row = session.scalar(
                select(ScheduleRow).where(ScheduleRow.kind == kind, ScheduleRow.key == key)
            )
            if row is None:
                row = ScheduleRow(kind=kind, key=key, enabled=True, next_run_at=due)
                session.add(row)
            row.every_minutes = every_minutes
            row.daily_at = daily_at
            row.zone = zone
            row.next_run_at = due
            session.flush()
            return _schedule(row)

    def set_schedule_enabled(self, kind: str, key: str, enabled: bool) -> None:
        with self._db.session() as session:
            session.execute(
                update(ScheduleRow)
                .where(ScheduleRow.kind == kind, ScheduleRow.key == key)
                .values(enabled=enabled)
            )

    def list_schedules(self) -> list[ScheduleRecord]:
        with self._db.session() as session:
            rows = session.scalars(select(ScheduleRow).order_by(ScheduleRow.id))
            return [_schedule(row) for row in rows]

    def due_schedules(self, now: datetime) -> list[ScheduleRecord]:
        with self._db.session() as session:
            rows = session.scalars(
                select(ScheduleRow)
                .where(ScheduleRow.enabled.is_(True), ScheduleRow.next_run_at <= _text(now))
                .order_by(ScheduleRow.next_run_at, ScheduleRow.id)
            )
            return [_schedule(row) for row in rows]

    def set_next_run(self, schedule_id: int, next_run_at: datetime) -> None:
        with self._db.session() as session:
            session.execute(
                update(ScheduleRow)
                .where(ScheduleRow.id == schedule_id)
                .values(next_run_at=_text(next_run_at))
            )

    def prune(self, now: datetime, keep_days: int = 30, keep_per_kind: int = 100) -> int:
        """Deletes finished jobs older than `keep_days`, except the newest `keep_per_kind` of each
        kind. Pending and running jobs are never deleted.
        """
        cutoff = _text(now - timedelta(days=keep_days))
        with self._db.session() as session:
            kinds = session.scalars(
                select(JobRow.kind)
                .where(JobRow.status.in_([s.value for s in _FINISHED]))
                .distinct()
            ).all()
            doomed: list[int] = []
            for kind in kinds:
                ids = session.execute(
                    select(JobRow.id, JobRow.finished_at)
                    .where(JobRow.kind == kind, JobRow.status.in_([s.value for s in _FINISHED]))
                    .order_by(JobRow.finished_at.desc(), JobRow.id.desc())
                    .offset(keep_per_kind)
                )
                doomed.extend(
                    job_id for job_id, finished in ids if finished is not None and finished < cutoff
                )
            for start in range(0, len(doomed), 500):
                session.execute(delete(JobRow).where(JobRow.id.in_(doomed[start : start + 500])))
            return len(doomed)


def _existing(row: JobRow | None, job_id: int) -> JobRow:
    if row is None:
        raise LookupError(f"no job {job_id}")
    return row
