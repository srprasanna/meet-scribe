"""Calendar sync: windows, positions, merging and failures per account (design D6).

Most tests drive the service with a scripted provider (`Script`) over a real store; the tests of
an account removed mid-sync (Review Focus 3) and of a meeting across a daylight-saving change
(Review Focus 4) use the fake vendor's real `CalendarProvider` over a mock transport. Time is a
fake clock (`h.now`); concurrency uses `threading.Event`, never sleeps.
"""

import json
import logging
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx2
import pytest

from scribe.core.calendar_accounts import CalendarAccountService
from scribe.core.calendar_states import BUILTIN_MISSING_TEXT
from scribe.core.calendar_sync import (
    MAX_RETRY_DELAY,
    PRUNE_AFTER,
    WINDOW_DAYS,
    CalendarSyncService,
    SyncReport,
)
from scribe.core.calendar_types import (
    AccountState,
    CalendarInfo,
    MarkedBy,
    MeetingRecord,
    RemindState,
    SourceEvent,
    StoredTokens,
    SyncResult,
    VendorProblem,
    WatchedCalendar,
    Window,
)
from scribe.core.ports import CredentialsRejected, VendorFailed, VendorUnreachable
from scribe.core.registry import ProviderRegistry, VendorDeclaration
from scribe.providers.calendar.microsoft import MICROSOFT
from scribe.storage.database import Database
from tests.core.calendar_helpers import (
    FAKE,
    SECRET_CALENDAR,
    SECRET_POSITION,
    SECRET_TITLE,
    SOON,
    Call,
    Script,
    delta,
    ev,
    full,
)
from tests.core.test_calendar_accounts_manage import (
    CalVendor,
    Gate,
    connect,
    harness,
    vault_names,
)
from tests.core.test_calendar_accounts_signin import NOW, Harness
from tests.fakes.builtins import fake_builtins
from tests.fakes.calendar_vendor import fake_calendar_declaration
from tests.storage.helpers import opened


def problem[E: (CredentialsRejected, VendorUnreachable, VendorFailed)](
    kind: type[E], vendor_problem: VendorProblem, retry_after: float | None = None
) -> E:
    error = kind("The vendor did not answer.")
    error.problem = vendor_problem
    if retry_after is not None:
        error.retry_after = retry_after
    return error


# --- Harness. ---


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = opened(tmp_path)
    yield database
    database.close()


@pytest.fixture
def h(db: Database) -> Harness:
    return harness(db)


@pytest.fixture
def script() -> Script:
    return Script()


@dataclass
class World:
    h: Harness
    accounts: CalendarAccountService
    sync: CalendarSyncService
    script: Script


def make_world(
    h: Harness,
    script: Script | None = None,
    *,
    auto_record: Any = None,
    make_provider: Callable[[VendorDeclaration], Any] | None = None,
    vendors: tuple[VendorDeclaration, ...] = (fake_calendar_declaration(),),
) -> World:
    accounts = h.service()
    script = script or Script()
    service = CalendarSyncService(
        h.store,
        accounts,
        ProviderRegistry(list(vendors)),
        make_provider or (lambda _vendor: script),
        h.notifier,
        lambda: h.now,
        auto_record=auto_record,
    )
    return World(h, accounts, service, script)


@pytest.fixture
def w(h: Harness, script: Script) -> World:
    return make_world(h, script)


def add_account(
    w: World,
    address: str = "person@example.com",
    calendars: tuple[str, ...] = ("cal-1",),
    vendor_id: str = FAKE,
) -> str:
    """A stored account watching `calendars` (no sign-in: the scripted provider needs none)."""
    store = w.h.store
    account = store.add_account(
        vendor_id=vendor_id,
        address=address,
        display_name="Person",
        client_id="client",
        authority=None,
        registration_source="own",
        now=NOW - timedelta(days=1),
    )
    store.replace_calendars(
        account.id, [CalendarInfo(c, c, i == 0) for i, c in enumerate(calendars)]
    )
    store.set_watched(account.id, calendars)
    return account.id


def meetings(w: World) -> list[MeetingRecord]:
    return w.h.store.list_meetings(w.h.now - timedelta(days=30), w.h.now + timedelta(days=30))


def keys(w: World) -> set[str]:
    return {m.dedupe_key for m in meetings(w)}


def calendar_of(w: World, account_id: str, calendar_id: str = "cal-1") -> WatchedCalendar:
    (calendar,) = [c for c in w.h.store.list_calendars(account_id) if c.calendar_id == calendar_id]
    return calendar


def state(w: World, account_id: str) -> AccountState:
    account = w.h.store.get_account(account_id)
    assert account is not None
    return account.state


def synced_once(w: World, account_id: str, *events: SourceEvent) -> None:
    """A first full read of the account's cal-1 with `events`, position `pos-1`."""
    w.script.add(account_id, "cal-1", full(*events))
    assert w.sync.sync_account(account_id) is bool(events)
    assert calendar_of(w, account_id).position == "pos-1"
    w.h.notifier.areas.clear()
    w.script.calls.clear()


