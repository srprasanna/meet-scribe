"""Background jobs: what they are doing, and cancelling one.

Plain functions, which FastAPI runs in threads: reading the job store takes the database's lock.
No response holds a job's payload.
"""

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from scribe.jobs.records import JobRecord, JobStatus
from scribe.jobs.runner import JobNotFound
from scribe.server.errors import ERROR_RESPONSES, ApiError, require_services
from scribe.server.services import Services

router = APIRouter(responses=ERROR_RESPONSES)

Running = Annotated[Services, Depends(require_services)]

_NOT_FOUND: dict[int | str, dict[str, Any]] = {404: {"model": ApiError}}


class JobInfo(BaseModel):
    id: int
    kind: str
    status: JobStatus
    attempts: int
    last_error: str | None
    """Safe to show."""
    run_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    schedule_id: int | None
    """The recurring job this run belongs to, if any."""


def _info(job: JobRecord) -> JobInfo:
    return JobInfo(
        id=job.id,
        kind=job.kind,
        status=job.status,
        attempts=job.attempts,
        last_error=job.last_error,
        run_at=job.run_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
        schedule_id=job.schedule_id,
    )


@router.get("/jobs", operation_id="jobs")
def list_jobs(
    services: Running,
    kind: str | None = None,
    status: JobStatus | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[JobInfo]:
    """Newest first."""
    return [_info(job) for job in services.job_store.list(kind, status, limit)]


@router.get("/jobs/{job_id}", operation_id="job", responses=_NOT_FOUND)
def get_job(job_id: int, services: Running) -> JobInfo:
    job = services.job_store.get(job_id)
    if job is None:
        raise JobNotFound(f"There is no job {job_id}.")
    return _info(job)


@router.post("/jobs/{job_id}/cancel", operation_id="cancelJob", responses=_NOT_FOUND)
def cancel_job(job_id: int, services: Running) -> JobInfo:
    """A pending job is cancelled at once; a running one is asked to stop and returned as it is
    now. A finished one is refused.
    """
    return _info(services.jobs.cancel(job_id))
