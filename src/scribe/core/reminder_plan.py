"""Which meetings are due a reminder, and when (design D8). Pure: no clock, no I/O.

The caller passes `now`, the agenda, a rule lookup and the lead time; it gets back the reminders
to show. `at` is when each is due and may be in the future: the caller schedules it, and shows
the ones whose `at` has passed. A meeting is left out when it

- ended (`end <= now`);
- is skipped (the flag or the `skipped` state) or its effective rule is `never`;
- was already reminded for its current start (`reminded_for_start_utc == start_utc`), so a moved
  meeting, whose state was reset, is due again; or
- started 10 minutes ago or more and is not snoozed (it is too late for a reminder).

Timing: `at` is `start - lead`; for a snoozed meeting (state `snoozed` with `snooze_until`) it is
`snooze_until`, even after the 10-minute window, because the user asked for it; for a meeting
with `start <= now < start + 10 min` it is `now` and `in_progress` is True. Every instant in the
result is UTC, and the arithmetic is done on UTC instants, so a lead time that crosses a
daylight-saving change is exact. All-day and declined events are not in the agenda, and a meeting
in the agenda is never filtered by its title: titles are not read here.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from scribe.core.calendar_types import MeetingRecord, RemindState, RuleAction

__all__ = ["IN_PROGRESS_WINDOW", "Due", "plan"]

IN_PROGRESS_WINDOW = timedelta(minutes=10)


@dataclass(frozen=True)
class Due:
    """A reminder to show at `at` for the meeting that starts at `start` (both UTC)."""

    meeting_id: str
    start: datetime
    at: datetime
    in_progress: bool


def plan(
    now: datetime,
    meetings: Sequence[MeetingRecord],
    rules: Callable[[MeetingRecord], RuleAction | None],
    lead: timedelta,
) -> list[Due]:
    """The reminders due for `meetings`, soonest first (then by meeting id).

    Raises `ValueError` for a naive `now` or a negative `lead`.
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be an aware datetime")
    if lead < timedelta(0):
        raise ValueError("lead must not be negative")
    now = now.astimezone(UTC)
    dues: list[Due] = []
    for meeting in meetings:
        due = _due(now, meeting, rules, lead)
        if due is not None:
            dues.append(due)
    dues.sort(key=lambda d: (d.at, d.start, d.meeting_id))
    return dues


def _due(
    now: datetime,
    meeting: MeetingRecord,
    rules: Callable[[MeetingRecord], RuleAction | None],
    lead: timedelta,
) -> Due | None:
    start = meeting.start_utc.astimezone(UTC)
    end = meeting.end_utc.astimezone(UTC)
    if end <= now or meeting.skipped or meeting.remind_state is RemindState.SKIPPED:
        return None
    snoozed_until = (
        meeting.snooze_until.astimezone(UTC)
        if meeting.remind_state is RemindState.SNOOZED and meeting.snooze_until is not None
        else None
    )
    reminded = meeting.reminded_for_start_utc
    if snoozed_until is None and reminded is not None and reminded.astimezone(UTC) == start:
        return None
    if rules(meeting) is RuleAction.NEVER:
        return None
    if snoozed_until is not None:
        return Due(meeting.id, start, snoozed_until, False)
    if start <= now:
        if now - start >= IN_PROGRESS_WINDOW:
            return None
        return Due(meeting.id, start, now, True)
    return Due(meeting.id, start, start - lead, False)