# --- First sync and the window. ---


def test_a_first_sync_reads_the_whole_window_and_saves_the_position(w: World) -> None:
    account_id = add_account(w)
    w.script.add(account_id, "cal-1", full(ev(account_id, "e1"), ev(account_id, "e2")))

    report = w.sync.sync_all()

    assert report == SyncReport(accounts_synced=1, accounts_failed=0, changed=True)
    (call,) = w.script.calls
    assert call.position is None
    assert call.window == Window(start=NOW, end=NOW + timedelta(days=WINDOW_DAYS))
    assert keys(w) == {"uid-e1", "uid-e2"}
    calendar = calendar_of(w, account_id)
    assert (calendar.position, calendar.synced_through) == ("pos-1", call.window.end)
    account = w.h.store.get_account(account_id)
    assert account is not None and account.last_sync_at == NOW
    assert w.h.notifier.areas == ["agenda"]


def test_the_window_starts_now_even_with_a_meeting_in_progress(w: World) -> None:
    """Both vendors read by overlap: a meeting in progress overlaps a window starting now."""
    account_id = add_account(w)
    started = NOW - timedelta(hours=3)
    synced_once(w, account_id, ev(account_id, "long", start=started, minutes=4 * 60))
    w.h.now = NOW + timedelta(minutes=5)

    w.sync.sync_all()

    (call,) = w.script.calls
    assert call.window == Window(start=w.h.now, end=w.h.now + timedelta(days=WINDOW_DAYS))


@pytest.mark.parametrize("drift", [True, False], ids=["window-drift", "invalid-position"])
def test_a_full_read_keeps_recently_ended_meetings_and_drops_missing_ones_in_its_window(
    w: World, drift: bool
) -> None:
    """The full read follows a window that moved on (R25), or a position the vendor refused
    (the provider then reads the window in full)."""
    account_id = add_account(w)
    synced_once(w, account_id)
    read_at = NOW + timedelta(days=1, minutes=1) if drift else NOW
    ended = [
        ev(account_id, f"ended-{days}", start=read_at - timedelta(days=days, hours=1))
        for days in (2, 6)
    ]
    w.h.store.apply_events(account_id, "cal-1", ended, [], replace_all=False, now=NOW)
    in_progress = ev(account_id, "now", start=NOW - timedelta(minutes=10), minutes=60 * 24 * 2)
    future = ev(account_id, "future", start=NOW + timedelta(days=3))
    kept = ev(account_id, "kept", start=NOW + timedelta(days=4))
    w.script.add(account_id, "cal-1", delta(in_progress, future, kept))
    w.sync.sync_all()
    assert keys(w) == {"uid-ended-2", "uid-ended-6", "uid-now", "uid-future", "uid-kept"}
    w.h.now = read_at
    w.script.add(account_id, "cal-1", full(kept, position="pos-full"))

    w.sync.sync_all()

    assert w.script.calls[-1].position == (None if drift else "pos-2")
    assert keys(w) == {"uid-ended-2", "uid-ended-6", "uid-kept"}
    assert calendar_of(w, account_id).position == "pos-full"


def test_a_meeting_in_progress_survives_a_full_read_that_reports_it(w: World) -> None:
    account_id = add_account(w)
    started = NOW - timedelta(minutes=20)
    in_progress = ev(account_id, "now", start=started, minutes=60)
    synced_once(w, account_id, in_progress)
    w.script.add(account_id, "cal-1", full(in_progress))
    w.h.store.set_position(account_id, "cal-1", None, None, None)

    w.sync.sync_all()

    assert keys(w) == {"uid-now"}


# --- Incremental sync. ---


def test_an_empty_delta_changes_nothing_and_tells_no_one(w: World) -> None:
    account_id = add_account(w)
    synced_once(w, account_id, ev(account_id, "e1"))
    before = meetings(w)

    report = w.sync.sync_all()

    (call,) = w.script.calls
    assert call.position == "pos-1"
    assert report == SyncReport(accounts_synced=1, accounts_failed=0, changed=False)
    assert meetings(w) == before
    assert w.h.notifier.areas == []


def test_one_changed_event_updates_only_that_meeting(w: World) -> None:
    account_id = add_account(w)
    synced_once(w, account_id, ev(account_id, "e1"), ev(account_id, "e2"))
    before = {m.dedupe_key: m for m in meetings(w)}
    w.h.now = NOW + timedelta(minutes=5)
    w.script.add(account_id, "cal-1", delta(ev(account_id, "e2", title="Renamed")))

    assert w.sync.sync_account(account_id) is True

    after = {m.dedupe_key: m for m in meetings(w)}
    assert after["uid-e1"] == before["uid-e1"]
    assert after["uid-e2"].title == "Renamed" and after["uid-e2"].updated_at == w.h.now
    assert calendar_of(w, account_id).position == "pos-2"
    assert w.h.notifier.areas == ["agenda"]


