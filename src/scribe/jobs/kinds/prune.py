"""Removes old finished jobs (design D2)."""

import logging
from collections.abc import Callable
from datetime import datetime
from typing import ClassVar, Protocol

from scribe.jobs.base import JobContext, JobKind, JobSettings

_log = logging.getLogger(__name__)


class _Prunes(Protocol):
    def prune(self, now: datetime, keep_days: int = 30, keep_per_kind: int = 100) -> int: ...


class PruneJobs(JobKind):
    settings: ClassVar[JobSettings] = JobSettings(id="jobs.prune", name="Clean up old jobs")

    def __init__(self, store: _Prunes, clock: Callable[[], datetime]) -> None:
        self._store = store
        self._clock = clock

    def run(self, ctx: JobContext) -> None:
        removed = self._store.prune(self._clock())
        _log.info("job %s removed %s old jobs", ctx.job_id, removed)
