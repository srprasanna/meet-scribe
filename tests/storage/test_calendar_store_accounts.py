"""The calendar store's accounts and watched calendars against a real database."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import insert, select, update

from scribe.core.calendar_types import AccountState, CalendarInfo
from scribe.storage.calendar import AccountExists, CalendarStore
from scribe.storage.database import Database
from scribe.storage.models import (
    CalendarAccountRow,
    MeetingRow,
    MeetingSourceRow,
    WatchedCalendarRow,
)
from tests.storage.helpers import opened

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
PRIMARY = CalendarInfo("p", "Calendar", True)
EXTRA = CalendarInfo("x", "Team", False)
OTHER = CalendarInfo("o", "Other", False)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = opened(tmp_path)
    yield database
    database.close()


@pytest.fixture
def store(db: Database) -> CalendarStore:
    return CalendarStore(db)


def _add(store: CalendarStore, address: str = "a@example.com", vendor: str = "microsoft"):
    return store.add_account(
        vendor_id=vendor,
        address=address,
        display_name="A",
        client_id="client",
        authority="common",
        registration_source="own",
        now=NOW,
    )


def _meeting(db: Database, meeting_id: str, sources: list[tuple[str, str, str]]) -> None:
    """A meeting supplied by (account, calendar, event) sources, through SQLAlchemy Core."""
    with db.session() as session:
        session.execute(
            insert(MeetingRow).values(
                id=meeting_id,
                ical_uid=None,
                dedupe_key=meeting_id,
                join_key="",
                start_utc="2026-12-15T10:00:00.000000+00:00",
                end_utc="2026-12-15T11:00:00.000000+00:00",
                title="t",
                organiser_name="",
                organiser_address="",
                series_key=None,
                platform="none",
                join_url=None,
                marked_for_recording=False,
                marked_by="user",
                skipped=False,
                remind_state="pending",
                reminded_for_start_utc=None,
                snooze_until=None,
                updated_at="2026-12-14T12:00:00.000000+00:00",
            )
        )
        for account, calendar, event in sources:
            session.execute(
                insert(MeetingSourceRow).values(
                    meeting_id=meeting_id,
                    account_id=account,
                    calendar_id=calendar,
                    event_id=event,
                    etag=None,
                )
            )


def _meeting_ids(db: Database) -> set[str]:
    with db.session() as session:
        return set(session.scalars(select(MeetingRow.id)))


def test_add_then_list(store: CalendarStore) -> None:
    account = _add(store)
    assert len(account.id) == 32
    assert (account.vendor_id, account.address, account.authority) == (
        "microsoft",
        "a@example.com",
        "common",
    )
    assert account.state is AccountState.WORKING
    assert account.state_changed_at == NOW
    assert account.last_sync_at is None and account.removing is False
    assert store.list_accounts() == [account]
    assert store.get_account(account.id) == account
    assert store.get_account("nope") is None


def test_same_address_other_case_exists(store: CalendarStore) -> None:
    first = _add(store, "A@Example.com")
    with pytest.raises(AccountExists) as raised:
        _add(store, "a@example.COM")
    assert raised.value.existing == first
    assert store.find_account("microsoft", "a@EXAMPLE.com") == first
    assert store.find_account("google", "a@example.com") is None
    assert len(store.list_accounts()) == 1


def test_two_accounts_of_one_vendor_coexist(store: CalendarStore) -> None:
    a, b = _add(store, "a@example.com"), _add(store, "b@example.com")
    assert a.id != b.id
    assert [x.id for x in store.list_accounts()] == [a.id, b.id]
    assert _add(store, "a@example.com", vendor="google").vendor_id == "google"


def test_state_last_sync_and_removing(store: CalendarStore) -> None:
    account = _add(store)
    later = NOW + timedelta(minutes=5)
    store.set_state(account.id, AccountState.NEEDS_RECONNECT, later)
    store.set_last_sync(account.id, later)
    store.set_removing(account.id)
    [seen] = store.list_accounts()
    assert seen.state is AccountState.NEEDS_RECONNECT
    assert seen.state_changed_at == seen.last_sync_at == later
    assert seen.removing is True


def test_non_utc_time_round_trips_as_the_same_instant(store: CalendarStore) -> None:
    zone = timezone(timedelta(hours=5, minutes=30))
    local = datetime(2026, 12, 14, 17, 30, tzinfo=zone)
    account = _add(store)
    store.set_last_sync(account.id, local)
    seen = store.get_account(account.id)
    assert seen is not None and seen.last_sync_at is not None
    assert seen.last_sync_at == local == NOW
    assert seen.last_sync_at.utcoffset() == timedelta(0)


def test_naive_time_is_refused(store: CalendarStore) -> None:
    account = _add(store)
    with pytest.raises(ValueError, match="timezone-aware"):
        store.set_last_sync(account.id, datetime(2026, 12, 14, 12, 0))


def test_bad_state_in_a_row_fails_loudly(db: Database, store: CalendarStore) -> None:
    account = _add(store)
    with db.session() as session:
        session.execute(update(CalendarAccountRow).values(state="bogus"))
    with pytest.raises(ValidationError):
        store.get_account(account.id)
    with pytest.raises(ValidationError):
        store.list_accounts()


def test_first_replace_watches_only_the_primary(store: CalendarStore) -> None:
    account = _add(store)
    assert store.replace_calendars(account.id, [PRIMARY, EXTRA]) == []
    seen = {c.calendar_id: c for c in store.list_calendars(account.id)}
    assert seen["p"].watched is True and seen["p"].is_primary is True
    assert seen["x"].watched is False
    assert seen["p"].position is None and seen["p"].synced_through is None
    assert seen["p"].position_kind is None and seen["x"].position_kind is None


def test_second_replace_keeps_choices_and_drops_vanished(store: CalendarStore) -> None:
    account = _add(store)
    store.replace_calendars(account.id, [PRIMARY, EXTRA, OTHER])
    store.set_watched(account.id, ["p", "x"])
    store.set_position(account.id, "x", "tok", "delta", NOW)
    dropped = store.replace_calendars(account.id, [PRIMARY, EXTRA, CalendarInfo("n", "New", False)])
    assert dropped == ["o"]
    seen = {c.calendar_id: c for c in store.list_calendars(account.id)}
    assert set(seen) == {"p", "x", "n"}
    assert seen["x"].watched is True and seen["x"].position == "tok"
    assert seen["x"].position_kind == "delta" and seen["x"].synced_through == NOW
    assert seen["n"].watched is False


def test_set_position_none_clears(store: CalendarStore) -> None:
    account = _add(store)
    store.replace_calendars(account.id, [PRIMARY])
    store.set_position(account.id, "p", "tok", "delta", NOW)
    store.set_position(account.id, "p", None, None, None)
    [cal] = store.list_calendars(account.id)
    assert (cal.position, cal.position_kind, cal.synced_through) == (None, None, None)


def test_set_position_kind_reads_back(store: CalendarStore) -> None:
    account = _add(store)
    store.replace_calendars(account.id, [PRIMARY])
    store.set_position(account.id, "p", "token", "delta", NOW)
    [cal] = store.list_calendars(account.id)
    assert (cal.position, cal.position_kind, cal.synced_through) == ("token", "delta", NOW)


def test_unwatching_deletes_only_meetings_with_no_other_source(
    db: Database, store: CalendarStore
) -> None:
    account = _add(store)
    store.replace_calendars(account.id, [PRIMARY, EXTRA])
    store.set_watched(account.id, ["p", "x"])
    a = account.id
    _meeting(db, "only-x", [(a, "x", "e1")])
    _meeting(db, "both", [(a, "x", "e2"), (a, "p", "e2")])
    _meeting(db, "only-p", [(a, "p", "e3")])
    assert store.set_watched(a, ["p"]) == ["only-x"]
    assert _meeting_ids(db) == {"both", "only-p"}
    with db.session() as session:
        left = set(
            session.execute(select(MeetingSourceRow.meeting_id, MeetingSourceRow.calendar_id))
        )
    assert left == {("both", "p"), ("only-p", "p")}
    assert {c.calendar_id for c in store.list_calendars(a) if c.watched} == {"p"}


def test_watching_more_changes_nothing_else(db: Database, store: CalendarStore) -> None:
    account = _add(store)
    store.replace_calendars(account.id, [PRIMARY, EXTRA])
    _meeting(db, "m", [(account.id, "p", "e")])
    assert store.set_watched(account.id, ["p", "x"]) == []
    assert _meeting_ids(db) == {"m"}


def test_replace_dropping_a_calendar_removes_its_sources(
    db: Database, store: CalendarStore
) -> None:
    account = _add(store)
    store.replace_calendars(account.id, [PRIMARY, EXTRA])
    _meeting(db, "m", [(account.id, "x", "e")])
    assert store.replace_calendars(account.id, [PRIMARY]) == ["x"]
    assert _meeting_ids(db) == set()


def test_delete_account_returns_lost_meetings_and_keeps_shared(
    db: Database, store: CalendarStore
) -> None:
    a, b = _add(store, "a@example.com"), _add(store, "b@example.com")
    for acc in (a, b):
        store.replace_calendars(acc.id, [PRIMARY])
    _meeting(db, "mine", [(a.id, "p", "e1")])
    _meeting(db, "shared", [(a.id, "p", "e2"), (b.id, "p", "e2")])
    _meeting(db, "theirs", [(b.id, "p", "e3")])
    assert store.delete_account(a.id) == ["mine"]
    assert _meeting_ids(db) == {"shared", "theirs"}
    assert store.get_account(a.id) is None
    assert store.list_calendars(a.id) == []
    with db.session() as session:
        assert set(session.scalars(select(MeetingSourceRow.account_id))) == {b.id}
        assert set(session.scalars(select(WatchedCalendarRow.account_id))) == {b.id}
    assert store.delete_account(a.id) == []


def test_unwatched_calendar_listing_is_ordered_and_scoped(store: CalendarStore) -> None:
    a, b = _add(store, "a@example.com"), _add(store, "b@example.com")
    store.replace_calendars(a.id, [EXTRA, PRIMARY])
    store.replace_calendars(b.id, [OTHER])
    assert [c.calendar_id for c in store.list_calendars(a.id)] == ["p", "x"]  # primary first
    assert [c.calendar_id for c in store.list_calendars(b.id)] == ["o"]


def test_an_account_can_be_added_with_a_chosen_id(store: CalendarStore) -> None:
    acc = store.add_account(
        account_id="0123456789abcdef0123456789abcdef",
        vendor_id="google",
        address="a@example.com",
        display_name="A",
        client_id="client",
        authority=None,
        registration_source="own",
        now=NOW,
    )
    assert acc.id == "0123456789abcdef0123456789abcdef"
    assert store.get_account(acc.id) == acc


def test_a_new_sign_in_sets_registration_and_state_together(store: CalendarStore) -> None:
    acc = _add(store)
    store.set_state(acc.id, AccountState.BLOCKED, NOW)
    later = NOW + timedelta(minutes=1)
    store.set_signed_in(
        acc.id, client_id="client-2", authority=None, registration_source="own", now=later
    )
    again = store.get_account(acc.id)
    assert again is not None
    assert (again.client_id, again.authority, again.state) == (
        "client-2",
        None,
        AccountState.WORKING,
    )
    assert again.state_changed_at == later


def test_calendars_of_an_unknown_or_removing_account_are_not_written(
    store: CalendarStore,
) -> None:
    assert store.replace_calendars("f" * 32, [PRIMARY]) == []
    assert store.list_calendars("f" * 32) == []
    account = _add(store)
    store.replace_calendars(account.id, [PRIMARY])
    store.set_removing(account.id)
    assert store.replace_calendars(account.id, [PRIMARY, EXTRA]) == []
    assert [c.calendar_id for c in store.list_calendars(account.id)] == ["p"]


def test_rewatching_a_calendar_forgets_its_position(store: CalendarStore) -> None:
    account = _add(store)
    store.replace_calendars(account.id, [PRIMARY, EXTRA])
    store.set_watched(account.id, ["p", "x"])
    store.set_position(account.id, "x", "tok", "delta", NOW)
    store.set_watched(account.id, ["p"])
    store.set_watched(account.id, ["p", "x"])
    seen = {c.calendar_id: c for c in store.list_calendars(account.id)}
    assert (seen["x"].position, seen["x"].position_kind, seen["x"].synced_through) == (
        None,
        None,
        None,
    )
    assert seen["x"].watched


def test_unwatching_keeps_the_position_of_calendars_still_watched(store: CalendarStore) -> None:
    account = _add(store)
    store.replace_calendars(account.id, [PRIMARY, EXTRA])
    store.set_watched(account.id, ["p", "x"])
    store.set_position(account.id, "p", "tok", "delta", NOW)
    store.set_watched(account.id, ["p"])
    seen = {c.calendar_id: c for c in store.list_calendars(account.id)}
    assert (seen["p"].position, seen["p"].position_kind, seen["p"].synced_through) == (
        "tok",
        "delta",
        NOW,
    )


def test_the_position_of_an_unwatched_calendar_is_not_written(store: CalendarStore) -> None:
    account = _add(store)
    store.replace_calendars(account.id, [PRIMARY, EXTRA])  # "x" is not watched
    store.set_position(account.id, "x", "tok", "delta", NOW)
    seen = {c.calendar_id: c for c in store.list_calendars(account.id)}
    assert (seen["x"].position, seen["x"].position_kind, seen["x"].synced_through) == (
        None,
        None,
        None,
    )
    store.set_removing(account.id)
    store.set_position(account.id, "p", "tok", "delta", NOW)
    assert store.list_calendars(account.id)[0].position is None