def test_a_delta_keeps_synced_through(w: World) -> None:
    account_id = add_account(w)
    synced_once(w, account_id)
    through = calendar_of(w, account_id).synced_through
    w.h.now = NOW + timedelta(hours=5)
    w.script.add(account_id, "cal-1", delta(ev(account_id, "e1")))

    w.sync.sync_all()

    calendar = calendar_of(w, account_id)
    assert (calendar.position, calendar.synced_through) == ("pos-2", through)


def test_an_invalid_position_means_a_full_read_that_removes_what_is_gone(w: World) -> None:
    """The provider drops a position the vendor refuses and reads the window (`full=True`)."""
    account_id = add_account(w)
    synced_once(w, account_id, ev(account_id, "e1"), ev(account_id, "gone"))
    w.script.add(account_id, "cal-1", full(ev(account_id, "e1"), position="pos-new"))

    w.sync.sync_all()

    assert w.script.calls[0].position == "pos-1"
    assert keys(w) == {"uid-e1"}
    assert calendar_of(w, account_id).position == "pos-new"
    assert w.h.notifier.areas == ["agenda"]


def test_an_interrupted_full_read_keeps_old_meetings_and_position(w: World) -> None:
    account_id = add_account(w)
    synced_once(w, account_id, ev(account_id, "e1"))
    before = calendar_of(w, account_id)
    w.script.add(account_id, "cal-1", problem(VendorFailed, VendorProblem.OTHER))

    report = w.sync.sync_all()

    assert report == SyncReport(accounts_synced=0, accounts_failed=1, changed=False)
    assert keys(w) == {"uid-e1"}
    assert calendar_of(w, account_id) == before
    assert state(w, account_id) is AccountState.WORKING


def test_an_expired_page_token_in_a_full_read_is_retried_next_time(w: World) -> None:
    """A 410 with no position given (a page token expired mid-read) is not about the account."""
    account_id = add_account(w)
    w.script.add(account_id, "cal-1", problem(VendorFailed, VendorProblem.POSITION_INVALID))

    report = w.sync.sync_all()

    assert report.accounts_failed == 1
    assert state(w, account_id) is AccountState.WORKING
    assert keys(w) == set() and calendar_of(w, account_id).position is None
    account = w.h.store.get_account(account_id)
    assert account is not None and account.last_sync_at is None

    w.script.add(account_id, "cal-1", full(ev(account_id, "e1")))
    assert w.sync.sync_all().accounts_synced == 1
    assert keys(w) == {"uid-e1"}


def test_a_page_capped_read_is_applied_without_deleting_or_moving_the_position(
    w: World,
) -> None:
    account_id = add_account(w)
    synced_once(w, account_id, ev(account_id, "e1"))
    w.script.add(account_id, "cal-1", SyncResult([ev(account_id, "e2")], [], None, full=False))

    w.sync.sync_all()

    assert keys(w) == {"uid-e1", "uid-e2"}
    assert calendar_of(w, account_id).position == "pos-1"


# --- Window drift (R25). ---


def test_no_delta_is_tried_after_the_window_moved_more_than_a_day(w: World) -> None:
    account_id = add_account(w)
    synced_once(w, account_id, ev(account_id, "e1", start=NOW + timedelta(days=3)))
    w.h.now = NOW + timedelta(days=1, minutes=1)
    w.script.add(account_id, "cal-1", full(position="pos-3"))

    w.sync.sync_all()

    (call,) = w.script.calls
    assert call.position is None
    assert keys(w) == set()  # replaced by the full read
    calendar = calendar_of(w, account_id)
    assert (calendar.position, calendar.synced_through) == ("pos-3", call.window.end)


def test_a_delta_is_used_while_the_window_moved_less_than_a_day(w: World) -> None:
    account_id = add_account(w)
    synced_once(w, account_id)
    w.h.now = NOW + timedelta(hours=23)

    w.sync.sync_all()

    (call,) = w.script.calls
    assert call.position == "pos-1"


def test_a_position_without_synced_through_is_not_used(w: World) -> None:
    account_id = add_account(w)
    w.h.store.set_position(account_id, "cal-1", "pos-1", "delta", None)

    w.sync.sync_all()

    (call,) = w.script.calls
    assert call.position is None


# --- Compare-and-set of the position. ---


def test_a_read_from_before_an_unwatch_and_rewatch_writes_nothing(w: World) -> None:
    account_id = add_account(w)
    synced_once(w, account_id, ev(account_id, "e1"))

    def unwatch_meanwhile(_call: Call) -> SyncResult:
        w.h.store.set_watched(account_id, [])
        w.h.store.set_watched(account_id, ["cal-1"])
        return delta(ev(account_id, "e2"), position="pos-stale")

    w.script.add(account_id, "cal-1", unwatch_meanwhile)

    assert w.sync.sync_account(account_id) is False

    assert keys(w) == set()
    calendar = calendar_of(w, account_id)
    assert (calendar.position, calendar.synced_through) == (None, None)
    w.sync.sync_all()
    assert w.script.calls[-1].position is None  # the re-watched calendar is read in full


