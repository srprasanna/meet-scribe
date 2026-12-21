"""Helpers shared by the calendar sync tests and the rule tests: a scripted provider and
source-event builders."""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from scribe.core.calendar_types import (
    AccountRecord,
    Platform,
    SourceEvent,
    SyncResult,
    WatchedCalendar,
    Window,
)
from tests.core.test_calendar_accounts_signin import NOW

FAKE = "fake-calendar"
SECRET_TITLE = "SECRET-TITLE"
SECRET_URL = "https://teams.microsoft.com/l/meetup-join/SECRET-URL"
SECRET_POSITION = "SECRET-POSITION"
SECRET_CALENDAR = "secret-calendar@example.com"
SOON = NOW + timedelta(hours=2)


# --- A scripted provider. ---


type Answer = SyncResult | Exception | Callable[[Call], SyncResult]


@dataclass(frozen=True)
class Call:
    account_id: str
    calendar_id: str
    position: str | None
    window: Window


@dataclass
class Script:
    """Answers `sync` from a queue per (account, calendar); an empty queue is an empty delta."""

    answers: dict[tuple[str, str], list[Answer]] = field(default_factory=lambda: {})
    calls: list[Call] = field(default_factory=lambda: [])

    def add(self, account_id: str, calendar_id: str, *answers: Answer) -> None:
        self.answers.setdefault((account_id, calendar_id), []).extend(answers)

    def sync(
        self,
        account: AccountRecord,
        calendar: WatchedCalendar,
        position: str | None,
        window: Window,
    ) -> SyncResult:
        call = Call(account.id, calendar.calendar_id, position, window)
        self.calls.append(call)
        queue = self.answers.get((account.id, calendar.calendar_id), [])
        if not queue:
            return SyncResult([], [], position, full=position is None)
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, SyncResult):
            return answer
        return answer(call)


def ev(
    account_id: str,
    event_id: str,
    *,
    calendar_id: str = "cal-1",
    key: str | None = None,
    start: datetime = SOON,
    minutes: int = 30,
    title: str = SECRET_TITLE,
    join_url: str | None = SECRET_URL,
) -> SourceEvent:
    key = key or f"uid-{event_id}"
    return SourceEvent(
        account_id=account_id,
        calendar_id=calendar_id,
        event_id=event_id,
        etag=None,
        ical_uid=key,
        series_key=key,
        dedupe_key=key,
        title=title,
        start=start,
        end=start + timedelta(minutes=minutes),
        organiser_name="Org",
        organiser_address="org@example.com",
        platform=Platform.TEAMS if join_url else Platform.NONE,
        join_url=join_url,
    )


def full(*events: SourceEvent, position: str | None = "pos-1") -> SyncResult:
    return SyncResult(list(events), [], position, full=True)


def delta(
    *events: SourceEvent, removed: tuple[str, ...] = (), position: str | None = "pos-2"
) -> SyncResult:
    return SyncResult(list(events), list(removed), position, full=False)
