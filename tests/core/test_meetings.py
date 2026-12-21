"""MeetingService: the agenda, marking and skipping (meeting-reminders spec), over a real store.

Marking is data only: the last test checks that no recording code exists or is reachable.
"""

import ast
import logging
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

import scribe
from scribe.core.calendar_types import MarkedBy, RemindState, RuleAction, RuleScope
from scribe.core.meetings import AgendaItem, MeetingNotFound, MeetingService, NoJoinUrl
from tests.core.meeting_helpers import (
    NOW,
    SECRET_ORGANISER,
    SECRET_TITLE,
    SECRET_URL,
    START,
    World,
)

DAY = (NOW - timedelta(days=1), NOW + timedelta(days=2))


def test_mark_and_clear(mw: World) -> None:
    meeting = mw.put()

    mw.meetings.mark(meeting.id, True)
    marked = mw.get(meeting.id)
    assert (marked.marked_for_recording, marked.marked_by) == (True, MarkedBy.USER)
    assert mw.notifier.areas == ["agenda"]

    mw.meetings.mark(meeting.id, False)
    assert mw.get(meeting.id).marked_for_recording is False
    assert mw.notifier.areas == ["agenda", "agenda"]


def test_clearing_a_meeting_that_is_not_marked_changes_nothing_and_tells_no_one(
    mw: World,
) -> None:
    meeting = mw.put()
    before = mw.get(meeting.id)

    mw.meetings.mark(meeting.id, False)

    assert mw.get(meeting.id) == before
    assert before.marked_by is not MarkedBy.CLEARED
    assert mw.notifier.areas == []
    assert mw.store.mark_by_rule(meeting.id) is True  # no clear was recorded


def test_clearing_a_missing_meeting_is_refused(mw: World) -> None:
    with pytest.raises(MeetingNotFound):
        mw.meetings.mark("nope", False)


def test_join_url_is_read_from_the_store_each_time(mw: World) -> None:
    meeting = mw.put(join_url=SECRET_URL)
    assert mw.meetings.join_url(meeting.id) == SECRET_URL

    mw.put(join_url=SECRET_URL + "-2")
    assert mw.meetings.join_url(meeting.id) == SECRET_URL + "-2"


def test_join_url_of_a_meeting_without_one_or_a_missing_meeting(mw: World) -> None:
    meeting = mw.put()
    with pytest.raises(NoJoinUrl):
        mw.meetings.join_url(meeting.id)
    with pytest.raises(MeetingNotFound):
        mw.meetings.join_url("nope")


def test_a_user_mark_replaces_a_rule_mark(mw: World) -> None:
    meeting = mw.put()
    mw.store.mark_by_rule(meeting.id)

    mw.meetings.mark(meeting.id, True)

    assert mw.get(meeting.id).marked_by is MarkedBy.USER


def test_marking_a_missing_meeting_is_refused_and_tells_no_one(mw: World) -> None:
    with pytest.raises(MeetingNotFound):
        mw.meetings.mark("nope", True)
    with pytest.raises(MeetingNotFound):
        mw.meetings.skip("nope", True)
    assert mw.notifier.areas == []


def test_a_cancelled_meeting_takes_its_mark_with_it(mw: World) -> None:
    meeting = mw.put()
    mw.meetings.mark(meeting.id, True)

    summary = mw.store.apply_events("a1", "cal", [], ["a1-uid-1"], replace_all=False, now=NOW)

    assert meeting.id in summary.deleted
    assert mw.store.get_meeting(meeting.id) is None
    assert mw.meetings.agenda(*DAY) == []


def test_skip_and_unskip(mw: World) -> None:
    meeting = mw.put()

    mw.meetings.skip(meeting.id, True)
    skipped = mw.get(meeting.id)
    assert (skipped.skipped, skipped.remind_state) == (True, RemindState.SKIPPED)
    assert mw.notifier.areas == ["agenda"]

    mw.meetings.skip(meeting.id, False)
    assert mw.get(meeting.id).skipped is False


def test_the_agenda_lists_meetings_in_time_order_with_their_accounts(mw: World) -> None:
    late = mw.put("late", start=START + timedelta(hours=2))
    early = mw.put("early", start=START)
    mw.put("outside", start=NOW + timedelta(days=5))
    mw.put("early", account="a2", start=START)  # the same meeting through a second account

    items = mw.meetings.agenda(*DAY)

    assert [i.meeting.id for i in items] == [early.id, late.id]
    assert items[0].account_addresses == ("a1@example.com", "a2@example.com")
    assert items[1].account_addresses == ("a1@example.com",)
    assert all(isinstance(i, AgendaItem) and i.rule is None for i in items)


def test_the_agenda_orders_by_start_then_id(mw: World) -> None:
    ids = sorted(mw.put(key, start=START).id for key in ("c", "a", "b"))
    later = mw.put("later", start=START + timedelta(hours=1))

    assert [i.meeting.id for i in mw.meetings.agenda(*DAY)] == [*ids, later.id]


def test_a_never_remind_rule_keeps_the_meeting_in_the_agenda(mw: World) -> None:
    meeting = mw.put(series="series-1")
    mw.store.add_rule(RuleScope.SERIES, "series-1", RuleAction.NEVER, NOW)

    (item,) = mw.meetings.agenda(*DAY)

    assert item.meeting.id == meeting.id
    assert item.rule is RuleAction.NEVER


def test_the_series_rule_beats_the_organiser_rule_in_the_agenda(mw: World) -> None:
    mw.put("s", series="series-1", organiser="Org@Example.com")
    mw.put("o", organiser="ORG@example.com", start=START + timedelta(hours=1))
    mw.store.add_rule(RuleScope.SERIES, "series-1", RuleAction.NEVER, NOW)
    mw.store.add_rule(RuleScope.ORGANISER, "org@example.com", RuleAction.ALWAYS, NOW)

    series, organiser = mw.meetings.agenda(*DAY)

    assert series.rule is RuleAction.NEVER
    assert organiser.rule is RuleAction.ALWAYS


def test_nothing_the_user_owns_is_logged(mw: World, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    meeting = mw.put(title=SECRET_TITLE, organiser=SECRET_ORGANISER, join_url=SECRET_URL)

    mw.meetings.mark(meeting.id, True)
    mw.meetings.skip(meeting.id, True)
    items = mw.meetings.agenda(*DAY)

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


class _Raising:
    def notify(self, area: str) -> None:
        raise RuntimeError("boom")


def test_mark_and_skip_persist_and_do_not_raise_when_the_notifier_fails(mw: World) -> None:
    meeting = mw.put()
    service = MeetingService(mw.store, _Raising(), mw.clock)  # type: ignore[arg-type]

    service.mark(meeting.id, True)
    service.skip(meeting.id, True)

    stored = mw.get(meeting.id)
    assert stored.marked_for_recording is True and stored.skipped is True


def test_a_cleared_meeting_shows_as_not_marked_in_the_agenda(mw: World) -> None:
    meeting = mw.put()
    mw.meetings.mark(meeting.id, True)
    mw.meetings.mark(meeting.id, False)

    (item,) = mw.meetings.agenda(*DAY)

    assert item.meeting.marked_for_recording is False