# --- Merging: declined, cancelled, moved. ---


def test_a_cancelled_event_leaves_the_agenda_with_its_reminder_state(w: World) -> None:
    account_id = add_account(w)
    synced_once(w, account_id, ev(account_id, "e1"))
    (meeting,) = meetings(w)
    assert w.h.store.snooze(meeting.id, SOON - timedelta(minutes=1))
    w.script.add(account_id, "cal-1", delta(removed=("e1",)))

    assert w.sync.sync_account(account_id) is True

    assert meetings(w) == [] and w.h.store.get_meeting(meeting.id) is None
    assert w.h.notifier.areas == ["agenda"]


def test_a_moved_event_takes_its_new_time_and_clears_the_skip(w: World) -> None:
    account_id = add_account(w)
    synced_once(w, account_id, ev(account_id, "e1"))
    (meeting,) = meetings(w)
    assert w.h.store.snooze(meeting.id, SOON - timedelta(minutes=1))
    assert w.h.store.set_mark(meeting.id, True, MarkedBy.USER)
    assert w.h.store.set_skipped(meeting.id, True)
    marked = w.h.store.get_meeting(meeting.id)
    assert marked is not None and marked.skipped and marked.marked_for_recording
    assert marked.snooze_until is not None
    later = SOON + timedelta(hours=3)
    w.script.add(account_id, "cal-1", delta(ev(account_id, "e1", start=later)))

    w.sync.sync_all()

    (moved,) = meetings(w)
    assert moved.start_utc == later and moved.skipped is False
    assert moved.remind_state is RemindState.PENDING
    assert moved.snooze_until is None and moved.reminded_for_start_utc is None
    assert moved.marked_for_recording is False and moved.marked_by is MarkedBy.USER


def test_declined_in_one_account_and_accepted_in_another_stays(w: World) -> None:
    work = add_account(w, "work@example.com")
    home = add_account(w, "home@example.com")
    shared = "uid-shared@example.com"
    w.script.add(work, "cal-1", full(ev(work, "w1", key=shared)))
    w.script.add(home, "cal-1", full(ev(home, "h1", key=shared)))
    w.sync.sync_all()
    (meeting,) = meetings(w)
    assert {s.account_id for s in meeting.sources} == {work, home}

    w.script.add(work, "cal-1", delta(removed=("w1",)))  # declined at work
    w.sync.sync_all()

    (still,) = meetings(w)
    assert still.id == meeting.id and {s.account_id for s in still.sources} == {home}


# --- Daylight saving (Review Focus 4). ---


def test_a_meeting_across_a_dst_change_is_stored_as_one_instant(db: Database) -> None:
    """Berlin moves its clocks forward at 02:00 on 28 March 2027: 01:30+01:00 to 04:30+02:00
    lasts two hours, not three."""
    berlin = ZoneInfo("Europe/Berlin")
    start = datetime(2027, 3, 28, 1, 30, tzinfo=berlin)
    end = datetime(2027, 3, 28, 4, 30, tzinfo=berlin)
    h = harness(db)
    events = EventsVendor(
        [
            {
                "id": "dst-1",
                "title": SECRET_TITLE,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "ical_uid": "dst@example.com",
            }
        ]
    )
    h.vendor = events
    world = make_world(h, make_provider=h.make_provider)
    account_id = connect(h, world.accounts)
    h.now = datetime(2027, 3, 27, 9, 0, tzinfo=UTC)  # the token is refreshed first

    assert world.sync.sync_account(account_id)

    (meeting,) = h.store.list_meetings(h.now, h.now + timedelta(days=14))
    assert meeting.start_utc == datetime(2027, 3, 28, 0, 30, tzinfo=UTC)
    assert meeting.end_utc == datetime(2027, 3, 28, 2, 30, tzinfo=UTC)
    assert meeting.end_utc - meeting.start_utc == timedelta(hours=2)
    assert meeting.start_utc.astimezone(berlin).isoformat() == start.isoformat()


class EventsVendor(CalVendor):
    """`CalVendor` whose calendar cal-1 holds `items`, read in full with no position."""

    def __init__(self, items: list[dict[str, Any]]) -> None:
        super().__init__()
        self.items = items

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if path.startswith("/calendars/") and path.endswith("/events"):
            self.requests.append(request)
            if self.events_gate is not None:
                self.events_gate.pass_through()
            body = {"items": self.items, "removed": [], "next": None, "position": None}
            return httpx2.Response(200, json=body)
        return super().__call__(request)


# --- Pruning. ---


