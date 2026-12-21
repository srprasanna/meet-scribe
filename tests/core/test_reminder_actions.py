"""Reminder actions (design D7): what the four buttons of a reminder do.

Real calendar store, real meeting service, real notification service over a fake sender, and
the real scheduler where offering matters. Nothing here records anything.
"""

import ast
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

import scribe
from scribe.core.calendar_types import MarkedBy, RemindState
from scribe.core.meetings import effective_action
from scribe.core.reminder_actions import ReminderActions
from scribe.core.reminder_plan import plan
from scribe.core.reminder_settings import ReminderSettings
from scribe.core.reminders import ReminderScheduler, notification_id
from scribe.core.rules import RuleService
from scribe.notifications.categories import BUILTIN_CATEGORIES
from scribe.notifications.service import NotificationService
from scribe.system.urlopen import SystemUrlOpener
from tests.core.meeting_helpers import START, World
from tests.fakes.notifier import FakeNotifier
from tests.fakes.openers import FakeUrlOpener
from tests.fakes.settings import FakeSettings

MIN = timedelta(minutes=1)
LEAD = 2 * MIN
URL = "https://teams.microsoft.com/l/meetup-join/ABC-SECRET"
ACTIONS = ("record", "join-record", "snooze", "skip")


class Setup:
    def __init__(
        self, world: World, opener: Any = None, sender: FakeNotifier | None = None
    ) -> None:
        self.world = world
        self.opener = opener if opener is not None else FakeUrlOpener()
        self.sender = sender or FakeNotifier()
        self.settings = FakeSettings()
        self.events: list[Any] = []
        self.service = NotificationService(
            self.sender, self.settings, BUILTIN_CATEGORIES, self.events.append, lambda _: None
        )
        self.pokes = 0
        self.rules = RuleService(world.store, world.meetings, world.notifier, world.clock)
        self.actions = ReminderActions(
            world.meetings,
            world.store,
            self.opener,
            self.service,
            world.clock,
            world.notifier,
            self.poke,
        )

    def poke(self) -> None:
        self.pokes += 1

    def handlers(self, meeting_id: str) -> dict[str, Callable[[], None]]:
        nid = notification_id(meeting_id, self.world.get(meeting_id).start_utc)
        return dict(self.actions.handlers_for(nid, meeting_id))

    def at(self, moment: datetime) -> None:
        self.world.clock.now = moment

    def due(self, meeting_id: str) -> Any:
        meeting = self.world.get(meeting_id)
        found = plan(
            self.world.clock.now,
            [meeting],
            lambda m: effective_action(m, self.rules.list()),
            LEAD,
        )
        return found[0] if found else None


@pytest.fixture
def s(mw: World) -> Setup:
    return Setup(mw)


def test_handlers_for_gives_all_four_actions(s: Setup) -> None:
    meeting = s.world.put(join_url=URL)
    assert set(s.handlers(meeting.id)) == set(ACTIONS)


def test_record_marks_by_user_and_records_nothing(s: Setup) -> None:
    meeting = s.world.put(join_url=URL)
    s.handlers(meeting.id)["record"]()
    after = s.world.get(meeting.id)
    assert after.marked_for_recording and after.marked_by is MarkedBy.USER
    assert s.opener.urls == []
    assert s.rules.list() == []
    assert s.world.store.list_rules() == []
    assert "agenda" in s.world.notifier.areas


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_join_and_record_marks_then_opens_the_same_url(world_platform: Any, platform: str) -> None:
    world, opened = world_platform(platform)
    meeting = world.put(join_url=URL)
    setup = Setup(world, opener=opened.opener)
    setup.handlers(meeting.id)["join-record"]()
    assert world.get(meeting.id).marked_for_recording
    assert opened.urls == [URL]


@pytest.fixture
def world_platform(mw: World) -> Callable[[str], tuple[World, Any]]:
    class Opened:
        def __init__(self, platform: str) -> None:
            self.urls: list[str] = []
            if platform == "win32":
                self.opener = SystemUrlOpener(
                    "win32", startfile=lambda url: self.urls.append(url), run=_fail
                )
            else:
                self.opener = SystemUrlOpener(
                    "linux", run=lambda args, **_: self.urls.append(args[1]), env={}
                )

    return lambda platform: (mw, Opened(platform))


