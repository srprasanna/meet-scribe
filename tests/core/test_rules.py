"""RuleService: rules per series and organiser, and auto-record that only marks."""

import contextlib
import logging
import threading
from datetime import datetime, timedelta

import pytest

from scribe.core.calendar_sync import CalendarSyncService
from scribe.core.calendar_types import MarkedBy, RuleAction, RuleRecord, RuleScope
from scribe.core.meetings import MeetingNotFound
from scribe.core.registry import ProviderRegistry
from scribe.core.rules import InvalidRule, NoRuleKey, RuleNotFound, RuleService
from scribe.storage.calendar import CalendarStore
from tests.core.calendar_helpers import Script, ev, full
from tests.core.meeting_helpers import (
    NOW,
    SECRET_ORGANISER,
    SECRET_TITLE,
    START,
    World,
    selects,
)
from tests.fakes.calendar_vendor import fake_calendar_declaration


@pytest.fixture
def rules(mw: World) -> RuleService:
    return RuleService(mw.store, mw.meetings, mw.notifier, mw.clock)


def state(mw: World, meeting_id: str) -> tuple[bool, MarkedBy]:
    meeting = mw.get(meeting_id)
    return meeting.marked_for_recording, meeting.marked_by


@pytest.mark.parametrize(
    "key", ["", "  ", "x" * 513, "a\nb", "a\u202eb", "a\u200bb", "a\x00b", "a\u2028b"]
)
@pytest.mark.parametrize("scope", [RuleScope.SERIES, RuleScope.ORGANISER])
def test_a_key_that_is_blank_too_long_or_hidden_is_refused(
    mw: World, rules: RuleService, scope: RuleScope, key: str
) -> None:
    with pytest.raises(InvalidRule) as raised:
        rules.create(scope, key, RuleAction.AUTO_RECORD)

    assert key.strip() not in str(raised.value) or not key.strip()
    assert rules.list() == [] and mw.notifier.areas == []


def test_a_key_of_512_characters_is_accepted(rules: RuleService) -> None:
    assert rules.create(RuleScope.SERIES, "k" * 512, RuleAction.NEVER).key == "k" * 512


def test_create_list_and_delete(mw: World, rules: RuleService) -> None:
    rule = rules.create(RuleScope.SERIES, "series-1", RuleAction.NEVER)

    assert rules.list() == [rule]
    assert (rule.scope, rule.key, rule.action, rule.created_at) == (
        RuleScope.SERIES,
        "series-1",
        RuleAction.NEVER,
        NOW,
    )
    assert mw.notifier.areas == ["rules", "agenda"]

    rules.delete(rule.id)
    assert rules.list() == []


def test_deleting_or_changing_nothing_is_refused(rules: RuleService) -> None:
    with pytest.raises(RuleNotFound):
        rules.delete("nope")
    with pytest.raises(ValueError):
        rules.create(RuleScope.ORGANISER, "  ", RuleAction.NEVER)
    assert rules.list() == []


def test_a_series_rule_beats_an_organiser_rule(mw: World, rules: RuleService) -> None:
    meeting = mw.put(series="series-1", organiser="Org@Example.com")
    rules.create(RuleScope.ORGANISER, "org@example.com", RuleAction.ALWAYS)
    assert rules.effective(meeting) is RuleAction.ALWAYS

    rules.create(RuleScope.SERIES, "series-1", RuleAction.NEVER)

    assert rules.effective(meeting) is RuleAction.NEVER


def test_with_no_rule_nothing_applies(mw: World, rules: RuleService) -> None:
    assert rules.effective(mw.put(series="series-1")) is None


def test_a_never_rule_keeps_the_meeting_in_the_agenda(
    mw: World,
    rules: RuleService,
) -> None:
    meeting = mw.put(series="series-1")
    rules.create(RuleScope.SERIES, "series-1", RuleAction.NEVER)

    (item,) = mw.meetings.agenda(NOW, NOW + timedelta(days=1))

    assert (item.meeting.id, item.rule) == (meeting.id, RuleAction.NEVER)


def test_organiser_matching_ignores_case(mw: World, rules: RuleService) -> None:
    meeting = mw.put(organiser="Boss@Example.COM")
    rules.create(RuleScope.ORGANISER, "  BOSS@example.com ", RuleAction.AUTO_RECORD)

    assert rules.effective(meeting) is RuleAction.AUTO_RECORD
    assert state(mw, meeting.id) == (True, MarkedBy.RULE)


