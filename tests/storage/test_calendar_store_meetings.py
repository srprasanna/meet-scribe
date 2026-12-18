"""The calendar store's merged meetings and their sources against a real database."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, update

from scribe.core.calendar_types import (
    CalendarInfo,
    ChangeSummary,
    MarkedBy,
    Platform,
    RemindState,
    SourceEvent,
)
from scribe.storage.calendar import CalendarStore
from scribe.storage.database import Database
from scribe.storage.models import MeetingRow, MeetingSourceRow
from tests.storage.helpers import opened

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
START = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)
LATER = START + timedelta(hours=3)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = opened(tmp_path)
    yield database
    database.close()


ACCOUNTS = ("acc1", "a1", "a2", "a3")
CALENDARS = (CalendarInfo("cal", "Calendar", True), CalendarInfo("cal2", "Team", False))
"""The accounts and calendars the tests' events come from, all watched: a store writes no event
of an unknown account or of a calendar that is not watched."""


@pytest.fixture
def store(db: Database) -> CalendarStore:
    calendar = CalendarStore(db)
    for account_id in ACCOUNTS:
        calendar.add_account(
            account_id=account_id,
            vendor_id="microsoft",
            address=f"{account_id}@example.com",
            display_name=account_id,
            client_id="client",
            authority=None,
            registration_source="own",
            now=NOW,
        )
        calendar.replace_calendars(account_id, CALENDARS)
        calendar.set_watched(account_id, [c.id for c in CALENDARS])
    return calendar


def _event(
    event_id: str = "e1",
    *,
    account: str = "acc1",
    calendar: str = "cal",
    key: str = "uid-1",
    start: datetime = START,
    title: str = "Standup",
    series: str | None = None,
    join_url: str | None = None,
    etag: str | None = None,
) -> SourceEvent:
    return SourceEvent(
        account_id=account,
        calendar_id=calendar,
        event_id=event_id,
        etag=etag,
        ical_uid=key,
        series_key=series,
        dedupe_key=key,
        title=title,
        start=start,
        end=start + timedelta(hours=1),
        organiser_name="Org",
        organiser_address="org@example.com",
        platform=Platform.NONE,
        join_url=join_url,
    )


def _apply(store: CalendarStore, events: list[SourceEvent], removed: list[str] = (), **kw):  # type: ignore[assignment]
    account = events[0].account_id if events else kw.pop("account", "acc1")
    calendar = events[0].calendar_id if events else kw.pop("calendar", "cal")
    replace_all = kw.pop("replace_all", False)
    window_start = kw.pop("window_start", NOW) if replace_all else None
    return store.apply_events(
        account, calendar, events, removed, replace_all=replace_all, window_start=window_start
    )


def _all(store: CalendarStore):
    return store.list_meetings(START - timedelta(days=30), START + timedelta(days=30))


def _only(store: CalendarStore):
    (meeting,) = _all(store)
    return meeting


def _source_rows(db: Database) -> int:
    with db.session() as session:
        return len(session.scalars(select(MeetingSourceRow)).all())


def test_same_key_and_start_from_two_accounts_is_one_meeting(store: CalendarStore) -> None:
    first = _apply(store, [_event(account="a1")])
    second = _apply(store, [_event(account="a2", event_id="x9")])
    meeting = _only(store)
    assert {s.account_id for s in meeting.sources} == {"a1", "a2"}
    assert first.changed == frozenset({meeting.id})
    assert second.changed == frozenset({meeting.id}) and second.deleted == frozenset()


def test_removing_sources_keeps_then_deletes_the_meeting(
    store: CalendarStore, db: Database
) -> None:
    _apply(store, [_event(account="a1")])
    _apply(store, [_event(account="a2")])
    meeting_id = _only(store).id
    summary = store.apply_events("a1", "cal", [], ["e1"], replace_all=False)
    assert [m.id for m in _all(store)] == [meeting_id] and summary.deleted == frozenset()
    summary = store.apply_events("a2", "cal", [], ["e1"], replace_all=False)
    assert _all(store) == [] and summary.deleted == frozenset({meeting_id})
    assert _source_rows(db) == 0


def test_series_gives_one_meeting_per_start_sharing_the_series_key(store: CalendarStore) -> None:
    events = [
        _event(f"occ{n}", key="series-uid", start=START + timedelta(days=n), series="series-uid")
        for n in range(3)
    ]
    _apply(store, events)
    meetings = _all(store)
    assert len(meetings) == 3 and {m.series_key for m in meetings} == {"series-uid"}


def test_same_join_key_at_different_starts_is_two_meetings(store: CalendarStore) -> None:
    _apply(
        store,
        [
            _event("a", key="join:x", start=START),
            _event("b", key="join:x", start=START + timedelta(days=1)),
        ],
    )
    assert len(_all(store)) == 2


def _mark_everything(store: CalendarStore, meeting_id: str) -> None:
    assert store.set_mark(meeting_id, True, MarkedBy.RULE)
    assert store.claim_reminder(meeting_id, START, NOW)
    assert store.set_skipped(meeting_id, True)


def test_a_moved_event_clears_choices_but_a_title_change_keeps_them(
    store: CalendarStore,
) -> None:
    _apply(store, [_event(title="Old")])
    before = _only(store)
    _mark_everything(store, before.id)

    summary = _apply(store, [_event(title="New")])
    kept = _only(store)
    assert kept.id == before.id and kept.title == "New" and summary.changed == {before.id}
    assert kept.skipped and kept.marked_for_recording and kept.marked_by is MarkedBy.RULE
    assert kept.reminded_for_start_utc == START and kept.remind_state is RemindState.SKIPPED

    summary = _apply(store, [_event(title="New", start=LATER)])
    moved = _only(store)
    assert moved.id in summary.changed
    assert moved.start_utc == LATER and moved.end_utc == LATER + timedelta(hours=1)
    assert moved.remind_state is RemindState.PENDING and moved.skipped is False
    assert moved.reminded_for_start_utc is None and moved.snooze_until is None
    assert moved.marked_for_recording is False and moved.marked_by is MarkedBy.USER


def test_a_snooze_survives_a_title_change_but_not_a_move(store: CalendarStore) -> None:
    _apply(store, [_event()])
    meeting_id = _only(store).id
    assert store.snooze(meeting_id, START)
    _apply(store, [_event(title="Renamed")])
    assert _only(store).snooze_until == START
    assert _only(store).remind_state is RemindState.SNOOZED
    _apply(store, [_event(title="Renamed", start=LATER)])
    moved = _only(store)
    assert moved.snooze_until is None and moved.remind_state is RemindState.PENDING


def test_moved_user_mark_is_cleared_too(store: CalendarStore) -> None:
    _apply(store, [_event()])
    meeting_id = _only(store).id
    assert store.set_mark(meeting_id, True, MarkedBy.USER)
    _apply(store, [_event(start=LATER)])
    assert _only(store).marked_for_recording is False


def test_a_move_off_a_shared_meeting_leaves_the_other_source_untouched(
    store: CalendarStore,
) -> None:
    _apply(store, [_event(account="a1")])
    _apply(store, [_event(account="a2")])
    old_id = _only(store).id
    store.set_skipped(old_id, True)
    summary = _apply(store, [_event(account="a1", start=LATER)])
    by_start = {m.start_utc: m for m in _all(store)}
    assert set(by_start) == {START, LATER}
    assert by_start[START].id == old_id and by_start[START].skipped is True
    assert [s.account_id for s in by_start[START].sources] == ["a2"]
    assert by_start[LATER].skipped is False and by_start[LATER].id != old_id
    assert summary.changed == {old_id, by_start[LATER].id} and summary.deleted == frozenset()


def test_unchanged_events_report_no_change(store: CalendarStore) -> None:
    _apply(store, [_event(etag="1")])
    summary = _apply(store, [_event(etag="2")])
    assert summary.changed == frozenset() and summary.deleted == frozenset()


def test_both_sources_differing_do_not_flip_flop(store: CalendarStore) -> None:
    _apply(store, [_event(account="a1", title="One")])
    _apply(store, [_event(account="a2", title="Two")])
    title = _only(store).title
    assert _apply(store, [_event(account="a1", title="One")]).changed == frozenset()
    assert _apply(store, [_event(account="a2", title="Two")]).changed == frozenset()
    assert _only(store).title == title


def test_replace_all_drops_sources_missing_from_the_read(store: CalendarStore) -> None:
    _apply(store, [_event("keep", key="k1"), _event("gone", key="k2")])
    _apply(store, [_event("other", key="k3", calendar="cal2")])
    summary = _apply(store, [_event("keep", key="k1")], replace_all=True, window_start=NOW)
    assert {m.dedupe_key for m in _all(store)} == {"k1", "k3"}
    assert len(summary.deleted) == 1


def test_an_empty_read_clears_the_calendar_only_with_replace_all(store: CalendarStore) -> None:
    _apply(store, [_event("a", key="k1")])
    store.apply_events("acc1", "cal", [], [], replace_all=False)
    assert len(_all(store)) == 1
    summary = store.apply_events("acc1", "cal", [], [], replace_all=True, window_start=NOW)
    assert _all(store) == [] and len(summary.deleted) == 1


# --- A full read covers its window only: ended meetings before it stay (kept 7 days). ---


def _ended(event_id: str, ended_ago: timedelta) -> SourceEvent:
    """An event of acc1/cal that lasted an hour and ended `ended_ago` before NOW."""
    return _event(event_id, key=f"k-{event_id}", start=NOW - ended_ago - timedelta(hours=1))


def _keys(store: CalendarStore) -> set[str]:
    meetings = store.list_meetings(NOW - timedelta(days=30), NOW + timedelta(days=30))
    return {m.dedupe_key for m in meetings}


def test_a_full_read_keeps_meetings_that_ended_before_its_window(store: CalendarStore) -> None:
    _apply(store, [_ended("two", timedelta(days=2)), _ended("six", timedelta(days=6))])
    summary = _apply(store, [], replace_all=True, window_start=NOW)
    assert _keys(store) == {"k-two", "k-six"}
    assert summary == ChangeSummary()


def test_a_meeting_ended_eight_days_ago_is_left_to_prune(store: CalendarStore) -> None:
    _apply(store, [_ended("eight", timedelta(days=8)), _ended("six", timedelta(days=6))])
    _apply(store, [], replace_all=True, window_start=NOW)
    assert _keys(store) == {"k-eight", "k-six"}
    store.prune_ended(NOW - timedelta(days=7))
    assert _keys(store) == {"k-six"}


def test_a_full_read_removes_future_and_in_progress_meetings_it_lacks(
    store: CalendarStore,
) -> None:
    in_progress = _event("now", key="k-now", start=NOW - timedelta(minutes=20))
    future = _event("future", key="k-future", start=START)
    kept = _event("kept", key="k-kept", start=START + timedelta(hours=2))
    ended = _ended("ended", timedelta(days=2))
    _apply(store, [in_progress, future, kept, ended])
    summary = _apply(store, [kept], replace_all=True, window_start=NOW)
    assert _keys(store) == {"k-kept", "k-ended"}
    assert len(summary.deleted) == 2


def test_an_empty_full_read_clears_only_meetings_in_its_window(store: CalendarStore) -> None:
    _apply(store, [_event("future", key="k-future"), _ended("ended", timedelta(days=1))])
    _apply(store, [_event("x", key="k-x", calendar="cal2")])
    summary = _apply(store, [], replace_all=True, window_start=NOW)
    assert _keys(store) == {"k-ended", "k-x"}
    assert len(summary.deleted) == 1


def test_a_meeting_ending_exactly_at_the_window_start_is_outside_it(store: CalendarStore) -> None:
    _apply(store, [_ended("edge", timedelta(0))])
    _apply(store, [], replace_all=True, window_start=NOW)
    assert _keys(store) == {"k-edge"}


def test_replace_all_needs_a_window_start(store: CalendarStore) -> None:
    _apply(store, [_event("a", key="k1")])
    with pytest.raises(ValueError, match="window"):
        store.apply_events("acc1", "cal", [], [], replace_all=True)
    with pytest.raises(ValueError, match="aware"):
        store.apply_events(
            "acc1", "cal", [], [], replace_all=True, window_start=datetime(2026, 12, 14)
        )
    assert _keys(store) == {"k1"}


def test_claim_reminder_is_once_per_start(store: CalendarStore) -> None:
    _apply(store, [_event()])
    meeting_id = _only(store).id
    assert store.claim_reminder(meeting_id, START, NOW) is True
    assert store.claim_reminder(meeting_id, START, NOW) is False
    claimed = _only(store)
    assert claimed.remind_state is RemindState.SHOWN and claimed.reminded_for_start_utc == START
    _apply(store, [_event(start=LATER)])
    assert store.claim_reminder(_only(store).id, LATER, NOW) is True


def test_a_snoozed_reminder_can_be_claimed_again_once(store: CalendarStore) -> None:
    _apply(store, [_event()])
    meeting_id = _only(store).id
    assert store.claim_reminder(meeting_id, START, NOW)
    assert store.snooze(meeting_id, START)
    assert _only(store).remind_state is RemindState.SNOOZED
    assert store.claim_reminder(meeting_id, START, NOW) is True
    assert store.claim_reminder(meeting_id, START, NOW) is False


def test_skipped_meetings_cannot_be_claimed_and_unskip_makes_them_pending(
    store: CalendarStore,
) -> None:
    _apply(store, [_event()])
    meeting_id = _only(store).id
    assert store.set_skipped(meeting_id, True)
    assert _only(store).remind_state is RemindState.SKIPPED
    assert store.claim_reminder(meeting_id, START, NOW) is False
    assert store.set_skipped(meeting_id, False)
    assert _only(store).remind_state is RemindState.PENDING and not _only(store).skipped
    assert store.claim_reminder(meeting_id, START, NOW) is True


def test_a_claim_for_an_old_start_is_refused_after_a_move(store: CalendarStore) -> None:
    _apply(store, [_event()])
    meeting_id = _only(store).id
    _apply(store, [_event(start=LATER)])
    assert store.claim_reminder(meeting_id, START, NOW) is False
    assert store.claim_reminder(meeting_id, LATER, NOW) is True


def test_mutations_on_a_missing_meeting_return_false(store: CalendarStore) -> None:
    assert store.set_mark("nope", True, MarkedBy.USER) is False
    assert store.set_skipped("nope", True) is False
    assert store.claim_reminder("nope", START, NOW) is False
    assert store.snooze("nope", START) is False
    assert store.get_meeting("nope") is None


def test_unmarking_resets_who_marked(store: CalendarStore) -> None:
    _apply(store, [_event()])
    meeting_id = _only(store).id
    store.set_mark(meeting_id, True, MarkedBy.USER)
    store.set_mark(meeting_id, False, None)
    meeting = store.get_meeting(meeting_id)
    assert meeting is not None
    assert meeting.marked_for_recording is False and meeting.marked_by is MarkedBy.CLEARED


def test_prune_ended_deletes_meetings_that_ended_before_the_cutoff(
    store: CalendarStore, db: Database
) -> None:
    _apply(store, [_event("old", key="old", start=START - timedelta(days=9))])
    _apply(store, [_event("edge", key="edge", start=START - timedelta(days=8))])
    _apply(store, [_event("new", key="new")])
    cutoff = START - timedelta(days=8) + timedelta(hours=1)  # exactly the edge's end
    pruned = store.prune_ended(cutoff)
    assert len(pruned) == 1 and {m.dedupe_key for m in _all(store)} == {"edge", "new"}
    assert _source_rows(db) == 2


def test_list_meetings_overlap_and_order(store: CalendarStore) -> None:
    _apply(store, [_event("b", key="b", start=START + timedelta(hours=2)), _event("a", key="a")])
    got = store.list_meetings(START + timedelta(minutes=30), START + timedelta(hours=1))
    assert [m.dedupe_key for m in got] == ["a"]  # b starts after the range, a is in progress
    assert [m.dedupe_key for m in store.list_meetings(START, START + timedelta(days=1))] == [
        "a",
        "b",
    ]
    assert store.list_meetings(START + timedelta(hours=1), START + timedelta(hours=2)) == []


def test_a_meeting_across_a_dst_change_is_the_same_instant(
    store: CalendarStore, db: Database
) -> None:
    london = ZoneInfo("Europe/London")
    start = datetime(2026, 3, 29, 0, 30, tzinfo=london)  # 00:30 GMT; the clocks go forward at 01:00
    end = datetime(2026, 3, 29, 3, 0, tzinfo=london)  # 03:00 BST: two hours, not 2.5
    event = replace(_event(start=start), end=end)
    _apply(store, [event])
    meeting = _only_in(store, start)
    assert meeting.start_utc == datetime(2026, 3, 29, 0, 30, tzinfo=UTC)
    assert meeting.end_utc == datetime(2026, 3, 29, 2, 0, tzinfo=UTC)
    assert meeting.start_utc == start and meeting.end_utc == end
    assert meeting.start_utc.utcoffset() == timedelta(0)
    # Found by a UTC range that straddles the change, and not by one just before it.
    hit = store.list_meetings(
        datetime(2026, 3, 29, 1, 0, tzinfo=UTC), datetime(2026, 3, 29, 1, 30, tzinfo=UTC)
    )
    assert [m.id for m in hit] == [meeting.id]
    assert (
        store.list_meetings(
            datetime(2026, 3, 28, 0, 0, tzinfo=UTC), datetime(2026, 3, 29, 0, 30, tzinfo=UTC)
        )
        == []
    )
    # The same instant, supplied in another zone, is the same meeting and no change.
    again = replace(event, start=start.astimezone(ZoneInfo("America/New_York")))
    assert _apply(store, [again]).changed == frozenset()
    with db.session() as session:
        assert session.scalar(select(MeetingRow.start_utc)) == "2026-03-29T00:30:00.000000+00:00"


def _only_in(store: CalendarStore, at: datetime):
    (meeting,) = store.list_meetings(at - timedelta(days=1), at + timedelta(days=1))
    return meeting


def test_naive_times_are_refused(store: CalendarStore) -> None:
    naive = replace(_event(), start=datetime(2026, 12, 15, 10, 0))
    with pytest.raises(ValueError):
        _apply(store, [naive])


def test_a_single_source_move_keeps_the_meeting_id_and_resets_its_state(
    store: CalendarStore,
) -> None:
    _apply(store, [_event()])
    meeting_id = _only(store).id
    _mark_everything(store, meeting_id)
    assert store.snooze(meeting_id, START) is False  # skipped: refused, state untouched
    summary = _apply(store, [_event(start=LATER)])
    moved = _only(store)
    assert moved.id == meeting_id and moved.start_utc == LATER
    assert summary.changed == frozenset({meeting_id}) and summary.deleted == frozenset()
    assert moved.skipped is False and moved.remind_state is RemindState.PENDING
    assert moved.snooze_until is None and moved.reminded_for_start_utc is None
    assert moved.marked_for_recording is False and moved.marked_by is MarkedBy.USER


def test_a_move_onto_an_existing_meeting_deletes_the_sourceless_old_one(
    store: CalendarStore, db: Database
) -> None:
    _apply(store, [_event("e1", account="a1")])
    _apply(store, [_event("e2", account="a2", start=LATER)])
    old = next(m for m in _all(store) if m.start_utc == START)
    target = next(m for m in _all(store) if m.start_utc == LATER)
    summary = _apply(store, [_event("e1", account="a1", start=LATER)])
    (left,) = _all(store)
    assert left.id == target.id and {s.account_id for s in left.sources} == {"a1", "a2"}
    assert summary.deleted == frozenset({old.id})
    assert summary.changed == frozenset({target.id})
    assert _source_rows(db) == 2


def test_a_move_onto_an_existing_meeting_keeps_an_old_one_with_other_sources(
    store: CalendarStore,
) -> None:
    _apply(store, [_event("e1", account="a1")])
    _apply(store, [_event("e3", account="a3")])
    _apply(store, [_event("e2", account="a2", start=LATER)])
    old = next(m for m in _all(store) if m.start_utc == START)
    target = next(m for m in _all(store) if m.start_utc == LATER)
    summary = _apply(store, [_event("e1", account="a1", start=LATER)])
    by_id = {m.id: m for m in _all(store)}
    assert set(by_id) == {old.id, target.id} and summary.deleted == frozenset()
    assert summary.changed == frozenset({old.id, target.id})
    assert [s.account_id for s in by_id[old.id].sources] == ["a3"]
    assert {s.account_id for s in by_id[target.id].sources} == {"a1", "a2"}


def test_snooze_after_skip_is_refused_and_changes_nothing(store: CalendarStore) -> None:
    _apply(store, [_event()])
    meeting_id = _only(store).id
    assert store.set_skipped(meeting_id, True)
    before = _only(store)
    assert store.snooze(meeting_id, START) is False
    assert _only(store) == before and before.remind_state is RemindState.SKIPPED
    assert store.claim_reminder(meeting_id, START, NOW) is False


def test_a_skipped_meeting_cannot_be_claimed_even_if_its_state_is_pending(
    store: CalendarStore, db: Database
) -> None:
    _apply(store, [_event()])
    meeting_id = _only(store).id
    with db.session() as session:
        session.execute(update(MeetingRow).where(MeetingRow.id == meeting_id).values(skipped=True))
    assert _only(store).remind_state is RemindState.PENDING
    assert store.claim_reminder(meeting_id, START, NOW) is False


# --- An account that is gone or being removed (Review Focus 3). ---


def test_events_of_an_unknown_account_are_not_written(store: CalendarStore) -> None:
    summary = store.apply_events(
        "gone", "cal", [_event(account="gone")], [], replace_all=True, window_start=NOW
    )
    assert summary == ChangeSummary()
    assert _all(store) == []


def test_events_of_an_account_being_removed_are_not_written(store: CalendarStore) -> None:
    _apply(store, [_event("e1", account="a1", key="k1")])
    store.set_removing("a1")
    summary = store.apply_events(
        "a1", "cal", [_event("e2", account="a1", key="k2")], [], replace_all=True, window_start=NOW
    )
    assert summary == ChangeSummary()
    assert [m.dedupe_key for m in _all(store)] == ["k1"]


def test_events_of_a_deleted_account_are_not_written(store: CalendarStore) -> None:
    _apply(store, [_event("e1", account="a1", key="k1")])
    store.delete_account("a1")
    assert _apply(store, [_event("e1", account="a1", key="k1")]) == ChangeSummary()
    assert _all(store) == []


# --- A calendar that is not watched (a sync that ran while it was unwatched). ---


def test_events_of_a_calendar_never_watched_are_not_written(store: CalendarStore) -> None:
    summary = store.apply_events(
        "a1",
        "unknown-cal",
        [_event(account="a1", calendar="unknown-cal")],
        [],
        replace_all=True,
        window_start=NOW,
    )
    assert summary == ChangeSummary()
    assert _all(store) == []


def test_events_of_a_calendar_unwatched_during_a_sync_are_not_written(
    store: CalendarStore,
) -> None:
    _apply(store, [_event("e1", account="a1", calendar="cal2", key="k1")])
    store.set_position("a1", "cal2", "tok", "delta", NOW)
    store.set_watched("a1", ["cal"])  # the sync read cal2 before this; it writes after
    assert _all(store) == []
    summary = store.apply_events(
        "a1",
        "cal2",
        [_event("e1", account="a1", calendar="cal2", key="k1")],
        [],
        replace_all=True,
        window_start=NOW,
    )
    store.set_position("a1", "cal2", "tok-2", "delta", NOW)
    assert summary == ChangeSummary()
    assert _all(store) == []
    (cal2,) = [c for c in store.list_calendars("a1") if c.calendar_id == "cal2"]
    assert (cal2.position, cal2.watched) == (None, False)


def test_events_of_a_watched_calendar_are_written(store: CalendarStore) -> None:
    summary = _apply(store, [_event("e1", account="a1", calendar="cal2", key="k1")])
    assert summary.changed and [m.dedupe_key for m in _all(store)] == ["k1"]


def test_mark_by_rule_marks_only_an_unmarked_meeting(store: CalendarStore) -> None:
    _apply(store, [_event("a", key="a"), _event("b", key="b")])
    a, b = (m.id for m in store.list_meetings(START - timedelta(days=1), START + timedelta(days=1)))
    assert store.set_mark(b, True, MarkedBy.USER)

    assert store.mark_by_rule(a) is True
    assert store.mark_by_rule(b) is False  # a user's mark is never overwritten
    assert store.mark_by_rule("nope") is False

    first, second = store.get_meeting(a), store.get_meeting(b)
    assert first is not None and (first.marked_for_recording, first.marked_by) == (
        True,
        MarkedBy.RULE,
    )
    assert second is not None and (second.marked_for_recording, second.marked_by) == (
        True,
        MarkedBy.USER,
    )


def test_clear_rule_mark_clears_only_a_rule_mark(store: CalendarStore) -> None:
    _apply(store, [_event("a", key="a"), _event("b", key="b"), _event("c", key="c")])
    a, b, c = (
        m.id for m in store.list_meetings(START - timedelta(days=1), START + timedelta(days=1))
    )
    store.set_mark(a, True, MarkedBy.RULE)
    store.set_mark(b, True, MarkedBy.USER)

    assert [store.clear_rule_mark(i) for i in (a, b, c, "nope")] == [True, False, False, False]

    states = {i: store.get_meeting(i) for i in (a, b, c)}
    assert [m.marked_for_recording for m in states.values() if m] == [False, True, False]


def test_a_user_clear_is_remembered_and_refuses_a_rule_mark(store: CalendarStore) -> None:
    _apply(store, [_event()])
    meeting_id = _only(store).id
    store.set_mark(meeting_id, True, MarkedBy.RULE)
    store.set_mark(meeting_id, False, None)

    assert store.mark_by_rule(meeting_id) is False
    assert store.clear_rule_mark(meeting_id) is False
    meeting = store.get_meeting(meeting_id)
    assert meeting is not None
    assert (meeting.marked_for_recording, meeting.marked_by) == (False, MarkedBy.CLEARED)

    store.set_mark(meeting_id, True, MarkedBy.USER)  # marking again forgets the clear
    store.set_mark(meeting_id, False, None)
    store.set_mark(meeting_id, True, MarkedBy.USER)
    meeting = store.get_meeting(meeting_id)
    assert meeting is not None and meeting.marked_by is MarkedBy.USER


def test_a_move_forgets_a_user_clear(store: CalendarStore) -> None:
    _apply(store, [_event()])
    meeting_id = _only(store).id
    store.set_mark(meeting_id, False, None)

    _apply(store, [_event(start=LATER)])

    assert store.mark_by_rule(meeting_id) is True


def test_a_never_marked_meeting_is_not_user_cleared(store: CalendarStore) -> None:
    _apply(store, [_event()])
    assert store.mark_by_rule(_only(store).id) is True


def test_clearing_a_rule_mark_leaves_the_meeting_free_for_rules(store: CalendarStore) -> None:
    _apply(store, [_event()])
    meeting_id = _only(store).id
    store.mark_by_rule(meeting_id)
    store.clear_rule_mark(meeting_id)
    assert store.mark_by_rule(meeting_id) is True