def _fail(*_: Any, **__: Any) -> None:
    raise AssertionError("not for this platform")


def test_join_reads_the_current_url_at_click_time(s: Setup) -> None:
    meeting = s.world.put(join_url=URL)
    handlers = s.handlers(meeting.id)
    moved = "https://zoom.us/j/999"
    s.world.put(join_url=moved)  # a sync moved the meeting's link after the reminder was shown
    assert s.world.get(meeting.id).join_url == moved
    handlers["join-record"]()
    assert s.opener.urls == [moved]


def test_join_opener_oserror_keeps_mark_and_raises_in_app_notice_only(mw: World) -> None:
    sender = FakeNotifier()
    s = Setup(mw, opener=FakeUrlOpener(error=OSError("no browser")), sender=sender)
    meeting = mw.put(join_url=URL)
    s.handlers(meeting.id)["join-record"]()
    assert mw.get(meeting.id).marked_for_recording
    (notice,) = s.service.notices()
    assert notice.title == "The link did not open"
    assert URL in notice.body
    assert notice.key == f"link-failed:{meeting.id}"
    assert all(URL not in n.title + n.body for n in sender.sent)
    assert sender.sent == []


def test_join_failure_notice_does_not_stack(mw: World) -> None:
    s = Setup(mw, opener=FakeUrlOpener(error=OSError("x")))
    meeting = mw.put(join_url=URL)
    s.handlers(meeting.id)["join-record"]()
    s.handlers(meeting.id)["join-record"]()
    assert len(s.service.notices()) == 1


def test_join_any_opener_exception_is_contained(mw: World) -> None:
    s = Setup(mw, opener=FakeUrlOpener(error=RuntimeError("boom")))
    meeting = mw.put(join_url=URL)
    s.handlers(meeting.id)["join-record"]()
    assert mw.get(meeting.id).marked_for_recording
    assert len(s.service.notices()) == 1


def test_join_refused_url_is_not_opened_but_still_marked(s: Setup) -> None:
    meeting = s.world.put(join_url="http://insecure.example.com/x")
    s.handlers(meeting.id)["join-record"]()
    assert s.world.get(meeting.id).marked_for_recording
    assert s.opener.urls == []


def test_join_without_join_url_marks_and_shows_nothing(s: Setup) -> None:
    meeting = s.world.put(join_url=None)
    s.handlers(meeting.id)["join-record"]()
    assert s.world.get(meeting.id).marked_for_recording
    assert s.opener.urls == []
    assert s.service.notices() == []


def test_no_join_url_means_the_scheduler_does_not_offer_join_record(mw: World) -> None:
    s = Setup(mw)
    mw.put("a", join_url=URL, title="With link")
    mw.put("b", join_url=None, title="Without link")
    s.at(START - LEAD)
    assert _scheduler(s).run_once() == 2
    offered = {n.title: {a.id for a in n.actions} for n in s.sender.sent}
    assert offered == {
        "With link": {"record", "join-record", "snooze", "skip"},
        "Without link": {"record", "snooze", "skip"},
    }


def test_snooze_with_ten_minutes_left_is_due_one_minute_later(s: Setup) -> None:
    meeting = s.world.put()
    s.at(START - 10 * MIN)
    s.handlers(meeting.id)["snooze"]()
    due = s.due(meeting.id)
    assert due is not None and due.at == START - 9 * MIN
    assert s.pokes == 1
    assert s.world.get(meeting.id).remind_state is RemindState.SNOOZED


def test_snooze_with_thirty_seconds_left_is_due_at_the_start(s: Setup) -> None:
    meeting = s.world.put()
    s.at(START - timedelta(seconds=30))
    s.handlers(meeting.id)["snooze"]()
    due = s.due(meeting.id)
    assert due is not None and due.at == START