def test_auto_record_marks_existing_upcoming_meetings_by_rule(
    mw: World,
    rules: RuleService,
) -> None:
    first = mw.put("a", series="s")
    second = mw.put("b", series="s", start=START + timedelta(days=7))
    other = mw.put("c", series="other")
    past = mw.put("d", series="s", start=NOW - timedelta(days=3))

    rules.create(RuleScope.SERIES, "s", RuleAction.AUTO_RECORD)

    assert state(mw, first.id) == (True, MarkedBy.RULE)
    assert state(mw, second.id) == (True, MarkedBy.RULE)
    assert state(mw, other.id)[0] is False
    assert state(mw, past.id)[0] is False


def test_auto_record_marks_later_arriving_occurrences(
    mw: World,
    rules: RuleService,
) -> None:
    rules.create(RuleScope.SERIES, "s", RuleAction.AUTO_RECORD)
    arrived = mw.put("later", series="s", start=START + timedelta(days=1))
    assert state(mw, arrived.id)[0] is False  # the sync calls apply_auto_record, not the store

    rules.apply_auto_record([arrived.id])

    assert state(mw, arrived.id) == (True, MarkedBy.RULE)


def test_apply_auto_record_ignores_other_rules_missing_and_ended_meetings(
    mw: World,
    rules: RuleService,
) -> None:
    never = mw.put("n", series="s-never", organiser="org@example.com")
    plain = mw.put("p", series="s-plain", organiser="other@example.com")
    ended = mw.put("e", series="s-auto", start=NOW - timedelta(hours=3))
    rules.create(RuleScope.SERIES, "s-never", RuleAction.NEVER)
    rules.create(RuleScope.ORGANISER, "org@example.com", RuleAction.AUTO_RECORD)
    rules.create(RuleScope.SERIES, "s-auto", RuleAction.AUTO_RECORD)

    rules.apply_auto_record([never.id, plain.id, ended.id, "gone"])

    # the series rule (never) beats the organiser's auto-record
    assert [state(mw, i)[0] for i in (never.id, plain.id, ended.id)] == [False, False, False]


def test_a_user_mark_is_never_overwritten_by_a_rule_mark(
    mw: World,
    rules: RuleService,
) -> None:
    meeting = mw.put(series="s")
    mw.meetings.mark(meeting.id, True)

    rules.create(RuleScope.SERIES, "s", RuleAction.AUTO_RECORD)
    rules.apply_auto_record([meeting.id])

    assert state(mw, meeting.id) == (True, MarkedBy.USER)


def test_deleting_the_rule_clears_rule_marks_and_keeps_a_user_mark(
    mw: World,
    rules: RuleService,
) -> None:
    by_rule = mw.put("a", series="s")
    by_user = mw.put("b", series="s", start=START + timedelta(days=1))
    mw.meetings.mark(by_user.id, True)
    rule = rules.create(RuleScope.SERIES, "s", RuleAction.AUTO_RECORD)
    assert state(mw, by_rule.id) == (True, MarkedBy.RULE)
    mw.notifier.areas.clear()

    rules.delete(rule.id)

    assert state(mw, by_rule.id)[0] is False
    assert state(mw, by_user.id) == (True, MarkedBy.USER)
    assert mw.notifier.areas == ["rules", "agenda"]


def test_deleting_a_rule_keeps_marks_another_auto_record_rule_still_covers(
    mw: World,
    rules: RuleService,
) -> None:
    meeting = mw.put(series="s", organiser="org@example.com")
    series = rules.create(RuleScope.SERIES, "s", RuleAction.AUTO_RECORD)
    rules.create(RuleScope.ORGANISER, "org@example.com", RuleAction.AUTO_RECORD)

    rules.delete(series.id)

    assert state(mw, meeting.id) == (True, MarkedBy.RULE)


def test_deleting_a_never_rule_marks_nothing_and_clears_nothing(
    mw: World,
    rules: RuleService,
) -> None:
    meeting = mw.put(series="s")
    mw.meetings.mark(meeting.id, True)
    rule = rules.create(RuleScope.SERIES, "s", RuleAction.NEVER)

    rules.delete(rule.id)

    assert state(mw, meeting.id) == (True, MarkedBy.USER)


