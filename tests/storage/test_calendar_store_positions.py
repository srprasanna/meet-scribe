"""Compare-and-set of a calendar's sync position (design D6).

A sync reads from the position it found, then writes what it read and the new position. If the
stored position changed meanwhile (the calendar was unwatched, which clears it, and watched again),
what the sync read is stale: nothing of it may be written, or a delta from before the unwatch would
replace the cleared position and the re-watched calendar would never be read in full.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scribe.core.calendar_types import (
    CalendarInfo,
    ChangeSummary,
    NewPosition,
    Platform,
    SourceEvent,
    WatchedCalendar,
)
from scribe.storage.calendar import CalendarStore
from scribe.storage.database import Database
from tests.storage.helpers import opened

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
START = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)
LATER = NOW + timedelta(days=14)
ACCOUNT = "acc"
CAL = "cal"


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = opened(tmp_path)
    yield database
    database.close()


@pytest.fixture
def store(db: Database) -> CalendarStore:
    calendar = CalendarStore(db)
    calendar.add_account(
        account_id=ACCOUNT,
        vendor_id="microsoft",
        address="a@example.com",
        display_name="A",
        client_id="client",
        authority=None,
        registration_source="own",
        now=NOW,
    )
    calendar.replace_calendars(ACCOUNT, [CalendarInfo(CAL, "Calendar", True)])
    return calendar


def _event(event_id: str = "e1", key: str = "uid-1") -> SourceEvent:
    return SourceEvent(
        account_id=ACCOUNT,
        calendar_id=CAL,
        event_id=event_id,
        etag=None,
        ical_uid=key,
        series_key=key,
        dedupe_key=key,
        title="Standup",
        start=START,
        end=START + timedelta(hours=1),
        organiser_name="Org",
        organiser_address="org@example.com",
        platform=Platform.NONE,
        join_url=None,
    )


def _calendar(store: CalendarStore) -> WatchedCalendar:
    (calendar,) = store.list_calendars(ACCOUNT)
    return calendar


def _keys(store: CalendarStore) -> list[str]:
    meetings = store.list_meetings(START - timedelta(days=1), START + timedelta(days=1))
    return [m.dedupe_key for m in meetings]


# --- set_position. ---


def test_set_position_without_an_expected_one_writes_as_before(store: CalendarStore) -> None:
    assert store.set_position(ACCOUNT, CAL, "tok", "delta", NOW) is True
    assert store.set_position(ACCOUNT, CAL, "tok-2", "delta", NOW) is True
    assert _calendar(store).position == "tok-2"


def test_set_position_writes_when_the_stored_one_is_the_expected_one(
    store: CalendarStore,
) -> None:
    store.set_position(ACCOUNT, CAL, "tok", "delta", NOW)
    assert store.set_position(ACCOUNT, CAL, "tok-2", "delta", LATER, expected_position="tok")
    calendar = _calendar(store)
    assert (calendar.position, calendar.synced_through) == ("tok-2", LATER)


def test_set_position_writes_nothing_when_the_stored_one_changed(store: CalendarStore) -> None:
    store.set_position(ACCOUNT, CAL, "tok-other", "delta", NOW)
    written = store.set_position(ACCOUNT, CAL, "tok-2", "delta", LATER, expected_position="tok")
    assert written is False
    calendar = _calendar(store)
    assert (calendar.position, calendar.synced_through) == ("tok-other", NOW)


def test_an_expected_none_matches_only_a_cleared_position(store: CalendarStore) -> None:
    store.set_position(ACCOUNT, CAL, "tok", "delta", NOW)
    assert not store.set_position(ACCOUNT, CAL, "tok-2", "delta", NOW, expected_position=None)
    store.set_position(ACCOUNT, CAL, None, None, None)
    assert store.set_position(ACCOUNT, CAL, "tok-2", "delta", NOW, expected_position=None)
    assert _calendar(store).position == "tok-2"


def test_set_position_of_an_unwatched_calendar_reports_nothing_written(
    store: CalendarStore,
) -> None:
    store.set_watched(ACCOUNT, [])
    assert store.set_position(ACCOUNT, CAL, "tok", "delta", NOW) is False
    assert store.set_position(ACCOUNT, CAL, "tok", "delta", NOW, expected_position=None) is False


# --- apply_events with a position. ---


def test_events_and_their_position_are_written_together(store: CalendarStore) -> None:
    summary = store.apply_events(
        ACCOUNT,
        CAL,
        [_event()],
        [],
        replace_all=True,
        window_start=NOW,
        now=NOW,
        expected_position=None,
        position=NewPosition("tok", "delta", through=LATER),
    )
    assert summary.changed and _keys(store) == ["uid-1"]
    calendar = _calendar(store)
    assert (calendar.position, calendar.position_kind, calendar.synced_through) == (
        "tok",
        "delta",
        LATER,
    )


def test_a_position_without_a_through_keeps_the_stored_one(store: CalendarStore) -> None:
    store.set_position(ACCOUNT, CAL, "tok", "delta", LATER)
    store.apply_events(
        ACCOUNT,
        CAL,
        [_event()],
        [],
        replace_all=False,
        now=NOW,
        expected_position="tok",
        position=NewPosition("tok-2", "delta"),
    )
    calendar = _calendar(store)
    assert (calendar.position, calendar.synced_through) == ("tok-2", LATER)


def test_events_without_a_new_position_keep_the_stored_one(store: CalendarStore) -> None:
    store.set_position(ACCOUNT, CAL, "tok", "delta", LATER)
    summary = store.apply_events(
        ACCOUNT, CAL, [_event()], [], replace_all=False, now=NOW, expected_position="tok"
    )
    assert summary.changed
    calendar = _calendar(store)
    assert (calendar.position, calendar.synced_through) == ("tok", LATER)


def test_a_stale_read_writes_neither_its_events_nor_its_position(store: CalendarStore) -> None:
    store.set_position(ACCOUNT, CAL, "tok-newer", "delta", LATER)
    summary = store.apply_events(
        ACCOUNT,
        CAL,
        [_event()],
        [],
        replace_all=False,
        now=NOW,
        expected_position="tok",
        position=NewPosition("tok-2", "delta", through=NOW),
    )
    assert summary == ChangeSummary()
    assert _keys(store) == []
    calendar = _calendar(store)
    assert (calendar.position, calendar.synced_through) == ("tok-newer", LATER)


def test_a_delta_read_before_an_unwatch_cannot_overwrite_the_cleared_position(
    store: CalendarStore,
) -> None:
    """The race: a sync reads from `tok`; the user unwatches (clearing it) and watches again;
    the sync then writes. The re-watched calendar must still be read in full next time."""
    store.apply_events(
        ACCOUNT, CAL, [_event("e1", "k1")], [], replace_all=True, window_start=NOW, now=NOW
    )
    store.set_position(ACCOUNT, CAL, "tok", "delta", LATER)
    store.set_watched(ACCOUNT, [])
    store.set_watched(ACCOUNT, [CAL])
    summary = store.apply_events(
        ACCOUNT,
        CAL,
        [_event("e2", "k2")],
        [],
        replace_all=False,
        now=NOW,
        expected_position="tok",
        position=NewPosition("tok-2", "delta"),
    )
    assert summary == ChangeSummary()
    assert _keys(store) == []
    calendar = _calendar(store)
    assert (calendar.position, calendar.synced_through, calendar.watched) == (None, None, True)


def test_a_replace_all_of_a_stale_read_deletes_nothing(store: CalendarStore) -> None:
    store.apply_events(
        ACCOUNT, CAL, [_event("e1", "k1")], [], replace_all=True, window_start=NOW, now=NOW
    )
    store.set_position(ACCOUNT, CAL, "tok-newer", "delta", LATER)
    summary = store.apply_events(
        ACCOUNT, CAL, [], [], replace_all=True, window_start=NOW, now=NOW, expected_position=None
    )
    assert summary == ChangeSummary()
    assert _keys(store) == ["k1"]
