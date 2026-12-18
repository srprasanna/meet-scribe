"""MeetingService: the agenda, marking and skipping (meeting-reminders spec), over a real store.

Marking is data only: the last test checks that no recording code exists or is reachable.
"""

import ast
import logging
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import scribe
from scribe.core.calendar_types import (
    CalendarInfo,
    MarkedBy,
    MeetingRecord,
    Platform,
    RemindState,
    RuleAction,
    RuleScope,
    SourceEvent,
)
from scribe.core.meetings import AgendaItem, MeetingNotFound, MeetingService
from scribe.core.ports import ChangeArea
from scribe.storage.calendar import CalendarStore
from scribe.storage.database import Database
from tests.storage.helpers import opened

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
START = NOW + timedelta(hours=3)
SECRET_TITLE = "SECRET-TITLE"
SECRET_ORGANISER = "secret-organiser@example.com"
SECRET_URL = "https://teams.microsoft.com/l/meetup-join/SECRET-URL"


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


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = opened(tmp_path)
    yield database
    database.close()


@pytest.fixture
def w(db: Database) -> World:
    store = CalendarStore(db)
    for account in ("a1", "a2"):
        store.add_account(
            account_id=account,
            vendor_id="microsoft",
            address=f"{account}@example.com",
            display_name=account,
            client_id="client",
            authority=None,
            registration_source="own",
            now=NOW,
        )
        store.replace_calendars(account, [CalendarInfo("cal", "Calendar", True)])
        store.set_watched(account, ["cal"])
    return World(store)


DAY = (NOW - timedelta(days=1), NOW + timedelta(days=2))


def test_mark_and_clear(w: World) -> None:
    meeting = w.put()

    w.meetings.mark(meeting.id, True)
    marked = w.get(meeting.id)
    assert (marked.marked_for_recording, marked.marked_by) == (True, MarkedBy.USER)
    assert w.notifier.areas == ["agenda"]

    w.meetings.mark(meeting.id, False)
    assert w.get(meeting.id).marked_for_recording is False
    assert w.notifier.areas == ["agenda", "agenda"]


def test_a_user_mark_replaces_a_rule_mark(w: World) -> None:
    meeting = w.put()
    w.store.mark_by_rule(meeting.id)

    w.meetings.mark(meeting.id, True)

    assert w.get(meeting.id).marked_by is MarkedBy.USER


def test_marking_a_missing_meeting_is_refused_and_tells_no_one(w: World) -> None:
    with pytest.raises(MeetingNotFound):
        w.meetings.mark("nope", True)
    with pytest.raises(MeetingNotFound):
        w.meetings.skip("nope", True)
    assert w.notifier.areas == []


def test_a_cancelled_meeting_takes_its_mark_with_it(w: World) -> None:
    meeting = w.put()
    w.meetings.mark(meeting.id, True)

    summary = w.store.apply_events("a1", "cal", [], ["a1-uid-1"], replace_all=False, now=NOW)

    assert meeting.id in summary.deleted
    assert w.store.get_meeting(meeting.id) is None
    assert w.meetings.agenda(*DAY) == []


def test_skip_and_unskip(w: World) -> None:
    meeting = w.put()

    w.meetings.skip(meeting.id, True)
    skipped = w.get(meeting.id)
    assert (skipped.skipped, skipped.remind_state) == (True, RemindState.SKIPPED)
    assert w.notifier.areas == ["agenda"]

    w.meetings.skip(meeting.id, False)
    assert w.get(meeting.id).skipped is False


def test_the_agenda_lists_meetings_in_time_order_with_their_accounts(w: World) -> None:
    late = w.put("late", start=START + timedelta(hours=2))
    early = w.put("early", start=START)
    w.put("outside", start=NOW + timedelta(days=5))
    w.put("early", account="a2", start=START)  # the same meeting through a second account

    items = w.meetings.agenda(*DAY)

    assert [i.meeting.id for i in items] == [early.id, late.id]
    assert items[0].account_addresses == ("a1@example.com", "a2@example.com")
    assert items[1].account_addresses == ("a1@example.com",)
    assert all(isinstance(i, AgendaItem) and i.rule is None for i in items)


def test_a_never_remind_rule_keeps_the_meeting_in_the_agenda(w: World) -> None:
    meeting = w.put(series="series-1")
    w.store.add_rule(RuleScope.SERIES, "series-1", RuleAction.NEVER, NOW)

    (item,) = w.meetings.agenda(*DAY)

    assert item.meeting.id == meeting.id
    assert item.rule is RuleAction.NEVER


def test_the_series_rule_beats_the_organiser_rule_in_the_agenda(w: World) -> None:
    w.put("s", series="series-1", organiser="Org@Example.com")
    w.put("o", organiser="ORG@example.com", start=START + timedelta(hours=1))
    w.store.add_rule(RuleScope.SERIES, "series-1", RuleAction.NEVER, NOW)
    w.store.add_rule(RuleScope.ORGANISER, "org@example.com", RuleAction.ALWAYS, NOW)

    series, organiser = w.meetings.agenda(*DAY)

    assert series.rule is RuleAction.NEVER
    assert organiser.rule is RuleAction.ALWAYS


def test_nothing_the_user_owns_is_logged(w: World, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    meeting = w.put(title=SECRET_TITLE, organiser=SECRET_ORGANISER, join_url=SECRET_URL)

    w.meetings.mark(meeting.id, True)
    w.meetings.skip(meeting.id, True)
    items = w.meetings.agenda(*DAY)

    assert repr(items) and caplog.text.count(SECRET_TITLE) == 0
    for secret in (SECRET_TITLE, SECRET_ORGANISER, SECRET_URL):
        assert secret not in caplog.text
        assert secret not in repr(items)


# --- Marking never records. ---

_AUDIO_NAMES = {
    "audio",
    "capture",
    "sounddevice",
    "pyaudio",
    "pyaudiowpatch",
    "soundcard",
    "alsaaudio",
    "pulsectl",
    "soundfile",
    "wasapi",
}


def _imported_names(tree: ast.AST) -> Iterator[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.module
            for alias in node.names:
                yield f"{node.module}.{alias.name}"


def test_no_recording_code_is_reachable() -> None:
    root = Path(scribe.__file__).parent
    offenders = [
        f"{path.relative_to(root)}: {name}"
        for path in root.rglob("*.py")
        for name in _imported_names(ast.parse(path.read_text(encoding="utf-8")))
        if _AUDIO_NAMES & {part.lower() for part in name.split(".")}
    ]
    assert offenders == []
    assert not [p for p in root.rglob("*") if p.is_dir() and p.name in _AUDIO_NAMES]

    forbidden = {"record", "start_recording", "stop_recording", "capture", "start_capture"}
    assert not forbidden & set(dir(MeetingService))
