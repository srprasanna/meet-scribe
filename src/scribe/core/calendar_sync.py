"""Calendar sync: keeps the merged agenda of every watched calendar up to date (design D6).

For each account, then each of its watched calendars: build the window, ask the vendor for what
changed since the saved position (or for the whole window), and write what it found together
with the new position in one transaction. A full read replaces the calendar's events; anything
else is applied as changes.

Window: `[now, now + 14 days]`. The vendors read by overlap (an event is in the window if any
part of it is: Microsoft `calendarView`, Google `timeMin` against the end), so meetings still in
progress are read too. A full read replaces only the calendar's meetings in that window (ending
after its start): meetings that ended stay until they are pruned, `PRUNE_AFTER` after their end,
after every run.

Positions: a delta position is used only while the window it was made for still covers the
current one to within a day (`synced_through`, the window end of the last full read, plus one
day); otherwise the calendar is read in full (a Google sync token keeps the window of its first
read; a Microsoft delta link is tied to it). Only a full read moves `synced_through`. A read
capped by the provider's page limit (`full=False` with no position) is applied as changes and the
old position kept. What is written is compared with the position the read started from: if the
calendar was unwatched (which clears it) and watched again meanwhile, nothing is written.

Failures are per account: a rejected sign-in shows as the account's state and the account is
not tried again until the user reconnects; an unreachable vendor shows as `unreachable` and is
tried again on every run (honouring a long `Retry-After`), back to `working` once it succeeds;
any other vendor failure leaves the account `working` for the next run. One account's failure
never stops the next. An account removed while it syncs gets nothing written back.

Logs hold account ids, counts and state or problem names: never a title, an address, a calendar
id (Google's are addresses), a link, a position or vendor text.
"""

import itertools
import logging
import threading
from collections.abc import Callable, Collection, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum, auto
from typing import Protocol

from scribe.core.calendar_states import state_for
from scribe.core.calendar_types import (
    AccountRecord,
    AccountState,
    ChangeSummary,
    NewPosition,
    SourceEvent,
    SyncResult,
    VendorProblem,
    WatchedCalendar,
    Window,
)
from scribe.core.ports import (
    ChangeArea,
    ChangeNotifier,
    CredentialsRejected,
    VendorFailed,
    VendorUnreachable,
)
from scribe.core.registry import ProviderKind, ProviderRegistry, VendorDeclaration

__all__ = [
    "MAX_RETRY_DELAY",
    "POSITION_DRIFT",
    "PRUNE_AFTER",
    "WINDOW_DAYS",
    "AutoRecord",
    "CalendarSyncService",
    "SyncAccounts",
    "SyncProvider",
    "SyncReport",
    "SyncStore",
]

_log = logging.getLogger(__name__)

WINDOW_DAYS = 14
"""The agenda covers meetings starting up to this many days ahead."""
MAX_RETRY_DELAY = timedelta(hours=1)
"""A vendor's `Retry-After` longer than this is shortened to it."""
POSITION_DRIFT = timedelta(days=1)
"""How far the window may move past the one a delta position was made for."""
PRUNE_AFTER = timedelta(days=7)
"""Meetings that ended longer ago than this are removed."""
POSITION_KIND = "delta"
"""Stored with a saved position (the vendor's delta link or sync token)."""

_NEEDS_USER = frozenset(
    {AccountState.NEEDS_RECONNECT, AccountState.ADMIN_APPROVAL_NEEDED, AccountState.BLOCKED}
)


class SyncProvider(Protocol):
    """What the sync uses of a `CalendarProvider`."""

    def sync(
        self,
        account: AccountRecord,
        calendar: WatchedCalendar,
        position: str | None,
        window: Window,
    ) -> SyncResult: ...


class SyncStore(Protocol):
    """What the sync uses of the calendar store."""

    def get_account(self, account_id: str) -> AccountRecord | None: ...

    def list_accounts(self) -> list[AccountRecord]: ...

    def list_calendars(self, account_id: str) -> list[WatchedCalendar]: ...

    def apply_events(
        self,
        account_id: str,
        calendar_id: str,
        upserts: Sequence[SourceEvent],
        removed_event_ids: Collection[str],
        *,
        replace_all: bool,
        window_start: datetime | None = None,
        now: datetime | None = None,
        expected_position: str | None = ...,
        position: NewPosition | None = None,
    ) -> ChangeSummary: ...

    def set_last_sync(self, account_id: str, at: datetime) -> None: ...

    def prune_ended(self, before: datetime) -> list[str]: ...