def test_meetings_ended_more_than_seven_days_ago_are_pruned(w: World) -> None:
    account_id = add_account(w)
    eight = ev(account_id, "eight", start=NOW - timedelta(days=8, hours=1))
    six = ev(account_id, "six", start=NOW - timedelta(days=6, hours=1))
    w.h.store.apply_events(account_id, "cal-1", [eight, six], [], replace_all=False, now=NOW)
    w.script.add(account_id, "cal-1", delta())  # nothing from the vendor

    report = w.sync.sync_all()

    assert timedelta(days=7) == PRUNE_AFTER
    assert keys(w) == {"uid-six"}
    assert report.changed is True and w.h.notifier.areas == ["agenda"]


# --- Failures, one account at a time. ---


@pytest.mark.parametrize(
    ("vendor_problem", "expected"),
    [
        (VendorProblem.ACCESS_REVOKED, AccountState.NEEDS_RECONNECT),
        (VendorProblem.ADMIN_CONSENT_REQUIRED, AccountState.ADMIN_APPROVAL_NEEDED),
        (VendorProblem.BLOCKED_BY_POLICY, AccountState.BLOCKED),
    ],
)
def test_a_rejected_account_shows_its_state_and_the_next_still_syncs(
    w: World, vendor_problem: VendorProblem, expected: AccountState
) -> None:
    revoked = add_account(w, "first@example.com")
    other = add_account(w, "second@example.com")
    w.script.add(revoked, "cal-1", problem(CredentialsRejected, vendor_problem))
    w.script.add(other, "cal-1", full(ev(other, "o1")))

    report = w.sync.sync_all()

    assert report == SyncReport(accounts_synced=1, accounts_failed=1, changed=True)
    assert state(w, revoked) is expected
    assert state(w, other) is AccountState.WORKING
    assert keys(w) == {"uid-o1"}
    assert sorted(w.h.notifier.areas) == ["accounts", "agenda"]


@pytest.mark.parametrize(
    "waiting",
    [AccountState.NEEDS_RECONNECT, AccountState.ADMIN_APPROVAL_NEEDED, AccountState.BLOCKED],
)
def test_an_account_waiting_for_the_user_is_not_retried(w: World, waiting: AccountState) -> None:
    account_id = add_account(w)
    w.h.store.set_state(account_id, waiting, NOW)

    report = w.sync.sync_all()

    assert w.script.calls == []
    assert report == SyncReport(
        accounts_synced=0, accounts_failed=0, changed=False, blocked_on_user=1
    )
    assert w.sync.sync_account(account_id) is False and w.script.calls == []


def test_a_reconnect_during_the_sync_wins_over_its_rejection(w: World) -> None:
    account_id = add_account(w)

    def reconnected_meanwhile(_call: Call) -> SyncResult:
        w.h.store.set_signed_in(
            account_id,
            client_id="client",
            authority=None,
            registration_source="own",
            now=NOW + timedelta(seconds=1),
        )
        raise problem(CredentialsRejected, VendorProblem.ACCESS_REVOKED)

    w.script.add(account_id, "cal-1", reconnected_meanwhile)

    w.sync.sync_all()

    assert state(w, account_id) is AccountState.WORKING


def test_an_outage_marks_the_account_unreachable_and_keeps_its_meetings(w: World) -> None:
    account_id = add_account(w)
    synced_once(w, account_id, ev(account_id, "e1"))
    w.script.add(account_id, "cal-1", problem(VendorUnreachable, VendorProblem.UNREACHABLE))

    report = w.sync.sync_all()

    assert report.accounts_failed == 1
    assert state(w, account_id) is AccountState.UNREACHABLE
    assert keys(w) == {"uid-e1"}
    assert calendar_of(w, account_id).position == "pos-1"
    assert w.h.notifier.areas == ["accounts"]

    w.h.notifier.areas.clear()
    w.h.now = NOW + timedelta(minutes=5)
    assert w.sync.sync_all().accounts_synced == 1  # retried, and back to working
    assert state(w, account_id) is AccountState.WORKING
    assert w.h.notifier.areas == ["accounts"]


def test_a_vendor_failure_leaves_the_account_working_and_tries_its_other_calendars(
    w: World,
) -> None:
    account_id = add_account(w, calendars=("cal-1", "cal-2"))
    w.script.add(account_id, "cal-1", problem(VendorFailed, VendorProblem.OTHER))
    w.script.add(account_id, "cal-2", full(ev(account_id, "c2", calendar_id="cal-2")))

    report = w.sync.sync_all()

    assert report == SyncReport(accounts_synced=0, accounts_failed=1, changed=True)
    assert [c.calendar_id for c in w.script.calls] == ["cal-1", "cal-2"]
    assert state(w, account_id) is AccountState.WORKING
    assert keys(w) == {"uid-c2"}


