"""Asks for a calendar sync now: wake, network return, account connect, calendar choice change.

One `calendar.sync` job at most waits to run, and none starts beside a running one (the kind has
concurrency 1). Rules for `request(account_id)`, `None` meaning every account:

- A pending job that covers the request (an all-accounts job, or one for the same account) takes
  it: False.
- A pending job for another account is widened: it is cancelled and one all-accounts job takes
  its place, so at most one job ever waits and no account's request is lost.
- Only a running job: a request for an account queues one follow-up (the running job may have
  read its account list or watched calendars before the connect or choice changed, so dropping
  the request could lose it; the follow-up starts only after the running job ends). A request
  for every account (wake, network) is dropped (False): a sync that is running now reads fresh
  data.
"""

import contextlib
import logging
from typing import Protocol

from scribe.jobs.kinds.calendar_sync import KIND_ID
from scribe.jobs.records import JobRecord, JobStatus
from scribe.jobs.runner import JobFinished, JobNotFound

__all__ = ["SCHEDULE_KEY", "SCHEDULE_MINUTES", "SyncTrigger"]

_log = logging.getLogger(__name__)

SCHEDULE_KEY = "all"
SCHEDULE_MINUTES = 5


class _Runner(Protocol):
    def submit(self, kind: str, payload: dict[str, str] | None = None) -> JobRecord: ...

    def cancel(self, job_id: int) -> JobRecord: ...

    def schedule_every(self, kind: str, key: str, minutes: int) -> None: ...


class _Jobs(Protocol):
    def list(
        self, kind: str | None = None, status: JobStatus | None = None, limit: int = 100
    ) -> list[JobRecord]: ...


class SyncTrigger:
    def __init__(self, runner: _Runner, store: _Jobs) -> None:
        self._runner = runner
        self._store = store

    def ensure_schedule(self) -> None:
        """The recurring sync every 5 minutes; declaring it again changes nothing."""
        self._runner.schedule_every(KIND_ID, SCHEDULE_KEY, SCHEDULE_MINUTES)

    def request(self, account_id: str | None = None) -> bool:
        """True if a job was queued."""
        pending = self._store.list(KIND_ID, JobStatus.PENDING)
        for job in pending:
            target = job.payload.get("account_id")
            if target is None or target == account_id:
                return False  # covers the request
        if pending:
            for job in pending:
                self._drop(job)
            account_id = None  # widened: one job for every account
        elif account_id is None and self._store.list(KIND_ID, JobStatus.RUNNING, limit=1):
            return False
        payload = {} if account_id is None else {"account_id": account_id}
        self._runner.submit(KIND_ID, payload)
        return True

    def __call__(self, account_id: str | None) -> None:
        """The shape `CalendarAccountService` takes as `trigger_sync`."""
        try:
            self.request(account_id)
        except Exception as error:  # a failed request must not fail a connect
            _log.warning("A calendar sync was not requested: %s.", type(error).__name__)

    def _drop(self, job: JobRecord) -> None:
        # If it started or went meanwhile, the new all-accounts job follows it.
        with contextlib.suppress(JobFinished, JobNotFound):
            self._runner.cancel(job.id)
