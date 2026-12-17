"""The job store against a real database."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scribe.jobs.records import JobStatus
from scribe.storage.database import Database
from scribe.storage.jobs import JobStore
from tests.storage.helpers import opened

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = opened(tmp_path)
    yield database
    database.close()


@pytest.fixture
def store(db: Database) -> JobStore:
    return JobStore(db)


def test_add_and_get_round_trip(store: JobStore) -> None:
    job = store.add_job("a", {"n": [1, 2], "s": "café"}, NOW, NOW)
    assert job is not None
    assert job.status is JobStatus.PENDING
    assert (job.kind, job.payload, job.run_at, job.attempts) == (
        "a",
        {"n": [1, 2], "s": "café"},
        NOW,
        0,
    )
    assert job.last_error is None and job.schedule_id is None
    assert job.created_at == job.updated_at == NOW
    assert job.started_at is None and job.finished_at is None
    assert store.get(job.id) == job
    assert store.get(job.id + 1) is None


def test_list_is_newest_first_and_filtered(store: JobStore) -> None:
    first = store.add_job("a", {}, NOW, NOW)
    second = store.add_job("b", {}, NOW, NOW)
    third = store.add_job("a", {}, NOW, NOW)
    assert first and second and third
    assert [j.id for j in store.list()] == [third.id, second.id, first.id]
    assert [j.id for j in store.list(kind="a")] == [third.id, first.id]
    assert [j.id for j in store.list(status=JobStatus.RUNNING)] == []
    assert len(store.list(limit=2)) == 2


def test_claim_due_respects_run_at_and_limits(store: JobStore) -> None:
    for minute in range(3):
        store.add_job("a", {}, NOW - timedelta(minutes=3 - minute), NOW)
    store.add_job("a", {}, NOW + timedelta(minutes=5), NOW)
    claimed = store.claim_due(NOW, {"a": 2})
    assert len(claimed) == 2
    assert [j.run_at for j in claimed] == sorted(j.run_at for j in claimed)
    assert all(j.status is JobStatus.RUNNING and j.attempts == 1 for j in claimed)
    assert all(j.started_at == NOW for j in claimed)
    assert store.claim_due(NOW, {"a": 2}) == []
    store.finish(claimed[0].id, JobStatus.SUCCEEDED, None, NOW)
    assert len(store.claim_due(NOW, {"a": 2})) == 1
    assert store.claim_due(NOW, {"a": 2}) == []


def test_claim_skips_unknown_limit_kind(store: JobStore) -> None:
    store.add_job("a", {}, NOW, NOW)
    store.add_job("b", {}, NOW, NOW)
    claimed = store.claim_due(NOW, {"a": 5})
    assert [j.kind for j in claimed] == ["a"]


def test_duplicate_scheduled_run_is_ignored(store: JobStore) -> None:
    schedule = store.upsert_schedule("a", "k", NOW, every_minutes=5, next_run_at=NOW)
    assert store.add_job("a", {}, NOW, NOW, schedule_id=schedule.id) is not None
    assert store.add_job("a", {}, NOW, NOW, schedule_id=schedule.id) is None
    assert store.add_job("a", {}, NOW + timedelta(minutes=5), NOW, schedule_id=schedule.id)
    # Without a schedule the same moment is allowed twice.
    assert store.add_job("a", {}, NOW, NOW) and store.add_job("a", {}, NOW, NOW)


def test_finish_records_status_and_error(store: JobStore) -> None:
    job = store.add_job("a", {}, NOW, NOW)
    assert job
    later = NOW + timedelta(seconds=3)
    done = store.finish(job.id, JobStatus.FAILED, "It did not work.", later)
    assert done.status is JobStatus.FAILED and done.last_error == "It did not work."
    assert done.finished_at == later and done.updated_at == later


def test_recover_interrupted_gives_attempt_back(store: JobStore) -> None:
    job = store.add_job("a", {}, NOW, NOW)
    assert job
    store.claim_due(NOW, {"a": 1})
    assert store.recover_interrupted(NOW) == 1
    again = store.get(job.id)
    assert again and again.status is JobStatus.PENDING and again.attempts == 0
    assert store.recover_interrupted(NOW) == 0


@pytest.mark.parametrize("count_attempt", [True, False])
def test_requeue_count_attempt_flag(store: JobStore, count_attempt: bool) -> None:
    job = store.add_job("a", {}, NOW, NOW)
    assert job
    store.claim_due(NOW, {"a": 1})
    later = NOW + timedelta(minutes=1)
    queued = store.requeue(job.id, later, "Try again.", NOW, count_attempt=count_attempt)
    assert queued.status is JobStatus.PENDING and queued.run_at == later
    assert queued.last_error == "Try again."
    assert queued.attempts == (1 if count_attempt else 0)


def test_cancel_pending_only(store: JobStore) -> None:
    pending = store.add_job("a", {}, NOW, NOW)
    running = store.add_job("b", {}, NOW, NOW)
    assert pending and running
    store.claim_due(NOW, {"b": 1})
    assert store.cancel_pending(running.id, NOW) is False
    assert store.cancel_pending(pending.id, NOW) is True
    cancelled = store.get(pending.id)
    assert cancelled and cancelled.status is JobStatus.CANCELLED and cancelled.finished_at == NOW
    assert store.cancel_pending(pending.id, NOW) is False
    assert store.cancel_pending(999, NOW) is False


def test_prune_keeps_recent_and_newest_per_kind(store: JobStore) -> None:
    old = NOW - timedelta(days=60)
    ids: list[int] = []
    for number in range(150):
        job = store.add_job("a", {"n": number}, old, old)
        assert job
        ids.append(job.id)
    store.claim_due(old, {"a": 150})
    for number, job_id in enumerate(ids):
        store.finish(job_id, JobStatus.SUCCEEDED, None, old + timedelta(seconds=number))
    pending = store.add_job("a", {}, old, old)
    recent = store.add_job("b", {}, NOW, NOW)
    assert pending and recent
    store.finish(recent.id, JobStatus.SUCCEEDED, None, NOW)
    assert store.prune(NOW, keep_days=30, keep_per_kind=100) == 50
    assert store.get(ids[0]) is None and store.get(ids[49]) is None
    assert store.get(ids[50]) is not None and store.get(ids[-1]) is not None
    assert store.get(pending.id) is not None and store.get(recent.id) is not None


def test_fail_unknown_kinds_sets_plain_message(store: JobStore) -> None:
    gone = store.add_job("gone", {}, NOW, NOW)
    kept = store.add_job("a", {}, NOW, NOW)
    assert gone and kept
    assert store.fail_unknown_kinds({"a"}, NOW) == 1
    failed = store.get(gone.id)
    assert failed and failed.status is JobStatus.FAILED and failed.finished_at == NOW
    assert failed.last_error and "gone" not in failed.last_error
    after = store.get(kept.id)
    assert after and after.status is JobStatus.PENDING


def test_schedules(store: JobStore) -> None:
    created = store.upsert_schedule(
        "a", "k", NOW, daily_at="09:30", zone="Asia/Kolkata", next_run_at=NOW
    )
    assert (created.daily_at, created.zone, created.every_minutes, created.enabled) == (
        "09:30",
        "Asia/Kolkata",
        None,
        True,
    )
    changed = store.upsert_schedule(
        "a", "k", NOW, every_minutes=60, next_run_at=NOW + timedelta(hours=1)
    )
    assert changed.id == created.id and changed.every_minutes == 60 and changed.daily_at is None
    assert store.list_schedules() == [changed]
    assert store.due_schedules(NOW) == []
    assert [s.id for s in store.due_schedules(NOW + timedelta(hours=1))] == [created.id]
    store.set_next_run(created.id, NOW + timedelta(hours=9))
    assert store.due_schedules(NOW + timedelta(hours=1)) == []
    store.set_schedule_enabled("a", "k", False)
    assert store.due_schedules(NOW + timedelta(days=1)) == []
    assert store.list_schedules()[0].enabled is False
    # Updating a schedule keeps its enabled flag.
    assert store.upsert_schedule("a", "k", NOW, every_minutes=5, next_run_at=NOW).enabled is False


def test_naive_times_are_refused(store: JobStore) -> None:
    with pytest.raises(ValueError):
        store.add_job("a", {}, datetime(2026, 1, 1), NOW)