def test_changing_auto_record_to_never_clears_its_rule_marks(
    mw: World,
    rules: RuleService,
) -> None:
    meeting = mw.put(series="s")
    rules.create(RuleScope.SERIES, "s", RuleAction.AUTO_RECORD)

    rules.create(RuleScope.SERIES, "s", RuleAction.NEVER)

    assert len(rules.list()) == 1
    assert state(mw, meeting.id)[0] is False


def test_the_same_series_from_two_accounts_is_matched_once(
    mw: World,
    rules: RuleService,
) -> None:
    mw.put("shared", account="a1", series="s")
    mw.put("shared", account="a2", series="s")
    (item,) = mw.meetings.agenda(NOW, NOW + timedelta(days=1))
    assert len(item.meeting.sources) == 2

    rules.create(RuleScope.SERIES, "s", RuleAction.AUTO_RECORD)

    assert mw.store.meetings_matching(RuleScope.SERIES, "s", NOW) == [item.meeting.id]
    assert state(mw, item.meeting.id) == (True, MarkedBy.RULE)
    assert rules.effective(item.meeting) is RuleAction.AUTO_RECORD
    assert len(rules.list()) == 1


def test_choosing_record_on_a_meeting_creates_no_rule(mw: World, rules: RuleService) -> None:
    meeting = mw.put(series="s")

    mw.meetings.mark(meeting.id, True)
    mw.meetings.skip(meeting.id, True)
    rules.apply_auto_record([meeting.id])

    assert rules.list() == []
    assert mw.store.list_rules() == []


def test_a_failing_notifier_does_not_undo_a_rule(mw: World, rules: RuleService) -> None:
    class Broken:
        def notify(self, area: str) -> None:
            raise RuntimeError("boom")

    service = RuleService(mw.store, mw.meetings, Broken(), mw.clock)  # type: ignore[arg-type]

    rule = service.create(RuleScope.SERIES, "s", RuleAction.NEVER)

    assert mw.store.list_rules() == [rule]


