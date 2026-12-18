"""RuleService: rules per series and organiser, and auto-record that only marks."""

import logging
from datetime import datetime, timedelta

import pytest

from scribe.core.calendar_sync import CalendarSyncService
from scribe.core.calendar_types import MarkedBy, RuleAction, RuleScope
from scribe.core.registry import ProviderRegistry
from scribe.core.rules import RuleNotFound, RuleService
from tests.core.test_calendar_sync import Script, ev, full
from tests.core.test_meetings import (
    NOW,
    SECRET_ORGANISER,
    SECRET_TITLE,
    START,
    World,
    db,  # noqa: F401  (fixture)
    w,  # noqa: F401  (fixture)
)
from tests.fakes.calendar_vendor import fake_calendar_declaration


@pytest.fixture
def rules(w: World) -> RuleService:  # noqa: F811
    return RuleService(w.store, w.meetings, w.notifier, w.clock)


def state(w: World, meeting_id: str) -> tuple[bool, MarkedBy]:  # noqa: F811
    meeting = w.get(meeting_id)
    return meeting.marked_for_recording, meeting.marked_by


def test_create_list_and_delete(w: World, rules: RuleService) -> None:  # noqa: F811
    rule = rules.create(RuleScope.SERIES, "series-1", RuleAction.NEVER)

    assert rules.list() == [rule]
    assert (rule.scope, rule.key, rule.action, rule.created_at) == (
        RuleScope.SERIES,
        "series-1",
        RuleAction.NEVER,
        NOW,
    )
    assert w.notifier.areas == ["rules", "agenda"]

    rules.delete(rule.id)
    assert rules.list() == []


def test_deleting_or_changing_nothing_is_refused(rules: RuleService) -> None:
    with pytest.raises(RuleNotFound):
        rules.delete("nope")
    with pytest.raises(ValueError):
        rules.create(RuleScope.ORGANISER, "  ", RuleAction.NEVER)
    assert rules.list() == []


def test_a_series_rule_beats_an_organiser_rule(w: World, rules: RuleService) -> None:  # noqa: F811
    meeting = w.put(series="series-1", organiser="Org@Example.com")
    rules.create(RuleScope.ORGANISER, "org@example.com", RuleAction.ALWAYS)
    assert rules.effective(meeting) is RuleAction.ALWAYS

    rules.create(RuleScope.SERIES, "series-1", RuleAction.NEVER)

    assert rules.effective(meeting) is RuleAction.NEVER


def test_with_no_rule_nothing_applies(w: World, rules: RuleService) -> None:  # noqa: F811
    assert rules.effective(w.put(series="series-1")) is None


def test_a_never_rule_keeps_the_meeting_in_the_agenda(
    w: World,  # noqa: F811
    rules: RuleService,
) -> None:
    meeting = w.put(series="series-1")
    rules.create(RuleScope.SERIES, "series-1", RuleAction.NEVER)

    (item,) = w.meetings.agenda(NOW, NOW + timedelta(days=1))

    assert (item.meeting.id, item.rule) == (meeting.id, RuleAction.NEVER)


def test_organiser_matching_ignores_case(w: World, rules: RuleService) -> None:  # noqa: F811
    meeting = w.put(organiser="Boss@Example.COM")
    rules.create(RuleScope.ORGANISER, "  BOSS@example.com ", RuleAction.AUTO_RECORD)

    assert rules.effective(meeting) is RuleAction.AUTO_RECORD
    assert state(w, meeting.id) == (True, MarkedBy.RULE)


def test_auto_record_marks_existing_upcoming_meetings_by_rule(
    w: World,  # noqa: F811
    rules: RuleService,
) -> None:
    first = w.put("a", series="s")
    second = w.put("b", series="s", start=START + timedelta(days=7))
    other = w.put("c", series="other")
    past = w.put("d", series="s", start=NOW - timedelta(days=3))

    rules.create(RuleScope.SERIES, "s", RuleAction.AUTO_RECORD)

    assert state(w, first.id) == (True, MarkedBy.RULE)
    assert state(w, second.id) == (True, MarkedBy.RULE)
    assert state(w, other.id)[0] is False
    assert state(w, past.id)[0] is False


def test_auto_record_marks_later_arriving_occurrences(
    w: World,  # noqa: F811
    rules: RuleService,
) -> None:
    rules.create(RuleScope.SERIES, "s", RuleAction.AUTO_RECORD)
    arrived = w.put("later", series="s", start=START + timedelta(days=1))
    assert state(w, arrived.id)[0] is False  # the sync calls apply_auto_record, not the store

    rules.apply_auto_record([arrived.id])

    assert state(w, arrived.id) == (True, MarkedBy.RULE)


def test_apply_auto_record_ignores_other_rules_missing_and_ended_meetings(
    w: World,  # noqa: F811
    rules: RuleService,
) -> None:
    never = w.put("n", series="s-never", organiser="org@example.com")
    plain = w.put("p", series="s-plain", organiser="other@example.com")
    ended = w.put("e", series="s-auto", start=NOW - timedelta(hours=3))
    rules.create(RuleScope.SERIES, "s-never", RuleAction.NEVER)
    rules.create(RuleScope.ORGANISER, "org@example.com", RuleAction.AUTO_RECORD)
    rules.create(RuleScope.SERIES, "s-auto", RuleAction.AUTO_RECORD)

    rules.apply_auto_record([never.id, plain.id, ended.id, "gone"])

    # the series rule (never) beats the organiser's auto-record
    assert [state(w, i)[0] for i in (never.id, plain.id, ended.id)] == [False, False, False]