def test_a_long_retry_delay_is_honoured(w: World) -> None:
    account_id = add_account(w)
    w.script.add(
        account_id,
        "cal-1",
        problem(VendorUnreachable, VendorProblem.RATE_LIMITED, retry_after=600),
    )
    w.sync.sync_all()
    assert len(w.script.calls) == 1

    w.h.now = NOW + timedelta(minutes=5)
    assert w.sync.sync_all() == SyncReport(0, 0, False)
    assert len(w.script.calls) == 1

    w.h.now = NOW + timedelta(minutes=10)
    assert w.sync.sync_all().accounts_synced == 1
    assert len(w.script.calls) == 2


def test_a_huge_retry_delay_is_capped_at_an_hour(w: World) -> None:
    account_id = add_account(w)
    w.script.add(
        account_id,
        "cal-1",
        problem(VendorUnreachable, VendorProblem.RATE_LIMITED, retry_after=1e300),
    )
    w.sync.sync_all()

    w.h.now = NOW + MAX_RETRY_DELAY - timedelta(seconds=1)
    assert w.sync.sync_all() == SyncReport(0, 0, False)
    w.h.now = NOW + MAX_RETRY_DELAY
    assert w.sync.sync_all().accounts_synced == 1
    assert timedelta(hours=1) == MAX_RETRY_DELAY


def test_an_unexpected_error_of_one_account_does_not_stop_the_next(w: World) -> None:
    broken = add_account(w, "first@example.com")
    other = add_account(w, "second@example.com")
    w.script.add(broken, "cal-1", RuntimeError("boom"))
    w.script.add(other, "cal-1", full(ev(other, "o1")))

    report = w.sync.sync_all()

    assert report == SyncReport(accounts_synced=1, accounts_failed=1, changed=True)
    assert state(w, broken) is AccountState.WORKING


def test_an_account_of_an_unknown_vendor_fails_without_a_state(w: World) -> None:
    account_id = add_account(w, vendor_id="gone-vendor")

    report = w.sync.sync_all()

    assert report == SyncReport(accounts_synced=0, accounts_failed=1, changed=False)
    assert w.script.calls == [] and state(w, account_id) is AccountState.WORKING


def test_an_account_watching_nothing_syncs_without_a_read(w: World) -> None:
    account_id = add_account(w)
    w.h.store.set_watched(account_id, [])

    assert w.sync.sync_all() == SyncReport(1, 0, False)

    assert w.script.calls == []
    account = w.h.store.get_account(account_id)
    assert account is not None and account.last_sync_at == NOW


def test_an_account_being_removed_is_skipped(w: World) -> None:
    account_id = add_account(w)
    w.h.store.set_removing(account_id)

    assert w.sync.sync_all() == SyncReport(0, 0, False)
    assert w.sync.sync_account(account_id) is False
    assert w.sync.sync_account("no-such-account") is False
    assert w.script.calls == []


def test_a_raising_notifier_does_not_fail_the_sync(w: World) -> None:
    account_id = add_account(w)
    w.h.notifier.error = RuntimeError("no listener")
    w.script.add(account_id, "cal-1", full(ev(account_id, "e1")))

    assert w.sync.sync_all() == SyncReport(1, 0, True)
    assert keys(w) == {"uid-e1"}


# --- Cancelling and running once at a time. ---


def test_cancelling_stops_between_calendars_and_before_writing_a_read(w: World) -> None:
    account_id = add_account(w, calendars=("cal-1", "cal-2"))
    cancelled = threading.Event()

    def cancel_during(_call: Call) -> SyncResult:
        cancelled.set()
        return full(ev(account_id, "c1"))

    w.script.add(account_id, "cal-1", cancel_during)

    report = w.sync.sync_all(cancelled)

    assert [c.calendar_id for c in w.script.calls] == ["cal-1"]
    # A read that ends after the cancel is not written: the run stops before any write.
    assert keys(w) == set() and calendar_of(w, account_id).position is None
    assert report == SyncReport(0, 0, False)
    account = w.h.store.get_account(account_id)
    assert account is not None and account.last_sync_at is None


def test_cancelling_before_the_run_reads_nothing(w: World) -> None:
    account_id = add_account(w)
    cancelled = threading.Event()
    cancelled.set()

    assert w.sync.sync_all(cancelled) == SyncReport(0, 0, False, not_tried=1)
    assert w.sync.sync_account(account_id, cancelled) is False
    assert w.script.calls == []


def test_cancelling_stops_between_accounts(w: World) -> None:
    first = add_account(w, "first@example.com")
    add_account(w, "second@example.com")
    cancelled = threading.Event()

    def cancel_during(_call: Call) -> SyncResult:
        cancelled.set()
        return delta()

    w.script.add(first, "cal-1", cancel_during)

    w.sync.sync_all(cancelled)

    assert [c.account_id for c in w.script.calls] == [first]


