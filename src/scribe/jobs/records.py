"""Job and schedule records: the domain types the job store returns (design D1)."""

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict


class JobStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class JobRecord(BaseModel):
    """One stored job. All times are aware UTC."""

    model_config = ConfigDict(frozen=True)

    id: int
    kind: str
    payload: dict[str, Any]
    status: JobStatus
    run_at: datetime
    attempts: int
    last_error: str | None
    schedule_id: int | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    updated_at: datetime


class ScheduleRecord(BaseModel):
    """A recurring job: every `every_minutes`, or daily at `daily_at` ("HH:MM") in `zone`."""

    model_config = ConfigDict(frozen=True)

    id: int
    kind: str
    key: str
    every_minutes: int | None
    daily_at: str | None
    zone: str | None
    """IANA name."""
    next_run_at: datetime
    enabled: bool