def test_skip_leaves_the_plan_empty_and_pokes(s: Setup) -> None:
    meeting = s.world.put()
    s.at(START - LEAD)
    assert s.due(meeting.id) is not None
    s.handlers(meeting.id)["skip"]()
    assert s.due(meeting.id) is None
    assert s.world.get(meeting.id).skipped
    assert s.pokes == 1


@pytest.mark.parametrize("action", ACTIONS)
def test_same_action_twice_acts_once(s: Setup, action: str) -> None:
    meeting = s.world.put(join_url=URL)
    s.at(START - 10 * MIN)
    handler = s.handlers(meeting.id)[action]
    handler()
    areas = list(s.world.notifier.areas)
    pokes = s.pokes
    opened = list(s.opener.urls)
    handler()
    assert s.world.notifier.areas == areas
    assert s.pokes == pokes
    assert s.opener.urls == opened
    assert len(opened) <= 1


def test_a_second_click_does_not_undo_a_later_user_change(s: Setup) -> None:
    meeting = s.world.put()
    handler = s.handlers(meeting.id)["record"]
    handler()
    s.world.meetings.mark(meeting.id, False)  # the user clears it
    handler()
    assert not s.world.get(meeting.id).marked_for_recording


def test_two_threads_clicking_at_once_act_once(mw: World) -> None:
    class Slow:
        def __init__(self) -> None:
            self.urls: list[str] = []

        def open(self, url: str) -> None:
            time.sleep(0.05)
            self.urls.append(url)

    slow = Slow()
    s = Setup(mw, opener=slow)
    meeting = mw.put(join_url=URL)
    handler = s.handlers(meeting.id)["join-record"]
    barrier = threading.Barrier(2)

    def click() -> None:
        barrier.wait()
        handler()

    threads = [threading.Thread(target=click) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert slow.urls == [URL]


def test_snooze_clicked_by_two_threads_pokes_once(mw: World) -> None:
    s = Setup(mw)
    meeting = mw.put()
    s.at(START - 10 * MIN)
    handler = s.handlers(meeting.id)["snooze"]
    barrier = threading.Barrier(2)

    def click() -> None:
        barrier.wait()
        handler()

    threads = [threading.Thread(target=click) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert s.pokes == 1


@pytest.mark.parametrize("action", ACTIONS)
def test_vanished_meeting_is_a_quiet_no_op(
    s: Setup, action: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    meeting = s.world.put(join_url=URL)
    handler = s.handlers(meeting.id)[action]
    s.world.store.apply_events(
        "a1", "cal", [], ["a1-uid-1"], replace_all=False, now=s.world.clock.now
    )
    assert s.world.store.get_meeting(meeting.id) is None
    handler()  # no exception
    assert s.opener.urls == []
    assert s.service.notices() == []
    assert s.pokes == 0
    assert URL not in caplog.text


def test_snooze_after_skip_does_not_undo_the_skip(s: Setup) -> None:
    meeting = s.world.put()
    handlers = s.handlers(meeting.id)
    handlers["skip"]()
    handlers["snooze"]()
    assert s.world.get(meeting.id).skipped
    assert s.due(meeting.id) is None


def test_dismissed_notice_runs_nothing(mw: World) -> None:
    s = Setup(mw, sender=FakeNotifier(available=False))
    meeting = mw.put(join_url=URL)
    s.at(START - LEAD)
    scheduler = _scheduler(s)
    assert scheduler.run_once() == 1
    (notice,) = s.service.notices()
    s.service.dismiss(notice.id)
    from scribe.notifications.service import UnknownNotice

    with pytest.raises(UnknownNotice):
        s.service.run_action(notice.id, "record")
    assert not mw.get(meeting.id).marked_for_recording


def test_native_click_after_a_core_restart_runs_nothing(mw: World) -> None:
    s = Setup(mw)
    meeting = mw.put(join_url=URL)
    s.at(START - LEAD)
    assert _scheduler(s).run_once() == 1
    (sent,) = s.sender.sent
    # A restarted core has a new service: the old notification id is unknown to it.
    fresh = Setup(mw)
    fresh.sender.activate(sent.id, "record")
    assert not mw.get(meeting.id).marked_for_recording
    # The live service does run it, once.
    s.sender.activate(sent.id, "record")
    s.sender.activate(sent.id, "record")
    assert mw.get(meeting.id).marked_for_recording
    assert mw.notifier.areas.count("agenda") == 1


def _scheduler(s: Setup) -> ReminderScheduler:
    return ReminderScheduler(
        s.world.store,
        s.rules,
        ReminderSettings(s.settings, s.world.notifier),
        s.service,
        s.world.clock,
        action_handlers=s.actions.handlers_for,
        local_zone=ZoneInfo("UTC"),
    )


def test_two_reminders_act_on_their_own_meetings(mw: World) -> None:
    """R34 regression: clicking the first reminder's button touches the first meeting only."""
    s = Setup(mw)
    first = mw.put("a", join_url=URL)
    second = mw.put("b", join_url="https://zoom.us/j/2", start=START + MIN)
    s.at(START - LEAD + MIN)  # both due
    assert _scheduler(s).run_once() == 2
    first_sent, second_sent = s.sender.sent  # in due order: the first meeting's, then the second's
    s.sender.activate(first_sent.id, "record")
    assert mw.get(first.id).marked_for_recording
    assert not mw.get(second.id).marked_for_recording
    s.sender.activate(second_sent.id, "join-record")
    assert mw.get(second.id).marked_for_recording
    assert s.opener.urls == ["https://zoom.us/j/2"]


def test_in_progress_scheduler_offers_no_snooze_so_none_is_wired(mw: World) -> None:
    s = Setup(mw)
    mw.put(join_url=URL)
    s.at(START + MIN)
    assert _scheduler(s).run_once() == 1
    (sent,) = s.sender.sent
    assert {a.id for a in sent.actions} == {"record", "join-record", "skip"}


def test_no_rule_is_created_by_any_action(s: Setup) -> None:
    meeting = s.world.put(join_url=URL)
    for action in ACTIONS:
        s.handlers(meeting.id)[action]()
    assert s.rules.list() == []


def test_nothing_under_src_imports_audio_or_capture_and_no_recording_api() -> None:
    root = Path(scribe.__file__).parent
    banned = ("audio", "capture", "sounddevice", "pyaudio", "soundcard", "wasapi")
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                assert not any(b in name.lower() for b in banned), (path, name)
    for attr in ("record", "start_recording", "stop_recording", "capture"):
        assert not hasattr(ReminderActions, attr)


# --- Review round 1 (R36). ---

SAFE_BODY = "This meeting's link is not a safe web address, so it was not opened."
REFUSED = [
    "http://insecure.example.com/x",
    "javascript:alert(1)",
    "https://a.example/\u202eevil\nline2",
    "https://a.example/" + "x" * 50_000,
]


@pytest.mark.parametrize("bad", REFUSED)
def test_refused_url_gets_a_fixed_notice_without_the_address(mw: World, bad: str) -> None:
    sender = FakeNotifier()
    s = Setup(mw, sender=sender)
    meeting = mw.put(join_url=bad)
    s.handlers(meeting.id)["join-record"]()
    assert mw.get(meeting.id).marked_for_recording
    (notice,) = s.service.notices()
    assert notice.body == SAFE_BODY
    assert bad not in notice.title + notice.body
    assert sender.sent == []
    assert s.opener.urls == []


def test_launch_failure_shows_the_exact_url(mw: World) -> None:
    long_url = "https://a.example/" + "x" * 5000
    s = Setup(mw, opener=FakeUrlOpener(error=OSError("no browser")))
    meeting = mw.put(join_url=long_url)
    s.handlers(meeting.id)["join-record"]()
    (notice,) = s.service.notices()
    assert notice.body.endswith(long_url)
    assert notice.page == "/agenda"


def test_link_notice_shows_with_the_reminders_category_off(mw: World) -> None:
    s = Setup(mw, opener=FakeUrlOpener(error=OSError("x")))
    s.service.set_enabled("reminders", False)
    meeting = mw.put(join_url=URL)
    s.handlers(meeting.id)["join-record"]()
    assert [n.title for n in s.service.notices()] == ["The link did not open"]


def test_suppressed_notice_result_does_not_raise(mw: World) -> None:
    class Quiet(NotificationService):
        def notify(self, *args: Any, **kwargs: Any) -> Any:
            return "suppressed"

    s = Setup(mw, opener=FakeUrlOpener(error=OSError("x")))
    s.actions._notifications = Quiet(  # pyright: ignore[reportPrivateUsage]
        s.sender, s.settings, BUILTIN_CATEGORIES, lambda _: None, lambda _: None
    )
    meeting = mw.put(join_url=URL)
    s.handlers(meeting.id)["join-record"]()
    assert mw.get(meeting.id).marked_for_recording


def test_notify_raising_in_the_link_path_is_contained(mw: World) -> None:
    class Broken(NotificationService):
        def notify(self, *args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("boom " + URL)

    s = Setup(mw, opener=FakeUrlOpener(error=OSError("x")))
    s.actions._notifications = Broken(  # pyright: ignore[reportPrivateUsage]
        s.sender, s.settings, BUILTIN_CATEGORIES, lambda _: None, lambda _: None
    )
    meeting = mw.put(join_url=URL)
    s.handlers(meeting.id)["join-record"]()
    assert mw.get(meeting.id).marked_for_recording


def test_opener_failure_logs_no_url_fragment(mw: World, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("DEBUG")
    s = Setup(mw, opener=FakeUrlOpener(error=OSError("failed " + URL)))
    meeting = mw.put(join_url=URL)
    s.handlers(meeting.id)["join-record"]()
    assert "ABC-SECRET" not in caplog.text and "teams.microsoft" not in caplog.text


def test_skip_and_snooze_announce_reminders(s: Setup) -> None:
    a = s.world.put("a")
    b = s.world.put("b")
    s.at(START - 10 * MIN)
    s.handlers(a.id)["snooze"]()
    assert s.world.notifier.areas.count("reminders") == 1
    s.handlers(b.id)["skip"]()
    assert s.world.notifier.areas.count("reminders") == 2


@pytest.mark.parametrize("offset", [timedelta(0), timedelta(seconds=1)])
def test_snooze_at_or_after_the_start_does_nothing(s: Setup, offset: timedelta) -> None:
    meeting = s.world.put()
    s.at(START + offset)
    s.handlers(meeting.id)["snooze"]()
    assert s.pokes == 0
    assert s.world.get(meeting.id).remind_state is not RemindState.SNOOZED


def test_snooze_on_a_skipped_meeting_does_not_poke(s: Setup) -> None:
    meeting = s.world.put()
    s.at(START - 10 * MIN)
    s.handlers(meeting.id)["skip"]()
    pokes = s.pokes
    s.handlers(meeting.id)["snooze"]()
    assert s.pokes == pokes


def test_a_failed_first_click_can_be_retried_and_acts_once(mw: World) -> None:
    class Flaky:
        def __init__(self, inner: Any) -> None:
            self.inner = inner
            self.fail = True

        def get(self, meeting_id: str) -> Any:
            if self.fail:
                self.fail = False
                raise RuntimeError("busy")
            return self.inner.get(meeting_id)

        def mark(self, meeting_id: str, marked: bool) -> None:
            self.inner.mark(meeting_id, marked)

        def skip(self, meeting_id: str, skipped: bool) -> None:
            self.inner.skip(meeting_id, skipped)

    s = Setup(mw)
    meeting = mw.put(join_url=URL)
    s.actions._meetings = Flaky(mw.meetings)  # pyright: ignore[reportPrivateUsage]
    handler = s.handlers(meeting.id)["join-record"]
    with pytest.raises(RuntimeError):
        handler()
    handler()
    handler()
    assert s.opener.urls == [URL]
    assert mw.notifier.areas.count("agenda") == 2  # mark ran on both attempts, open once