def test_a_second_sync_of_a_busy_account_does_nothing(w: World) -> None:
    account_id = add_account(w)
    entered, release = threading.Event(), threading.Event()

    def blocked(_call: Call) -> SyncResult:
        entered.set()
        assert release.wait(5)
        return full(ev(account_id, "e1"))

    w.script.add(account_id, "cal-1", blocked)
    results: list[bool] = []
    runner = threading.Thread(target=lambda: results.append(w.sync.sync_account(account_id)))
    runner.start()
    assert entered.wait(5)

    assert w.sync.sync_account(account_id) is False
    assert w.sync.sync_all() == SyncReport(0, 0, False)
    assert len(w.script.calls) == 1

    release.set()
    runner.join(5)
    assert results == [True]
    assert w.sync.sync_account(account_id) is False  # free again: an empty delta
    assert len(w.script.calls) == 2


# --- An account removed while its sync runs (Review Focus 3). ---


def test_an_account_removed_mid_sync_gets_nothing_written_back(db: Database) -> None:
    h = harness(db)
    world = make_world(h, make_provider=h.make_provider)
    account_id = connect(h, world.accounts)
    vendor = h.vendor
    assert isinstance(vendor, CalVendor)
    vendor.events_gate = Gate()
    h.notifier.areas.clear()
    reports: list[SyncReport] = []
    runner = threading.Thread(target=lambda: reports.append(world.sync.sync_all()))
    runner.start()
    assert vendor.events_gate.entered.wait(5)

    world.accounts.remove(account_id)
    vendor.events_gate.release.set()
    runner.join(5)

    assert reports == [SyncReport(0, 0, False)]
    assert h.store.list_meetings(NOW - timedelta(days=1), NOW + timedelta(days=15)) == []
    assert h.store.list_accounts() == [] and h.store.list_calendars(account_id) == []
    assert vault_names(h, account_id) == [None, None, None]
    assert h.notifier.areas == ["accounts", "agenda"]  # the removal's own announcement only


# --- Logs (never titles, links, positions, calendar ids or vendor text). ---


def test_logs_hold_counts_and_states_only(w: World, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    good = add_account(w, "first@example.com", calendars=(SECRET_CALENDAR,))
    bad = add_account(w, "second@example.com", calendars=(SECRET_CALENDAR,))
    w.script.add(
        good,
        SECRET_CALENDAR,
        full(ev(good, "e1", calendar_id=SECRET_CALENDAR), position=SECRET_POSITION),
        delta(ev(good, "e1", calendar_id=SECRET_CALENDAR, title="SECRET-TITLE-2")),
    )
    w.script.add(bad, SECRET_CALENDAR, problem(CredentialsRejected, VendorProblem.ACCESS_REVOKED))

    w.sync.sync_all()
    w.sync.sync_all()

    text = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("scribe"))
    assert text  # it does log
    for secret in (
        SECRET_TITLE,
        "SECRET-URL",
        SECRET_POSITION,
        SECRET_CALENDAR,
        "first@example.com",
        "second@example.com",
        "org@example.com",
        "The vendor did not answer",
    ):
        assert secret not in text


def test_no_state_is_written_while_the_stored_data_is_replaced(w: World) -> None:
    account_id = add_account(w)
    w.script.add(account_id, "cal-1", problem(CredentialsRejected, VendorProblem.ACCESS_REVOKED))

    with w.accounts.paused():
        report = w.sync.sync_all()

    assert report.accounts_failed == 1
    assert state(w, account_id) is AccountState.WORKING
    assert w.h.notifier.areas == []


# --- Auto-record (meeting-reminders: auto-record only marks). ---


@dataclass
class AutoRecordSpy:
    calls: list[tuple[str, frozenset[str]]] = field(default_factory=lambda: [])
    error: Exception | None = None
    seen_before: list[int] = field(default_factory=lambda: [])
    count: Callable[[], int] = lambda: 0

    def apply_auto_record(self, meeting_ids: Any) -> None:
        self.calls.append(("apply", frozenset(meeting_ids)))
        self.seen_before.append(self.count())
        if self.error is not None:
            raise self.error


def test_sync_hands_the_changed_meetings_to_auto_record_once_after_the_write(
    h: Harness, script: Script
) -> None:
    spy = AutoRecordSpy()
    w = make_world(h, script, auto_record=spy)
    spy.count = lambda: len(meetings(w))
    account_id = add_account(w)
    script.add(account_id, "cal-1", full(ev(account_id, "e1"), ev(account_id, "e2")))

    w.sync.sync_all()

    ((_, ids),) = spy.calls
    assert ids == {m.id for m in meetings(w)} and len(ids) == 2
    assert spy.seen_before == [2]  # the meetings were already written

    w.script.add(account_id, "cal-1", delta(position="pos-3"))  # nothing changed
    w.sync.sync_all()
    assert len(spy.calls) == 1