def test_a_user_mark_is_never_overwritten_by_a_rule_mark(
    w: World,  # noqa: F811
    rules: RuleService,
) -> None:
    meeting = w.put(series="s")
    w.meetings.mark(meeting.id, True)

    rules.create(RuleScope.SERIES, "s", RuleAction.AUTO_RECORD)
    rules.apply_auto_record([meeting.id])

    assert state(w, meeting.id) == (True, MarkedBy.USER)


def test_deleting_the_rule_clears_rule_marks_and_keeps_a_user_mark(
    w: World,  # noqa: F811
    rules: RuleService,
) -> None:
    by_rule = w.put("a", series="s")
    by_user = w.put("b", series="s", start=START + timedelta(days=1))
    w.meetings.mark(by_user.id, True)
    rule = rules.create(RuleScope.SERIES, "s", RuleAction.AUTO_RECORD)
    assert state(w, by_rule.id) == (True, MarkedBy.RULE)
    w.notifier.areas.clear()

    rules.delete(rule.id)

    assert state(w, by_rule.id)[0] is False
    assert state(w, by_user.id) == (True, MarkedBy.USER)
    assert w.notifier.areas == ["rules", "agenda"]


def test_deleting_a_rule_keeps_marks_another_auto_record_rule_still_covers(
    w: World,  # noqa: F811
    rules: RuleService,
) -> None:
    meeting = w.put(series="s", organiser="org@example.com")
    series = rules.create(RuleScope.SERIES, "s", RuleAction.AUTO_RECORD)
    rules.create(RuleScope.ORGANISER, "org@example.com", RuleAction.AUTO_RECORD)

    rules.delete(series.id)

    assert state(w, meeting.id) == (True, MarkedBy.RULE)


def test_deleting_a_never_rule_marks_nothing_and_clears_nothing(
    w: World,  # noqa: F811
    rules: RuleService,
) -> None:
    meeting = w.put(series="s")
    w.meetings.mark(meeting.id, True)
    rule = rules.create(RuleScope.SERIES, "s", RuleAction.NEVER)

    rules.delete(rule.id)

    assert state(w, meeting.id) == (True, MarkedBy.USER)


def test_changing_auto_record_to_never_clears_its_rule_marks(
    w: World,  # noqa: F811
    rules: RuleService,
) -> None:
    meeting = w.put(series="s")
    rules.create(RuleScope.SERIES, "s", RuleAction.AUTO_RECORD)

    rules.create(RuleScope.SERIES, "s", RuleAction.NEVER)

    assert len(rules.list()) == 1
    assert state(w, meeting.id)[0] is False


def test_the_same_series_from_two_accounts_is_matched_once(
    w: World,  # noqa: F811
    rules: RuleService,
) -> None:
    w.put("shared", account="a1", series="s")
    w.put("shared", account="a2", series="s")
    (item,) = w.meetings.agenda(NOW, NOW + timedelta(days=1))
    assert len(item.meeting.sources) == 2

    rules.create(RuleScope.SERIES, "s", RuleAction.AUTO_RECORD)

    assert w.store.meetings_matching(RuleScope.SERIES, "s", NOW) == [item.meeting.id]
    assert state(w, item.meeting.id) == (True, MarkedBy.RULE)
    assert rules.effective(item.meeting) is RuleAction.AUTO_RECORD
    assert len(rules.list()) == 1


def test_choosing_record_on_a_meeting_creates_no_rule(w: World, rules: RuleService) -> None:  # noqa: F811
    meeting = w.put(series="s")

    w.meetings.mark(meeting.id, True)
    w.meetings.skip(meeting.id, True)
    rules.apply_auto_record([meeting.id])

    assert rules.list() == []
    assert w.store.list_rules() == []


def test_a_failing_notifier_does_not_undo_a_rule(w: World, rules: RuleService) -> None:  # noqa: F811
    class Broken:
        def notify(self, area: str) -> None:
            raise RuntimeError("boom")

    service = RuleService(w.store, w.meetings, Broken(), w.clock)  # type: ignore[arg-type]

    rule = service.create(RuleScope.SERIES, "s", RuleAction.NEVER)

    assert w.store.list_rules() == [rule]


def test_nothing_the_user_owns_is_logged(
    w: World,  # noqa: F811
    rules: RuleService,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    w.put(title=SECRET_TITLE, organiser=SECRET_ORGANISER, series="secret-series")

    rule = rules.create(RuleScope.ORGANISER, SECRET_ORGANISER, RuleAction.AUTO_RECORD)
    rules.delete(rule.id)

    for secret in (SECRET_TITLE, SECRET_ORGANISER, "secret-series"):
        assert secret not in caplog.text


def test_a_sync_marks_a_later_arriving_occurrence_through_the_rule_service(
    w: World,  # noqa: F811
    rules: RuleService,
) -> None:
    """The sync's one call after `apply_events` reaches the real service."""

    class Accounts:
        def record_sync_state(self, account_id: str, state: object, since: datetime) -> bool:
            return False

    rules.create(RuleScope.SERIES, "uid-e1", RuleAction.AUTO_RECORD)
    script = Script()
    script.add("a1", "cal", full(ev("a1", "e1", calendar_id="cal", start=START), position="p"))
    service = CalendarSyncService(
        w.store,
        Accounts(),  # type: ignore[arg-type]
        ProviderRegistry([fake_calendar_declaration(id="microsoft")]),
        lambda _vendor: script,
        w.notifier,
        w.clock,
        auto_record=rules,
    )

    service.sync_all()

    (meeting,) = w.store.list_meetings(NOW, NOW + timedelta(days=1))
    assert (meeting.marked_for_recording, meeting.marked_by) == (True, MarkedBy.RULE)