class AutoRecord(Protocol):
    """What the sync uses of `RuleService`: marks the new meetings an auto-record rule covers."""

    def apply_auto_record(self, meeting_ids: Collection[str]) -> None: ...


class SyncAccounts(Protocol):
    """What the sync uses of `CalendarAccountService`."""

    def record_sync_state(self, account_id: str, state: AccountState, since: datetime) -> bool: ...


@dataclass(frozen=True)
class SyncReport:
    """One run: accounts read without a failure, accounts that failed, and whether the agenda
    changed. Accounts skipped (waiting for the user or a retry delay, being removed, already
    syncing) or not finished (cancelled, removed meanwhile) count in neither, except accounts
    waiting for the user (`blocked_on_user`: needs reconnect, administrator approval, blocked)."""

    accounts_synced: int
    accounts_failed: int
    changed: bool
    blocked_on_user: int = 0
    not_tried: int = 0
    """Accounts the run stopped before (cancelled, or the job's time ran out)."""


class _Outcome(Enum):
    SYNCED = auto()
    FAILED = auto()
    SKIPPED = auto()
    BLOCKED = auto()


@dataclass(frozen=True)
class _AccountRun:
    outcome: _Outcome
    changed: bool = False


class _Stop(Exception):
    """The account's other calendars are not tried in this run."""