def test_a_failing_auto_record_does_not_fail_the_sync(
    h: Harness, script: Script, caplog: pytest.LogCaptureFixture
) -> None:
    spy = AutoRecordSpy(error=RuntimeError(SECRET_TITLE))
    w = make_world(h, script, auto_record=spy)
    account_id = add_account(w)
    script.add(account_id, "cal-1", full(ev(account_id, "e1")))

    report = w.sync.sync_all()

    assert report == SyncReport(accounts_synced=1, accounts_failed=0, changed=True)
    assert keys(w) == {"uid-e1"} and calendar_of(w, account_id).position == "pos-1"
    assert SECRET_TITLE not in caplog.text


# --- Text the database cannot store. ---


class SurrogateVendor(CalVendor):
    """`CalVendor` whose cal-1 event has a lone surrogate in its title and organiser."""

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if path == "/calendars/cal-1/events":
            self.requests.append(request)
            item = {
                "id": "cal-1-e1",
                "title": "Stand\ud800up",
                "organiser_name": "Org\udfff",
                "start": SOON.isoformat(),
                "end": (SOON + timedelta(minutes=30)).isoformat(),
                "ical_uid": "surrogate-uid",
            }
            body = {"items": [item], "removed": [], "next": None, "position": None}
            # Escaped as JSON does on the wire (`json=` would refuse to encode the surrogate).
            return httpx2.Response(200, content=json.dumps(body).encode())
        return super().__call__(request)


def test_a_lone_surrogate_in_a_title_is_stored_replaced_and_the_sync_carries_on(
    db: Database,
) -> None:
    h = harness(db)
    h.vendor = SurrogateVendor()
    world = make_world(h, make_provider=h.make_provider)
    first = connect(h, world.accounts, "first@example.com")
    second = connect(h, world.accounts, "second@example.com")
    world.accounts.watch(first, ["cal-1", "cal-2"])
    h.now = NOW

    report = world.sync.sync_all()

    assert report.accounts_synced == 2 and report.accounts_failed == 0
    stored = h.store.list_meetings(NOW - timedelta(days=1), NOW + timedelta(days=14))
    titles = {m.title for m in stored}
    assert "Stand\ufffdup" in titles
    assert any(m.organiser_name == "Org\ufffd" for m in stored)
    assert {"cal-2-uid"} <= {m.dedupe_key.removesuffix("|") for m in stored}
    for account_id in (first, second):
        account = h.store.get_account(account_id)
        assert account is not None and account.last_sync_at is not None
        assert account.state is AccountState.WORKING


# --- Accounts that hang do not starve the others. ---


def test_accounts_not_reached_before_a_timeout_go_first_in_the_next_run(
    w: World, caplog: pytest.LogCaptureFixture
) -> None:
    first = add_account(w, "first@example.com")
    second = add_account(w, "second@example.com")
    third = add_account(w, "third@example.com")
    timed_out = threading.Event()

    def hang_until_the_job_times_out(_call: Call) -> SyncResult:
        timed_out.set()  # the job's timer fires while this account's vendor hangs
        raise problem(VendorUnreachable, VendorProblem.UNREACHABLE)

    w.script.add(first, "cal-1", problem(VendorUnreachable, VendorProblem.UNREACHABLE))
    w.script.add(second, "cal-1", hang_until_the_job_times_out)
    caplog.set_level(logging.INFO)

    report = w.sync.sync_all(timed_out)

    assert [c.account_id for c in w.script.calls] == [first, second]
    assert report.not_tried == 1
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert [r.getMessage() for r in warnings] == [
        "Calendar sync stopped early: 1 of 3 accounts not tried."
    ]

    w.script.calls.clear()
    w.sync.sync_all()

    assert [c.account_id for c in w.script.calls] == [third, first, second]


def test_accounts_are_tried_least_recently_tried_first(w: World) -> None:
    first = add_account(w, "first@example.com")
    second = add_account(w, "second@example.com")
    w.sync.sync_account(first)

    w.sync.sync_all()

    assert [c.account_id for c in w.script.calls] == [first, second, first]


def test_a_builtin_account_without_a_holder_value_needs_reconnect_through_sync_and_listing(
    db: Database,
) -> None:
    h = Harness(db, builtins=fake_builtins({}))
    account = h.store.add_account(
        vendor_id="microsoft",
        address="person@example.com",
        display_name="Person",
        client_id="",
        authority=None,
        registration_source="builtin",
        now=NOW - timedelta(days=1),
    )
    h.store.replace_calendars(account.id, [CalendarInfo("cal-1", "cal-1", True)])
    h.store.set_watched(account.id, ["cal-1"])
    h.secrets.save_tokens(account.id, StoredTokens("old-access", "old-refresh", NOW))
    w = make_world(h, make_provider=h.make_provider, vendors=(MICROSOFT,))

    report = w.sync.sync_all()

    assert report.accounts_failed == 1
    assert state(w, account.id) is AccountState.NEEDS_RECONNECT
    assert h.vendor.requests == []
    (view,) = w.accounts.accounts()
    assert view.state_text == BUILTIN_MISSING_TEXT
