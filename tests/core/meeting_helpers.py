"""Helpers for the meeting and rule tests: a real calendar store with two watched accounts."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import event

from scribe.core.calendar_types import MeetingRecord, Platform, SourceEvent
from scribe.core.meetings import MeetingService
from scribe.core.ports import ChangeArea
from scribe.storage.calendar import CalendarStore

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
START = NOW + timedelta(hours=3)
SECRET_TITLE = "SECRET-TITLE"
SECRET_ORGANISER = "secret-organiser@example.com"
SECRET_URL = "https://teams.microsoft.com/l/meetup-join/SECRET-URL"


@contextmanager
def selects(store: CalendarStore) -> Iterator[list[str]]:
    """The SELECT statements the store's database runs inside the block."""
    seen: list[str] = []
    engine = store._db._engine  # pyright: ignore[reportPrivateUsage]
    assert engine is not None

    def record(conn: object, cursor: object, statement: str, *rest: object) -> None:
        if statement.lstrip().upper().startswith("SELECT"):
            seen.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


class Notifier:
    def __init__(self) -> None:
        self.areas: list[ChangeArea] = []

    def notify(self, area: ChangeArea) -> None:
        self.areas.append(area)


@dataclass
class Clock:
    now: datetime = NOW

    def __call__(self) -> datetime:
        return self.now


@dataclass
class World:
    store: CalendarStore
    notifier: Notifier = field(default_factory=Notifier)
    clock: Clock = field(default_factory=Clock)

    def __post_init__(self) -> None:
        self.meetings = MeetingService(self.store, self.notifier, self.clock)

    def put(
        self,
        key: str = "uid-1",
        *,
        account: str = "a1",
        start: datetime = START,
        series: str | None = None,
        organiser: str | None = "org@example.com",
        title: str = "Standup",
        join_url: str | None = None,
        event_id: str | None = None,
    ) -> MeetingRecord:
        event = SourceEvent(
            account_id=account,
            calendar_id="cal",
            event_id=event_id or f"{account}-{key}",
            etag=None,
            ical_uid=key,
            series_key=series,
            dedupe_key=key,
            title=title,
            start=start,
            end=start + timedelta(hours=1),
            organiser_name="Org",
            organiser_address=organiser,
            platform=Platform.TEAMS if join_url else Platform.NONE,
            join_url=join_url,
        )
        summary = self.store.apply_events(account, "cal", [event], [], replace_all=False, now=NOW)
        (meeting_id,) = summary.changed
        meeting = self.store.get_meeting(meeting_id)
        assert meeting is not None
        return meeting

    def get(self, meeting_id: str) -> MeetingRecord:
        meeting = self.store.get_meeting(meeting_id)
        assert meeting is not None
        return meeting
