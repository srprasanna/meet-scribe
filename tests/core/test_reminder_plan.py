"""The reminder planner (design D8): pure, so every case is a table row with a fixed `now`."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from scribe.core.calendar_types import (
    MarkedBy,
    MeetingRecord,
    Platform,
    RemindState,
    RuleAction,
)
from scribe.core.reminder_plan import Due, plan

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
LEAD = timedelta(minutes=2)
MIN = timedelta(minutes=1)


def meeting(
    mid: str = "m1",
    *,
    start: datetime = NOW + 2 * MIN,
    length: timedelta = timedelta(hours=1),
    state: RemindState = RemindState.PENDING,
    reminded_for: datetime | None = None,
    snooze_until: datetime | None = None,
    skipped: bool = False,
) -> MeetingRecord:
    return MeetingRecord(
        id=mid,
        ical_uid=mid,
        dedupe_key=mid,
        join_key="",
        start_utc=start,
        end_utc=start + length,
        title="SECRET-TITLE",
        organiser_name="",
        organiser_address="",
        series_key=None,
        platform=Platform.NONE,
        join_url=None,
        marked_for_recording=False,
        marked_by=MarkedBy.USER,
        skipped=skipped,
        remind_state=state,
        reminded_for_start_utc=reminded_for,
        snooze_until=snooze_until,
        updated_at=NOW,
    )


def no_rule(_: MeetingRecord) -> RuleAction | None:
    return None


def run(
    meetings: list[MeetingRecord],
    *,
    lead: timedelta = LEAD,
    rules: Callable[[MeetingRecord], RuleAction | None] = no_rule,
    now: datetime = NOW,
) -> list[Due]:
    return plan(now, meetings, rules, lead)


def test_meeting_in_lead_time_is_due_now() -> None:
    start = NOW + 2 * MIN
    assert run([meeting(start=start)]) == [Due("m1", start, NOW, False)]


def test_longer_lead_is_due_earlier() -> None:
    start = NOW + 15 * MIN
    assert run([meeting(start=start)], lead=10 * MIN) == [Due("m1", start, start - 10 * MIN, False)]


def test_zero_lead_is_due_at_start() -> None:
    start = NOW + 5 * MIN
    assert run([meeting(start=start)], lead=timedelta(0))[0].at == start


def test_future_meeting_is_returned_with_its_time_for_the_caller_to_schedule() -> None:
    start = NOW + timedelta(hours=3)
    assert run([meeting(start=start)]) == [Due("m1", start, start - LEAD, False)]


@pytest.mark.parametrize(
    ("minutes_ago", "listed"),
    [(0, True), (4, True), (9, True), (10, False), (25, False)],
)
def test_in_progress_window_is_ten_minutes(minutes_ago: int, listed: bool) -> None:
    start = NOW - minutes_ago * MIN
    expected = [Due("m1", start, NOW, True)] if listed else []
    assert run([meeting(start=start)]) == expected


def test_in_progress_just_inside_the_window_is_due() -> None:
    start = NOW - timedelta(minutes=10) + timedelta(microseconds=1)
    assert run([meeting(start=start)]) == [Due("m1", start, NOW, True)]


def test_started_meeting_that_has_ended_is_excluded() -> None:
    started = NOW - 5 * MIN
    assert run([meeting(start=started, length=5 * MIN)]) == []
    assert run([meeting(start=started, length=timedelta(minutes=4))]) == []
    assert len(run([meeting(start=started, length=timedelta(minutes=6))])) == 1


def test_shown_for_this_start_is_excluded() -> None:
    start = NOW + 2 * MIN
    shown = meeting(start=start, state=RemindState.SHOWN, reminded_for=start)
    assert run([shown]) == []
    in_progress = meeting(start=NOW - 4 * MIN, state=RemindState.SHOWN, reminded_for=NOW - 4 * MIN)
    assert run([in_progress]) == []


def test_reminded_for_start_alone_marks_it_shown_whatever_the_state() -> None:
    start = NOW + 2 * MIN
    assert run([meeting(start=start, reminded_for=start)]) == []


def test_moved_meeting_is_due_again() -> None:
    old, new = NOW + 2 * MIN, NOW + 30 * MIN
    moved = meeting(start=new, state=RemindState.SHOWN, reminded_for=old)
    assert run([moved]) == [Due("m1", new, new - LEAD, False)]


def test_skipped_is_excluded_by_state() -> None:
    assert run([meeting(state=RemindState.SKIPPED)]) == []


def test_skipped_is_excluded_by_flag() -> None:
    assert run([meeting(skipped=True)]) == []


def test_skipped_snoozed_meeting_is_excluded() -> None:
    snoozed = meeting(state=RemindState.SNOOZED, snooze_until=NOW, skipped=True)
    assert run([snoozed]) == []


def test_two_meetings_with_the_same_start_get_two_dues() -> None:
    start = NOW + 2 * MIN
    dues = run([meeting("b", start=start), meeting("a", start=start)])
    assert [d.meeting_id for d in dues] == ["a", "b"]


def test_overlapping_meetings_each_get_a_due() -> None:
    first = meeting("a", start=NOW + 2 * MIN, length=timedelta(hours=1))
    second = meeting("b", start=NOW + 20 * MIN, length=timedelta(hours=1))
    dues = run([first, second])
    assert [d.meeting_id for d in dues] == ["a", "b"]


@pytest.mark.parametrize(
    ("action", "listed"),
    [
        (RuleAction.NEVER, False),
        (RuleAction.ALWAYS, True),
        (RuleAction.AUTO_RECORD, True),
        (None, True),
    ],
)
def test_never_rule_excludes_other_rules_do_not(action: RuleAction | None, listed: bool) -> None:
    assert bool(run([meeting()], rules=lambda _m: action)) is listed


def test_rule_is_asked_per_meeting() -> None:
    def rules(m: MeetingRecord) -> RuleAction | None:
        return RuleAction.NEVER if m.id == "a" else None

    dues = run([meeting("a"), meeting("b")], rules=rules)
    assert [d.meeting_id for d in dues] == ["b"]


def test_snoozed_meeting_is_due_at_snooze_until() -> None:
    start = NOW + 30 * MIN
    until = NOW + MIN
    snoozed = meeting(start=start, state=RemindState.SNOOZED, snooze_until=until)
    assert run([snoozed]) == [Due("m1", start, until, False)]


def test_snoozed_meeting_woken_after_start_is_in_progress() -> None:
    start = NOW - 4 * MIN
    snoozed = meeting(start=start, state=RemindState.SNOOZED, snooze_until=start)
    assert run([snoozed]) == [Due("m1", start, NOW, True)]


def test_snoozed_meeting_woken_too_late_is_excluded() -> None:
    start = NOW - 25 * MIN
    snoozed = meeting(start=start, state=RemindState.SNOOZED, snooze_until=NOW - 20 * MIN)
    assert run([snoozed]) == []


def test_snooze_until_start_in_the_past_is_never_a_plain_due() -> None:
    start = NOW - MIN
    snoozed = meeting(start=start, state=RemindState.SNOOZED, snooze_until=start)
    assert [d.in_progress for d in run([snoozed])] == [True]
    assert run([snoozed], now=start + 11 * MIN) == []


def test_marked_meeting_started_is_not_reminded_in_progress() -> None:
    marked = meeting(start=NOW - 4 * MIN).model_copy(update={"marked_for_recording": True})
    assert run([marked]) == []


def test_marked_snoozed_meeting_started_is_not_reminded_in_progress() -> None:
    start = NOW - 4 * MIN
    marked = meeting(start=start, state=RemindState.SNOOZED, snooze_until=start).model_copy(
        update={"marked_for_recording": True}
    )
    assert run([marked]) == []


def test_marked_future_meeting_still_gets_its_lead_time_reminder() -> None:
    start = NOW + 30 * MIN
    marked = meeting(start=start).model_copy(update={"marked_for_recording": True})
    assert run([marked]) == [Due("m1", start, start - LEAD, False)]


@pytest.mark.parametrize("lead", [timedelta(0), 60 * MIN])
def test_at_is_start_minus_lead(lead: timedelta) -> None:
    start = NOW + 90 * MIN
    assert run([meeting(start=start)], lead=lead)[0].at == start - lead


def test_non_utc_now_gives_utc_instants() -> None:
    start = NOW + 30 * MIN
    local_now = NOW.astimezone(ZoneInfo("Asia/Kolkata"))
    [due] = run([meeting(start=start)], now=local_now)
    assert due.at.utcoffset() == timedelta(0)
    [live] = run([meeting(start=NOW - 4 * MIN)], now=local_now)
    assert live.at.utcoffset() == timedelta(0)
    assert live.at == NOW


def test_snoozed_meeting_that_ended_is_excluded() -> None:
    start = NOW - 30 * MIN
    snoozed = meeting(
        start=start, length=10 * MIN, state=RemindState.SNOOZED, snooze_until=NOW - 25 * MIN
    )
    assert run([snoozed]) == []


def test_snoozed_without_a_time_falls_back_to_the_lead() -> None:
    start = NOW + 30 * MIN
    assert run([meeting(start=start, state=RemindState.SNOOZED)]) == [
        Due("m1", start, start - LEAD, False)
    ]


def test_snooze_time_is_ignored_unless_snoozed() -> None:
    start = NOW + 30 * MIN
    pending = meeting(start=start, snooze_until=NOW)
    assert run([pending])[0].at == start - LEAD


def test_result_is_sorted_by_time_then_id_and_input_is_untouched() -> None:
    late = meeting("a", start=NOW + 60 * MIN)
    early = meeting("z", start=NOW + 10 * MIN)
    inputs = [late, early]
    assert [d.meeting_id for d in run(inputs)] == ["z", "a"]
    assert inputs == [late, early]


def test_empty_input() -> None:
    assert run([]) == []


def test_naive_now_is_rejected() -> None:
    with pytest.raises(ValueError, match="aware"):
        plan(datetime(2026, 12, 14, 12, 0), [meeting()], no_rule, LEAD)


def test_negative_lead_is_rejected() -> None:
    with pytest.raises(ValueError, match="lead"):
        run([meeting()], lead=timedelta(minutes=-1))


NEW_YORK = ZoneInfo("America/New_York")


def test_spring_forward_reminder_is_the_right_instant() -> None:
    # 2027-03-14: 02:00 EST jumps to 03:00 EDT. 03:30 EDT is 07:30Z; 60 minutes before is
    # 01:30 EST = 06:30Z (wall-clock arithmetic would give a time that does not exist).
    start = datetime(2027, 3, 14, 3, 30, tzinfo=NEW_YORK)
    now = datetime(2027, 3, 14, 6, 0, tzinfo=UTC)
    [due] = run([meeting(start=start)], lead=60 * MIN, now=now)
    assert due.at == datetime(2027, 3, 14, 6, 30, tzinfo=UTC)
    assert due.at.utcoffset() == timedelta(0)
    assert due.start == datetime(2027, 3, 14, 7, 30, tzinfo=UTC)


def test_01_30_local_on_spring_forward_day() -> None:
    start = datetime(2027, 3, 14, 1, 30, tzinfo=NEW_YORK)  # EST, 06:30Z
    now = datetime(2027, 3, 14, 5, 0, tzinfo=UTC)
    [due] = run([meeting(start=start)], lead=10 * MIN, now=now)
    assert due.at == datetime(2027, 3, 14, 6, 20, tzinfo=UTC)


@pytest.mark.parametrize(
    ("fold", "start_utc"),
    [(0, datetime(2026, 11, 1, 5, 30, tzinfo=UTC)), (1, datetime(2026, 11, 1, 6, 30, tzinfo=UTC))],
)
def test_01_30_local_on_fall_back_day_is_either_instant(fold: int, start_utc: datetime) -> None:
    # 2026-11-01 01:30 happens twice: first in EDT (05:30Z), then in EST (06:30Z).
    start = datetime(2026, 11, 1, 1, 30, fold=fold, tzinfo=NEW_YORK)
    now = datetime(2026, 11, 1, 4, 0, tzinfo=UTC)
    [due] = run([meeting(start=start)], lead=10 * MIN, now=now)
    assert due.start == start_utc
    assert due.at == start_utc - 10 * MIN


def test_fall_back_lead_crossing_the_repeated_hour() -> None:
    # 01:15 EST (06:15Z) minus 60 minutes is 01:15 EDT (05:15Z), not 00:15.
    start = datetime(2026, 11, 1, 1, 15, fold=1, tzinfo=NEW_YORK)
    now = datetime(2026, 11, 1, 4, 0, tzinfo=UTC)
    [due] = run([meeting(start=start)], lead=60 * MIN, now=now)
    assert due.at == datetime(2026, 11, 1, 5, 15, tzinfo=UTC)


def test_in_progress_across_dst_uses_instants() -> None:
    # Started 03:05 EDT (07:05Z) on spring-forward day; now 03:09 EDT: 4 minutes in.
    start = datetime(2027, 3, 14, 3, 5, tzinfo=NEW_YORK)
    now = datetime(2027, 3, 14, 7, 9, tzinfo=UTC)
    [due] = run([meeting(start=start)], now=now)
    assert due.in_progress is True
    assert due.at == now