class CalendarSyncService:
    """Syncs calendar accounts; one sync of an account at a time."""

    def __init__(
        self,
        store: SyncStore,
        accounts: SyncAccounts,
        registry: ProviderRegistry,
        make_provider: Callable[[VendorDeclaration], SyncProvider],
        notifier: ChangeNotifier,
        clock: Callable[[], datetime],
        *,
        auto_record: AutoRecord | None = None,
    ) -> None:
        """`accounts` records account states (with the account service's locks); providers
        that `make_provider` builds take the shared account locks for their token refreshes.
        `auto_record` is told, after each write, which meetings changed (it only marks them).
        """
        self._store = store
        self._accounts = accounts
        self._registry = registry
        self._make_provider = make_provider
        self._notifier = notifier
        self._clock = clock
        self._auto_record = auto_record
        self._lock = threading.Lock()
        self._running: set[str] = set()
        self._not_before: dict[str, datetime] = {}
        self._tries = itertools.count()
        self._last_tried: dict[str, int] = {}
        """When each account's sync last began, as a running count: in memory only, so after a
        restart the first run takes the stored order."""

    def sync_all(self, cancelled: threading.Event | None = None) -> SyncReport:
        """Sync every account in turn, the least recently tried first; stops between calendars
        once `cancelled` is set.

        One vendor call can take a minute when the vendor does not answer (three tries of
        20 seconds), so a run can be stopped by its job's timeout before it reaches every
        account. The order makes the next run start with those not reached, so a hanging
        account never keeps the others from syncing for more than one run.
        """
        synced = failed = blocked = not_tried = 0
        changed = False
        accounts = self._least_recently_tried(self._store.list_accounts())
        for index, account in enumerate(accounts):
            if _is_set(cancelled):
                not_tried = len(accounts) - index
                _log.warning(
                    "Calendar sync stopped early: %d of %d accounts not tried.",
                    not_tried,
                    len(accounts),
                )
                break
            run = self._run(account.id, cancelled)
            changed = changed or run.changed
            if run.outcome is _Outcome.SYNCED:
                synced += 1
            elif run.outcome is _Outcome.FAILED:
                failed += 1
            elif run.outcome is _Outcome.BLOCKED:
                blocked += 1
        changed = self._prune() or changed
        _log.info(
            "Calendar sync: %d accounts synced, %d failed, agenda changed: %s.",
            synced,
            failed,
            changed,
        )
        return SyncReport(
            accounts_synced=synced,
            accounts_failed=failed,
            changed=changed,
            blocked_on_user=blocked,
            not_tried=not_tried,
        )

    def sync_account(self, account_id: str, cancelled: threading.Event | None = None) -> bool:
        """Sync one account. True if the agenda changed. An account already syncing is left to
        that sync (False, nothing done)."""
        if _is_set(cancelled):
            return False
        run = self._run(account_id, cancelled)
        if run.outcome in (_Outcome.SKIPPED, _Outcome.BLOCKED) and not run.changed:
            return False
        return self._prune() or run.changed

    def _least_recently_tried(self, accounts: list[AccountRecord]) -> list[AccountRecord]:
        """`accounts`, never tried first, then by when their sync last began (stable)."""
        with self._lock:
            known = {account.id for account in accounts}
            for gone in self._last_tried.keys() - known:
                del self._last_tried[gone]
            tried = dict(self._last_tried)
        return sorted(accounts, key=lambda account: tried.get(account.id, -1))

    # --- One account. ---

    def _run(self, account_id: str, cancelled: threading.Event | None) -> _AccountRun:
        """Sync the account unless it is syncing already; never raises."""
        with self._claimed(account_id) as claimed:
            if not claimed:
                _log.debug("Calendar account %s is already syncing.", account_id)
                return _AccountRun(_Outcome.SKIPPED)
            with self._lock:
                self._last_tried[account_id] = next(self._tries)
            try:
                return self._sync(account_id, cancelled)
            except Exception as error:
                _log.warning(
                    "Calendar sync of account %s failed: %s.", account_id, type(error).__name__
                )
                return _AccountRun(_Outcome.FAILED)

    @contextmanager
    def _claimed(self, account_id: str) -> Generator[bool]:
        with self._lock:
            if account_id in self._running:
                claimed = False
            else:
                self._running.add(account_id)
                claimed = True
        try:
            yield claimed
        finally:
            if claimed:
                with self._lock:
                    self._running.discard(account_id)

    def _sync(self, account_id: str, cancelled: threading.Event | None) -> _AccountRun:
        account = self._store.get_account(account_id)
        if account is None or account.removing:
            return _AccountRun(_Outcome.SKIPPED)
        if account.state in _NEEDS_USER:
            return _AccountRun(_Outcome.BLOCKED)
        now = self._clock()
        with self._lock:
            wait = self._not_before.get(account_id)
        if wait is not None and now < wait:
            _log.debug("Calendar account %s waits for the vendor's retry delay.", account_id)
            return _AccountRun(_Outcome.SKIPPED)
        vendor = self._registry.get(account.vendor_id)
        if vendor is None or vendor.kind is not ProviderKind.CALENDAR:
            _log.info("Calendar account %s has a vendor this version does not know.", account_id)
            return _AccountRun(_Outcome.FAILED)
        provider = self._make_provider(vendor)
        calendars = [c for c in self._store.list_calendars(account_id) if c.watched]

        changed: set[str] = set()
        failed = interrupted = False
        try:
            for calendar in calendars:
                if _is_set(cancelled):
                    interrupted = True
                    break
                # Anything but a vendor failure (a store or vault error) ends the account's run
                # here, its other calendars untried; `_run` counts it as failed.
                try:
                    summary = self._calendar(provider, account, calendar, now, cancelled)
                except VendorFailed as error:
                    _log.info(
                        "A calendar of account %s could not be read: %s.",
                        account_id,
                        _code(error),
                    )
                    failed = True
                    continue
                if summary is None:
                    interrupted = True
                    break
                changed |= summary.changed | summary.deleted
        except _Stop:
            failed = True
        finally:
            if changed:
                self._tell("agenda")

        current = self._store.get_account(account_id)
        if current is None or current.removing:
            _log.debug("Calendar account %s was removed while it synced.", account_id)
            return _AccountRun(_Outcome.SKIPPED, bool(changed))
        if failed:
            return _AccountRun(_Outcome.FAILED, bool(changed))
        if interrupted:
            return _AccountRun(_Outcome.SKIPPED, bool(changed))
        self._store.set_last_sync(account_id, self._clock())
        with self._lock:
            self._not_before.pop(account_id, None)
        if current.state is AccountState.UNREACHABLE:
            self._set_state(current, AccountState.WORKING)
        _log.debug(
            "Calendar account %s synced: %d calendars, %d meetings changed.",
            account_id,
            len(calendars),
            len(changed),
        )
        return _AccountRun(_Outcome.SYNCED, bool(changed))

    def _calendar(
        self,
        provider: SyncProvider,
        account: AccountRecord,
        calendar: WatchedCalendar,
        now: datetime,
        cancelled: threading.Event | None,
    ) -> ChangeSummary | None:
        """Read one calendar and write what was read; None if cancelled before the write.
        Raises `VendorFailed` (try the account's other calendars) or `_Stop` (an account-wide
        failure, recorded)."""
        window = Window(start=now, end=now + timedelta(days=WINDOW_DAYS))
        started_from = calendar.position
        position = started_from
        if position is not None and (
            calendar.synced_through is None or calendar.synced_through + POSITION_DRIFT < window.end
        ):
            position = None  # the window moved on: read it in full
        try:
            result = provider.sync(account, calendar, position, window)
        except CredentialsRejected as error:
            _log.info("Calendar account %s was refused: %s.", account.id, _code(error))
            self._set_state(account, state_for(error.problem or VendorProblem.ACCESS_REVOKED))
            raise _Stop from None
        except VendorUnreachable as error:
            _log.info("Calendar account %s could not be reached: %s.", account.id, _code(error))
            if error.retry_after is not None:
                with self._lock:
                    delay = min(error.retry_after, MAX_RETRY_DELAY.total_seconds())
                    self._not_before[account.id] = now + timedelta(seconds=delay)
            self._set_state(account, AccountState.UNREACHABLE)
            raise _Stop from None

        if _is_set(cancelled):
            return None  # stop before writing: what was read is read again next time
        if result.full:
            new: NewPosition | None = NewPosition(
                result.position, _kind(result.position), through=window.end
            )
        elif result.position is None:
            new = None  # a read the page limit cut short: keep the old position
        else:
            new = NewPosition(result.position, _kind(result.position))
        summary = self._store.apply_events(
            account.id,
            calendar.calendar_id,
            result.events,
            result.removed_event_ids,
            replace_all=result.full,
            window_start=window.start,
            now=now,
            expected_position=started_from,
            position=new,
        )
        self._apply_auto_record(summary)
        _log.debug(
            "Calendar of account %s: %d events, %d removed, full=%s, %d meetings changed.",
            account.id,
            len(result.events),
            len(result.removed_event_ids),
            result.full,
            len(summary.changed) + len(summary.deleted),
        )
        return summary

    # --- Helpers. ---

    def _set_state(self, account: AccountRecord, state: AccountState) -> None:
        if self._accounts.record_sync_state(account.id, state, account.state_changed_at):
            _log.info("Calendar account %s is now %s.", account.id, state.value)
            self._tell("accounts")

    def _apply_auto_record(self, summary: ChangeSummary) -> None:
        """Hand the written meetings to the auto-record rules. The events are already stored, so
        a failure here is logged (by type only) and the sync carries on."""
        if self._auto_record is None or not summary.changed:
            return
        try:
            self._auto_record.apply_auto_record(summary.changed)
        except Exception as error:
            _log.warning("Auto-record rules were not applied: %s.", type(error).__name__)

    def _prune(self) -> bool:
        try:
            pruned = self._store.prune_ended(self._clock() - PRUNE_AFTER)
        except Exception as error:
            _log.warning("Ended meetings were not pruned: %s.", type(error).__name__)
            return False
        if pruned:
            _log.debug("Pruned %d ended meetings.", len(pruned))
            self._tell("agenda")
        return bool(pruned)

    def _tell(self, area: ChangeArea) -> None:
        """Tell the UI what changed. Never raises: what changed stays changed."""
        try:
            self._notifier.notify(area)
        except Exception as error:
            _log.warning("A calendar change was not announced: %s.", type(error).__name__)


def _kind(position: str | None) -> str | None:
    return POSITION_KIND if position is not None else None


def _is_set(cancelled: threading.Event | None) -> bool:
    return cancelled is not None and cancelled.is_set()


def _code(error: CredentialsRejected | VendorUnreachable | VendorFailed) -> str:
    """A vendor failure as a code name for logs: never the vendor's text."""
    return error.problem.value if error.problem is not None else type(error).__name__
