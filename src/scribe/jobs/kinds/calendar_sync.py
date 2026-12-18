"""Syncs calendar accounts in the background (design D6, "Sync").

The payload may name one account (`{"account_id": "<uuid hex>"}`, never an address or a title);
without one every account is synced. The sync service isolates accounts, so one account's failure
never fails the job and a vendor that is down only leaves the next scheduled run to try again.
The job fails for good only when the user has to act first: every account that was tried is
waiting for the user (needs reconnect, administrator approval, blocked). Messages are fixed text;
the log holds counts only.
"""

import logging
import threading
from typing import ClassVar, Protocol

from scribe.core.calendar_sync import SyncReport
from scribe.jobs.base import JobCannotSucceed, JobContext, JobKind, JobSettings

_log = logging.getLogger(__name__)

KIND_ID = "calendar.sync"
_NEEDS_USER = "Every calendar account needs you to reconnect it or approve access."


class Syncs(Protocol):
    """What the job uses of `CalendarSyncService`."""

    def sync_all(self, cancelled: threading.Event | None = None) -> SyncReport: ...

    def sync_account(self, account_id: str, cancelled: threading.Event | None = None) -> bool: ...


class CalendarSyncJob(JobKind):
    settings: ClassVar[JobSettings] = JobSettings(
        id=KIND_ID,
        name="Calendar sync",
        max_attempts=3,
        backoff_base_s=60,
        concurrency=1,
        timeout_s=120,
    )

    def __init__(self, sync: Syncs) -> None:
        self._sync = sync

    def run(self, ctx: JobContext) -> None:
        account_id = ctx.payload.get("account_id")
        if isinstance(account_id, str) and account_id:
            changed = self._sync.sync_account(account_id, ctx.cancelled)
            _log.info("job %s synced one calendar account, agenda changed: %s", ctx.job_id, changed)
            return
        report = self._sync.sync_all(ctx.cancelled)
        _log.info(
            "job %s synced %d calendar accounts, %d failed, %d waiting for the user",
            ctx.job_id,
            report.accounts_synced,
            report.accounts_failed,
            report.blocked_on_user,
        )
        if report.blocked_on_user and not report.accounts_synced and not report.accounts_failed:
            raise JobCannotSucceed(_NEEDS_USER)