def test_nothing_the_user_owns_is_logged(
    mw: World,
    rules: RuleService,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    mw.put(title=SECRET_TITLE, organiser=SECRET_ORGANISER, series="secret-series")

    rule = rules.create(RuleScope.ORGANISER, SECRET_ORGANISER, RuleAction.AUTO_RECORD)
    rules.delete(rule.id)

    for secret in (SECRET_TITLE, SECRET_ORGANISER, "secret-series"):
        assert secret not in caplog.text


def test_a_sync_marks_a_later_arriving_occurrence_through_the_rule_service(
    mw: World,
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
        mw.store,
        Accounts(),  # type: ignore[arg-type]
        ProviderRegistry([fake_calendar_declaration(id="microsoft")]),
        lambda _vendor: script,
        mw.notifier,
        mw.clock,
        auto_record=rules,
    )

    service.sync_all()

    (meeting,) = mw.store.list_meetings(NOW, NOW + timedelta(days=1))
    assert (meeting.marked_for_recording, meeting.marked_by) == (True, MarkedBy.RULE)


# --- The user's clear beats any rule (R31). ---


def test_a_cleared_meeting_is_not_marked_again_by_a_later_sync(
    mw: World, rules: RuleService
) -> None:
    meeting = mw.put(series="s")
    rules.create(RuleScope.SERIES, "s", RuleAction.AUTO_RECORD)
    assert state(mw, meeting.id) == (True, MarkedBy.RULE)
    mw.meetings.mark(meeting.id, False)

    rules.apply_auto_record([meeting.id])

    assert state(mw, meeting.id) == (False, MarkedBy.CLEARED)


def test_a_cleared_meeting_is_left_alone_by_a_new_unrelated_rule(
    mw: World, rules: RuleService
) -> None:
    meeting = mw.put(series="s", organiser="boss@example.com")
    mw.meetings.mark(meeting.id, True)
    mw.meetings.mark(meeting.id, False)

    rules.create(RuleScope.ORGANISER, "boss@example.com", RuleAction.AUTO_RECORD)
    rules.create(RuleScope.ORGANISER, "boss@example.com", RuleAction.ALWAYS)
    rules.create(RuleScope.ORGANISER, "boss@example.com", RuleAction.AUTO_RECORD)

    assert state(mw, meeting.id) == (False, MarkedBy.CLEARED)


def test_saving_the_same_rule_again_does_not_mark_a_cleared_meeting(
    mw: World, rules: RuleService
) -> None:
    meeting = mw.put(series="s")
    rules.create(RuleScope.SERIES, "s", RuleAction.AUTO_RECORD)
    mw.meetings.mark(meeting.id, False)

    rules.create(RuleScope.SERIES, "s", RuleAction.AUTO_RECORD)

    assert state(mw, meeting.id) == (False, MarkedBy.CLEARED)


def test_deleting_a_rule_leaves_a_cleared_meeting_as_it_is(mw: World, rules: RuleService) -> None:
    meeting = mw.put(series="s")
    rule = rules.create(RuleScope.SERIES, "s", RuleAction.AUTO_RECORD)
    mw.meetings.mark(meeting.id, False)

    rules.delete(rule.id)

    assert state(mw, meeting.id) == (False, MarkedBy.CLEARED)


def test_marking_again_after_a_clear_is_the_users_mark(mw: World, rules: RuleService) -> None:
    meeting = mw.put(series="s")
    rule = rules.create(RuleScope.SERIES, "s", RuleAction.AUTO_RECORD)
    mw.meetings.mark(meeting.id, False)
    mw.meetings.mark(meeting.id, True)

    rules.delete(rule.id)

    assert state(mw, meeting.id) == (True, MarkedBy.USER)


def test_a_rescheduled_meeting_is_a_fresh_decision(mw: World, rules: RuleService) -> None:
    meeting = mw.put(series="s")
    rules.create(RuleScope.SERIES, "s", RuleAction.AUTO_RECORD)
    mw.meetings.mark(meeting.id, False)

    moved = mw.put(series="s", start=START + timedelta(hours=2))
    assert moved.id == meeting.id and state(mw, moved.id) == (False, MarkedBy.USER)
    rules.apply_auto_record([moved.id])

    assert state(mw, moved.id) == (True, MarkedBy.RULE)


def test_apply_auto_record_tells_no_one(mw: World, rules: RuleService) -> None:
    meeting = mw.put(series="s")
    rules.create(RuleScope.SERIES, "s", RuleAction.AUTO_RECORD)
    mw.notifier.areas.clear()

    rules.apply_auto_record([meeting.id])

    assert mw.notifier.areas == []


# --- A sync's auto-record cannot race a rule being changed. ---


class _SnapshotStore:
    """The store, except that the first `list_rules` (the sync's snapshot) is handed over and
    then held until `release` is set."""

    def __init__(self, store: CalendarStore) -> None:
        self._store = store
        self.pause_next = False
        self.snapshot_taken = threading.Event()
        self.release = threading.Event()

    def __getattr__(self, name: str) -> object:
        return getattr(self._store, name)

    def list_rules(self) -> list[RuleRecord]:
        rules = self._store.list_rules()
        if self.pause_next:
            self.pause_next = False
            self.snapshot_taken.set()
            assert self.release.wait(5)
        return rules


def test_a_rule_deleted_during_auto_record_leaves_no_orphan_mark(mw: World) -> None:
    store = _SnapshotStore(mw.store)
    rules = RuleService(store, mw.meetings, mw.notifier, mw.clock)  # type: ignore[arg-type]
    rule = rules.create(RuleScope.SERIES, "s", RuleAction.AUTO_RECORD)
    meeting = mw.put(series="s")  # arrives after the rule
    store.pause_next = True
    apply = threading.Thread(target=rules.apply_auto_record, args=([meeting.id],))
    apply.start()
    assert store.snapshot_taken.wait(5)  # apply_auto_record holds a snapshot that has the rule

    delete = threading.Thread(target=rules.delete, args=(rule.id,))
    delete.start()
    delete.join(0.5)  # unlocked, the delete finishes now; locked, it waits for the apply
    store.release.set()
    apply.join(5)
    delete.join(5)

    assert not apply.is_alive() and not delete.is_alive()
    assert state(mw, meeting.id) == (False, MarkedBy.USER)


# --- A rule made from a meeting: the core resolves the key (Task 38b, R43). ---


def test_a_series_rule_from_a_meeting_takes_the_meetings_series_key(
    mw: World, rules: RuleService
) -> None:
    meeting = mw.put(series="series-1", organiser="Boss@Example.com")

    rule = rules.create_for_meeting(meeting.id, RuleScope.SERIES, RuleAction.NEVER)

    assert (rule.scope, rule.key, rule.action) == (RuleScope.SERIES, "series-1", RuleAction.NEVER)
    assert rules.list() == [rule]
    assert mw.notifier.areas == ["rules", "agenda"]


def test_an_organiser_rule_from_a_meeting_takes_the_address_in_lower_case(
    mw: World, rules: RuleService
) -> None:
    meeting = mw.put(series="series-1", organiser="Boss@Example.COM")

    rule = rules.create_for_meeting(meeting.id, RuleScope.ORGANISER, RuleAction.ALWAYS)

    assert (rule.scope, rule.key, rule.action) == (
        RuleScope.ORGANISER,
        "boss@example.com",
        RuleAction.ALWAYS,
    )
    assert rules.effective(meeting) is RuleAction.ALWAYS


def test_an_unknown_meeting_is_refused_and_nothing_changes(mw: World, rules: RuleService) -> None:
    for scope in RuleScope:
        with pytest.raises(MeetingNotFound):
            rules.create_for_meeting("nope", scope, RuleAction.NEVER)

    assert rules.list() == [] and mw.notifier.areas == []


def test_a_meeting_without_a_series_key_gets_no_series_rule(mw: World, rules: RuleService) -> None:
    meeting = mw.put(series=None, title=SECRET_TITLE, organiser=SECRET_ORGANISER)

    with pytest.raises(NoRuleKey) as raised:
        rules.create_for_meeting(meeting.id, RuleScope.SERIES, RuleAction.NEVER)

    assert SECRET_TITLE not in str(raised.value) and SECRET_ORGANISER not in str(raised.value)
    assert rules.list() == [] and mw.notifier.areas == []
    # The organiser rule is still possible for the same meeting.
    rules.create_for_meeting(meeting.id, RuleScope.ORGANISER, RuleAction.NEVER)


@pytest.mark.parametrize("organiser", [None, "", "   "])
def test_a_meeting_without_an_organiser_gets_no_organiser_rule(
    mw: World, rules: RuleService, organiser: str | None
) -> None:
    meeting = mw.put(series="series-1", organiser=organiser, title=SECRET_TITLE)

    with pytest.raises(NoRuleKey) as raised:
        rules.create_for_meeting(meeting.id, RuleScope.ORGANISER, RuleAction.NEVER)

    assert SECRET_TITLE not in str(raised.value)
    assert rules.list() == [] and mw.notifier.areas == []
    rules.create_for_meeting(meeting.id, RuleScope.SERIES, RuleAction.NEVER)


def test_a_blank_series_key_gets_no_series_rule(mw: World, rules: RuleService) -> None:
    meeting = mw.put(series="  ")

    with pytest.raises(NoRuleKey):
        rules.create_for_meeting(meeting.id, RuleScope.SERIES, RuleAction.NEVER)

    assert rules.list() == []


def test_a_rule_from_a_meeting_replaces_the_rule_for_the_same_scope_and_key(
    mw: World, rules: RuleService
) -> None:
    meeting = mw.put(series="series-1")
    first = rules.create_for_meeting(meeting.id, RuleScope.SERIES, RuleAction.NEVER)

    second = rules.create_for_meeting(meeting.id, RuleScope.SERIES, RuleAction.ALWAYS)

    assert rules.list() == [second]
    assert second.id != first.id and second.action is RuleAction.ALWAYS


def test_a_rule_from_a_meeting_and_one_by_key_are_the_same_rule(
    mw: World, rules: RuleService
) -> None:
    meeting = mw.put(series="series-1")
    by_key = rules.create(RuleScope.SERIES, "series-1", RuleAction.NEVER)

    by_meeting = rules.create_for_meeting(meeting.id, RuleScope.SERIES, RuleAction.ALWAYS)

    assert rules.list() == [by_meeting] and by_meeting.id != by_key.id


def test_auto_record_from_a_meeting_marks_the_upcoming_meetings_of_the_series(
    mw: World, rules: RuleService
) -> None:
    first = mw.put("a", series="s")
    later = mw.put("b", series="s", start=START + timedelta(days=7))
    other = mw.put("c", series="other")

    rules.create_for_meeting(first.id, RuleScope.SERIES, RuleAction.AUTO_RECORD)

    assert state(mw, first.id) == (True, MarkedBy.RULE)
    assert state(mw, later.id) == (True, MarkedBy.RULE)
    assert state(mw, other.id)[0] is False


def test_auto_record_from_a_meeting_by_organiser_marks_that_organisers_meetings(
    mw: World, rules: RuleService
) -> None:
    mine = mw.put("a", organiser="Boss@Example.com")
    theirs = mw.put("b", organiser="other@example.com")

    rules.create_for_meeting(mine.id, RuleScope.ORGANISER, RuleAction.AUTO_RECORD)

    assert state(mw, mine.id) == (True, MarkedBy.RULE)
    assert state(mw, theirs.id)[0] is False


@pytest.mark.parametrize("action", [RuleAction.NEVER, RuleAction.ALWAYS])
def test_never_and_always_from_a_meeting_mark_nothing(
    mw: World, rules: RuleService, action: RuleAction
) -> None:
    meeting = mw.put(series="s")

    rules.create_for_meeting(meeting.id, RuleScope.SERIES, action)

    assert state(mw, meeting.id)[0] is False


def test_replacing_auto_record_from_a_meeting_clears_its_rule_marks(
    mw: World, rules: RuleService
) -> None:
    meeting = mw.put(series="s")
    rules.create_for_meeting(meeting.id, RuleScope.SERIES, RuleAction.AUTO_RECORD)

    rules.create_for_meeting(meeting.id, RuleScope.SERIES, RuleAction.NEVER)

    assert state(mw, meeting.id)[0] is False


def test_a_skipped_meeting_can_make_a_rule_and_stays_skipped(mw: World, rules: RuleService) -> None:
    meeting = mw.put(series="s")
    mw.meetings.skip(meeting.id, True)

    rule = rules.create_for_meeting(meeting.id, RuleScope.SERIES, RuleAction.AUTO_RECORD)

    assert rules.list() == [rule]
    assert mw.get(meeting.id).skipped is True


def test_an_ended_meeting_can_make_a_rule_and_is_not_marked(mw: World, rules: RuleService) -> None:
    ended = mw.put("old", series="s", start=NOW - timedelta(days=2))
    upcoming = mw.put("new", series="s")

    rule = rules.create_for_meeting(ended.id, RuleScope.SERIES, RuleAction.AUTO_RECORD)

    assert rules.list() == [rule]
    assert state(mw, ended.id)[0] is False
    assert state(mw, upcoming.id) == (True, MarkedBy.RULE)


def test_a_rule_from_a_meeting_does_not_overwrite_a_users_clear(
    mw: World, rules: RuleService
) -> None:
    meeting = mw.put(series="s")
    mw.meetings.mark(meeting.id, True)
    mw.meetings.mark(meeting.id, False)

    rules.create_for_meeting(meeting.id, RuleScope.SERIES, RuleAction.AUTO_RECORD)

    assert state(mw, meeting.id)[0] is False


def test_a_rule_from_a_meeting_waits_for_an_auto_record_that_holds_the_lock(
    mw: World,
) -> None:
    store = _SnapshotStore(mw.store)
    rules = RuleService(store, mw.meetings, mw.notifier, mw.clock)  # type: ignore[arg-type]
    meeting = mw.put(series="s")
    store.pause_next = True
    apply = threading.Thread(target=rules.apply_auto_record, args=([meeting.id],))
    apply.start()
    assert store.snapshot_taken.wait(5)
    created: list[RuleRecord] = []

    create = threading.Thread(
        target=lambda: created.append(
            rules.create_for_meeting(meeting.id, RuleScope.SERIES, RuleAction.NEVER)
        )
    )
    create.start()
    create.join(0.5)  # unlocked it finishes now; locked it waits for the apply
    waiting = create.is_alive()
    store.release.set()
    apply.join(5)
    create.join(5)

    assert waiting
    assert not apply.is_alive() and not create.is_alive()
    assert mw.store.list_rules() == created


def test_a_rule_from_a_meeting_and_a_delete_do_not_deadlock(mw: World, rules: RuleService) -> None:
    meeting = mw.put(series="s")
    errors: list[BaseException] = []

    def churn() -> None:
        try:
            for _ in range(25):
                rule = rules.create_for_meeting(
                    meeting.id, RuleScope.SERIES, RuleAction.AUTO_RECORD
                )
                with contextlib.suppress(RuleNotFound):
                    rules.delete(rule.id)
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=churn) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)

    assert not any(thread.is_alive() for thread in threads) and errors == []
    for remaining in rules.list():
        rules.delete(remaining.id)
    assert state(mw, meeting.id)[0] is False  # no rule: no orphan rule mark


