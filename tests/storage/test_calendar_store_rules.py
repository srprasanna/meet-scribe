"""The calendar store's reminder rules against a real database."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from scribe.core.calendar_types import CalendarInfo, Platform, RuleAction, RuleScope, SourceEvent
from scribe.storage.calendar import CalendarStore
from scribe.storage.database import Database
from scribe.storage.models import RuleRow
from tests.storage.helpers import opened

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
START = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)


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
    event_id: str,
    *,
    account: str = "acc1",
    key: str = "uid-1",
    start: datetime = START,
    series: str | None = None,
    organiser: str | None = "org@example.com",
) -> SourceEvent:
    return SourceEvent(
        account_id=account,
        calendar_id="cal",
        event_id=event_id,
        etag=None,
        ical_uid=key,
        series_key=series,
        dedupe_key=key,
        title="Standup",
        start=start,
        end=start + timedelta(hours=1),
        organiser_name="Org",
        organiser_address=organiser,
        platform=Platform.NONE,
        join_url=None,
    )


def _put(store: CalendarStore, *events: SourceEvent) -> None:
    for account in {e.account_id for e in events}:
        mine = [e for e in events if e.account_id == account]
        store.apply_events(account, "cal", mine, [], replace_all=False)


def test_add_list_delete(store: CalendarStore) -> None:
    rule = store.add_rule(RuleScope.SERIES, "uid-1", RuleAction.NEVER, NOW)
    assert (rule.scope, rule.key, rule.action, rule.created_at) == (
        RuleScope.SERIES,
        "uid-1",
        RuleAction.NEVER,
        NOW,
    )
    assert store.list_rules() == [rule]
    assert store.delete_rule(rule.id) == rule
    assert store.list_rules() == []
    assert store.delete_rule(rule.id) is None


def test_a_second_rule_for_the_same_scope_and_key_replaces_the_first(
    store: CalendarStore, db: Database
) -> None:
    first = store.add_rule(RuleScope.SERIES, "uid-1", RuleAction.NEVER, NOW)
    second = store.add_rule(RuleScope.SERIES, "uid-1", RuleAction.ALWAYS, NOW + timedelta(hours=1))
    assert second.id != first.id
    assert store.list_rules() == [second]
    with db.session() as session:
        assert len(session.scalars(select(RuleRow)).all()) == 1


def test_the_same_key_in_another_scope_is_another_rule(store: CalendarStore) -> None:
    store.add_rule(RuleScope.SERIES, "x", RuleAction.NEVER, NOW)
    store.add_rule(RuleScope.ORGANISER, "x", RuleAction.ALWAYS, NOW)
    assert {(r.scope, r.action) for r in store.list_rules()} == {
        (RuleScope.SERIES, RuleAction.NEVER),
        (RuleScope.ORGANISER, RuleAction.ALWAYS),
    }


def test_organiser_keys_ignore_case_and_padding(store: CalendarStore) -> None:
    store.add_rule(RuleScope.ORGANISER, "Boss@Example.COM", RuleAction.NEVER, NOW)
    again = store.add_rule(RuleScope.ORGANISER, " boss@example.com ", RuleAction.ALWAYS, NOW)
    assert store.list_rules() == [again] and again.key == "boss@example.com"


def test_an_empty_key_is_refused(store: CalendarStore) -> None:
    with pytest.raises(ValueError):
        store.add_rule(RuleScope.SERIES, "", RuleAction.NEVER, NOW)
    with pytest.raises(ValueError):
        store.add_rule(RuleScope.ORGANISER, "  ", RuleAction.NEVER, NOW)


def test_a_naive_clock_is_refused(store: CalendarStore) -> None:
    with pytest.raises(ValueError):
        store.add_rule(RuleScope.SERIES, "k", RuleAction.NEVER, datetime(2026, 12, 14))
    assert store.list_rules() == []


def test_rules_are_listed_in_the_order_they_were_made(store: CalendarStore) -> None:
    a = store.add_rule(RuleScope.SERIES, "b", RuleAction.NEVER, NOW)
    b = store.add_rule(RuleScope.SERIES, "a", RuleAction.NEVER, NOW + timedelta(minutes=1))
    assert store.list_rules() == [a, b]


def test_a_series_across_two_accounts_matches_each_meeting_once(store: CalendarStore) -> None:
    _put(
        store,
        _event("e1", account="a1", key="s", series="s"),
        _event("e2", account="a2", key="s", series="s"),
        _event("o1", key="other", series="other"),
    )
    _put(store, _event("e3", key="s", series="s", start=START + timedelta(days=1)))
    found = store.meetings_matching(RuleScope.SERIES, "s", START)
    expected = [
        m.id for m in store.list_meetings(START, START + timedelta(days=3)) if m.series_key == "s"
    ]
    assert len(found) == 2 and sorted(found) == sorted(expected)


def test_only_upcoming_meetings_match(store: CalendarStore) -> None:
    _put(
        store,
        _event("past", key="s", series="s", start=START - timedelta(days=1)),
        _event("now", key="s", series="s", start=START),
    )
    (found,) = store.meetings_matching(RuleScope.SERIES, "s", START)
    (now_meeting,) = [m for m in store.list_meetings(START, START + timedelta(hours=1))]
    assert found == now_meeting.id


def test_organiser_matching_ignores_case_including_non_ascii(store: CalendarStore) -> None:
    _put(
        store,
        _event("a", key="k1", organiser="Boss@Example.com"),
        _event("b", key="k2", organiser="ÉLISE@example.com"),
        _event("c", key="k3", organiser="other@example.com"),
        _event("d", key="k4", organiser=None),
    )
    boss = store.meetings_matching(RuleScope.ORGANISER, "BOSS@example.COM", START)
    elise = store.meetings_matching(RuleScope.ORGANISER, "élise@example.com", START)
    assert len(boss) == 1 and len(elise) == 1 and boss != elise
    assert store.meetings_matching(RuleScope.ORGANISER, "", START) == []


def test_series_matching_is_exact(store: CalendarStore) -> None:
    _put(store, _event("a", key="Abc", series="Abc"))
    assert store.meetings_matching(RuleScope.SERIES, "abc", START) == []
    assert len(store.meetings_matching(RuleScope.SERIES, "Abc", START)) == 1