def test_nothing_the_user_owns_is_logged_by_a_rule_from_a_meeting(
    mw: World, rules: RuleService, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    meeting = mw.put(title=SECRET_TITLE, organiser=SECRET_ORGANISER, series="secret-series")
    bare = mw.put("bare", title=SECRET_TITLE, organiser=None, series=None)

    for scope in RuleScope:
        rules.create_for_meeting(meeting.id, scope, RuleAction.AUTO_RECORD)
        with pytest.raises(NoRuleKey):
            rules.create_for_meeting(bare.id, scope, RuleAction.AUTO_RECORD)
    with pytest.raises(MeetingNotFound):
        rules.create_for_meeting("nope", RuleScope.SERIES, RuleAction.NEVER)
    rules.labels(rules.list())

    for secret in (SECRET_TITLE, SECRET_ORGANISER, "secret-series"):
        assert secret not in caplog.text


# --- The readable label of a rule. ---


def test_an_organiser_rules_label_is_its_address(mw: World, rules: RuleService) -> None:
    rule = rules.create(RuleScope.ORGANISER, "Boss@Example.com", RuleAction.NEVER)

    assert rules.labels([rule]) == {rule.id: "boss@example.com"}


def test_a_series_rules_label_is_the_title_of_its_latest_meeting(
    mw: World, rules: RuleService
) -> None:
    mw.put("a", series="s", title="Old name", start=START)
    mw.put("b", series="s", title="New name", start=START + timedelta(days=7))
    mw.put("c", series="other", title="Other")
    rule = rules.create(RuleScope.SERIES, "s", RuleAction.NEVER)

    assert rules.labels([rule]) == {rule.id: "New name"}


def test_a_series_rule_with_no_meeting_stored_has_no_label(mw: World, rules: RuleService) -> None:
    rule = rules.create(RuleScope.SERIES, "gone", RuleAction.NEVER)

    assert rules.labels([rule]) == {rule.id: None}


def test_labels_cover_every_rule_given_and_only_those(mw: World, rules: RuleService) -> None:
    mw.put("a", series="s", title="Standup")
    series = rules.create(RuleScope.SERIES, "s", RuleAction.NEVER)
    organiser = rules.create(RuleScope.ORGANISER, "org@example.com", RuleAction.ALWAYS)
    rules.create(RuleScope.SERIES, "other", RuleAction.NEVER)

    assert rules.labels([series, organiser]) == {
        series.id: "Standup",
        organiser.id: "org@example.com",
    }
    assert rules.labels([]) == {}


def test_a_label_is_not_stored_with_the_rule(mw: World, rules: RuleService) -> None:
    mw.put("a", series="s", title="Standup")
    rule = rules.create(RuleScope.SERIES, "s", RuleAction.NEVER)

    assert "label" not in type(rule).model_fields


def test_labels_is_one_query_however_many_series_rules(mw: World, rules: RuleService) -> None:
    made = []
    for n in range(30):
        mw.put(f"k{n}", series=f"s{n}", title=f"Title {n}")
        made.append(rules.create(RuleScope.SERIES, f"s{n}", RuleAction.NEVER))
    made.append(rules.create(RuleScope.ORGANISER, "org@example.com", RuleAction.NEVER))

    with selects(mw.store) as seen:
        labels = rules.labels(rules.list())

    assert len(seen) == 2, seen  # the list of rules, and one query for every title
    assert labels[made[7].id] == "Title 7" and len(labels) == 31
    with selects(mw.store) as seen:
        rules.labels(made)  # the caller has the rules already
    assert len(seen) == 1, seen


def test_labels_ask_the_store_for_no_titles_when_no_rule_is_a_series_rule(
    mw: World, rules: RuleService
) -> None:
    one = rules.create(RuleScope.ORGANISER, "a@example.com", RuleAction.NEVER)
    two = rules.create(RuleScope.ORGANISER, "b@example.com", RuleAction.ALWAYS)

    with selects(mw.store) as seen:
        labels = rules.labels([one, two])

    assert seen == []
    assert labels == {one.id: "a@example.com", two.id: "b@example.com"}


def test_an_organiser_address_padded_with_whitespace_makes_the_stripped_lower_case_rule(
    mw: World, rules: RuleService
) -> None:
    meeting = mw.put(organiser="  Boss@Example.com\n")

    rule = rules.create_for_meeting(meeting.id, RuleScope.ORGANISER, RuleAction.ALWAYS)

    assert rule.key == "boss@example.com"
    assert rules.effective(mw.get(meeting.id)) is RuleAction.ALWAYS
