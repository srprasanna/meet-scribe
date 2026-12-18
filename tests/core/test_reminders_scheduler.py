"""The reminder scheduler (design D7): claims each reminder once, then sends it; one timer thread.

The store is the real calendar store; the notification service is the real one over a fake
sender, so the in-app fallback is the service's own behaviour.
"""

import logging
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from scribe.core.calendar_types import MeetingRecord, RemindState, RuleAction, RuleScope
from scribe.core.ports import MAX_NOTIFICATION_ACTIONS, Notification, SendResult
from scribe.core.reminder_settings import ReminderSettings
from scribe.core.reminders import (
    AGENDA_PAGE,
    MAX_SLEEP_S,
    MIN_SLEEP_S,
    RETRY_S,
    ReminderScheduler,
    default_wait,
    plain_title,
)
from scribe.core.rules import RuleService
from scribe.notifications.categories import BUILTIN_CATEGORIES
from scribe.notifications.service import NotificationService
from tests.core.meeting_helpers import SECRET_TITLE, SECRET_URL, START, World
from tests.fakes.notifier import FakeNotifier
from tests.fakes.settings import FakeSettings

MIN = timedelta(minutes=1)
UTC_ZONE = ZoneInfo("UTC")


def epoch(moment: datetime) -> int:
    return int(moment.timestamp())


class Harness:
    def __init__(
        self,
        world: World,
        sender: FakeNotifier | None = None,
        wait: Callable[[float, threading.Event], bool] | None = None,
    ) -> None:
        self.world = world
        self.sender = sender or FakeNotifier()
        self.settings = FakeSettings()
        self.events: list[Any] = []
        self.shown: list[str | None] = []
        self.notifications = NotificationService(
            self.sender, self.settings, BUILTIN_CATEGORIES, self.events.append, self.shown.append
        )
        self.rules = RuleService(world.store, world.meetings, world.notifier, world.clock)
        self.lead = ReminderSettings(self.settings, world.notifier)
        self.registered: list[tuple[str, str]] = []
        self.runs: list[tuple[str, str]] = []
        self.wait = wait
        self.scheduler = self.build()

    def build(self) -> ReminderScheduler:
        extra: dict[str, Any] = {} if self.wait is None else {"wait": self.wait}
        return ReminderScheduler(
            self.world.store,
            self.rules,
            self.lead,
            self.notifications,
            self.world.clock,
            action_handlers=self.handlers_for,
            local_zone=UTC_ZONE,
            **extra,
        )

    def handlers_for(self, nid: str, mid: str) -> dict[str, Callable[[], None]]:
        """Like `ReminderActions`: a handler for every action a reminder can have."""
        self.registered.append((nid, mid))

        def handler(action: str) -> Callable[[], None]:
            return lambda: self.runs.append((nid, action))

        return {a: handler(a) for a in ("record", "join-record", "snooze", "skip")}

    def at(self, moment: datetime) -> None:
        self.world.clock.now = moment


@pytest.fixture
def h(mw: World) -> Harness:
    return Harness(mw)


# --- Shown once. ---


def test_reminder_shown_at_lead_time_and_only_once(h: Harness) -> None:
    meeting = h.world.put(title="Standup")
    h.at(START - 3 * MIN)
    assert h.scheduler.run_once() == 0
    h.at(START - 2 * MIN)
    assert h.scheduler.run_once() == 1
    (sent,) = h.sender.sent
    assert sent.title == "Standup"
    assert sent.body == "Starts at " + START.strftime("%H:%M")
    assert h.registered == [(f"reminder:{meeting.id}:{epoch(START)}", meeting.id)]
    h.at(START - 1 * MIN)
    assert h.scheduler.run_once() == 0
    assert h.scheduler.run_once() == 0
    assert len(h.sender.sent) == 1
    stored = h.world.get(meeting.id)
    assert stored.remind_state is RemindState.SHOWN
    assert stored.reminded_for_start_utc == START


# --- The body opens the agenda. ---


def test_native_body_click_shows_the_agenda_and_nothing_else(h: Harness) -> None:
    h.world.put(title=SECRET_TITLE)
    h.at(START - 2 * MIN)
    assert h.scheduler.run_once() == 1
    (sent,) = h.sender.sent
    h.sender.activate(sent.id, None)
    assert h.shown == ["/agenda"]
    assert AGENDA_PAGE == "/agenda"  # no id, title, URL or digit in it


def test_in_app_reminder_notice_carries_the_agenda_page(mw: World) -> None:
    h = Harness(mw, FakeNotifier(available=False))
    h.world.put()
    h.at(START - 2 * MIN)
    assert h.scheduler.run_once() == 1
    (notice,) = h.notifications.notices()
    assert notice.page == "/agenda"


def test_shell_gets_a_show_line_for_the_agenda(mw: World) -> None:
    from scribe.core.shell_link import LineWriter, ShellLink

    lines: list[str] = []
    link = ShellLink(LineWriter(lines.append).write)
    h = Harness(mw)
    h.notifications = NotificationService(
        h.sender, h.settings, BUILTIN_CATEGORIES, h.events.append, link.show
    )
    h.scheduler = h.build()
    h.world.put()
    h.at(START - 2 * MIN)
    assert h.scheduler.run_once() == 1
    h.sender.activate(h.sender.sent[0].id, None)
    assert lines == ['SHOW {"page": "/agenda"}']


def test_not_shown_again_by_a_new_scheduler_over_the_same_store(h: Harness) -> None:
    h.world.put()
    h.at(START - 2 * MIN)
    assert h.scheduler.run_once() == 1
    restarted = h.build()
    assert restarted.run_once() == 0
    assert len(h.sender.sent) == 1


def test_lead_time_setting_is_used(h: Harness) -> None:
    h.world.put()
    h.lead.set_lead_minutes(10)
    h.at(START - 10 * MIN)
    assert h.scheduler.run_once() == 1


def test_never_rule_means_no_reminder(h: Harness) -> None:
    h.world.put(series="weekly")
    h.rules.create(RuleScope.SERIES, "weekly", RuleAction.NEVER)
    h.at(START - 2 * MIN)
    assert h.scheduler.run_once() == 0
    assert h.sender.sent == []


def test_claim_happens_before_the_send(h: Harness) -> None:
    meeting = h.world.put()
    seen: list[RemindState] = []

    class Peeking(FakeNotifier):
        def send(self, notification: Notification) -> SendResult:
            seen.append(h.world.get(meeting.id).remind_state)
            return super().send(notification)

    h.sender = Peeking()
    h.notifications = NotificationService(
        h.sender, h.settings, BUILTIN_CATEGORIES, h.events.append, lambda _: None
    )
    h.scheduler = h.build()
    h.at(START - 2 * MIN)
    assert h.scheduler.run_once() == 1
    assert seen == [RemindState.SHOWN]


def test_sender_that_raises_leaves_the_meeting_shown(
    h: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    """The documented trade-off (D7): a reminder lost in a failed send is not repeated."""

    class Raising(FakeNotifier):
        def send(self, notification: Notification) -> SendResult:
            raise RuntimeError(SECRET_TITLE)

    meeting = h.world.put(title=SECRET_TITLE)
    h.sender = Raising()
    h.notifications = NotificationService(
        h.sender, h.settings, BUILTIN_CATEGORIES, h.events.append, lambda _: None
    )
    h.scheduler = h.build()
    h.at(START - 2 * MIN)
    with caplog.at_level(logging.DEBUG):
        assert h.scheduler.run_once() == 0
    assert h.world.get(meeting.id).remind_state is RemindState.SHOWN
    assert h.scheduler.run_once() == 0
    assert "RuntimeError" in caplog.text
    assert SECRET_TITLE not in caplog.text


def test_failing_send_does_not_stop_the_other_reminders(h: Harness) -> None:
    first = h.world.put("uid-1")
    h.world.put("uid-2")
    calls: list[str] = []

    class FailsOnce(FakeNotifier):
        def send(self, notification: Notification) -> SendResult:
            calls.append(notification.id)
            if len(calls) == 1:
                raise RuntimeError("boom")
            return super().send(notification)

    h.sender = FailsOnce()
    h.notifications = NotificationService(
        h.sender, h.settings, BUILTIN_CATEGORIES, h.events.append, lambda _: None
    )
    h.scheduler = h.build()
    h.at(START - 2 * MIN)
    assert h.scheduler.run_once() == 1
    assert len(calls) == 2
    assert h.world.get(first.id).remind_state is RemindState.SHOWN


def test_failing_handler_factory_still_shows_the_reminder(
    mw: World, caplog: pytest.LogCaptureFixture
) -> None:
    h = Harness(mw, FakeNotifier(available=False))
    h.world.put()

    def broken(_nid: str, _mid: str) -> dict[str, Callable[[], None]]:
        raise RuntimeError("SECRET-detail")

    scheduler = ReminderScheduler(
        h.world.store,
        h.rules,
        h.lead,
        h.notifications,
        h.world.clock,
        action_handlers=broken,
        local_zone=UTC_ZONE,
    )
    h.at(START - 2 * MIN)
    with caplog.at_level(logging.DEBUG):
        assert scheduler.run_once() == 1
    (notice,) = h.notifications.notices()
    assert dict(notice.handlers) == {}
    assert "RuntimeError" in caplog.text and "SECRET-detail" not in caplog.text


def test_handlers_are_made_after_the_claim_and_before_the_send(h: Harness) -> None:
    meeting = h.world.put()
    order: list[str] = []

    class Recording(FakeNotifier):
        def send(self, notification: Notification) -> SendResult:
            order.append("send")
            return super().send(notification)

    def factory(_nid: str, _mid: str) -> dict[str, Callable[[], None]]:
        order.append(f"handlers:{h.world.get(meeting.id).remind_state.value}")
        return {}

    h.sender = Recording()
    h.notifications = NotificationService(
        h.sender, h.settings, BUILTIN_CATEGORIES, h.events.append, lambda _: None
    )
    scheduler = ReminderScheduler(
        h.world.store,
        h.rules,
        h.lead,
        h.notifications,
        h.world.clock,
        action_handlers=factory,
        local_zone=UTC_ZONE,
    )
    h.at(START - 2 * MIN)
    assert scheduler.run_once() == 1
    assert order == [f"handlers:{RemindState.SHOWN.value}", "send"]


def test_each_reminder_runs_its_own_handlers(h: Harness) -> None:
    """Two reminders share the action id `record`; each click acts on its own meeting."""
    one = h.world.put("uid-1")
    two = h.world.put("uid-2")
    h.at(START - 2 * MIN)
    assert h.scheduler.run_once() == 2
    by_title = {n.id: n for n in h.sender.sent}
    ids = list(by_title)
    h.sender.activate(ids[1], "record")
    h.sender.activate(ids[0], "skip")
    expected = {f"reminder:{one.id}:{epoch(START)}", f"reminder:{two.id}:{epoch(START)}"}
    assert {nid for nid, _ in h.runs} == expected
    assert [action for _, action in h.runs] == ["record", "skip"]
    assert h.runs[0][0] != h.runs[1][0]


def test_in_app_reminder_runs_its_own_handler(mw: World) -> None:
    h = Harness(mw, FakeNotifier(result="refused"))
    meeting = h.world.put()
    h.at(START - 2 * MIN)
    assert h.scheduler.run_once() == 1
    (notice,) = h.notifications.notices()
    h.notifications.run_action(notice.id, "skip")
    assert h.runs == [(f"reminder:{meeting.id}:{epoch(START)}", "skip")]


def test_handlers_are_limited_to_the_actions_offered(mw: World) -> None:
    """The factory may offer more than a reminder has (no join URL; no snooze once started)."""
    h = Harness(mw, FakeNotifier(available=False))
    h.world.put()
    h.at(START + 4 * MIN)
    assert h.scheduler.run_once() == 1
    (notice,) = h.notifications.notices()
    assert set(notice.handlers) == {"record", "skip"}


def test_category_turned_off_just_before_the_claim_claims_nothing(h: Harness) -> None:
    meeting = h.world.put()
    real = h.notifications
    answers = [True]

    class TurnsOff:
        def is_enabled(self, category: str) -> bool:
            return answers.pop(0) if answers else False

        def notify(self, *args: Any, **kwargs: Any) -> str:
            return real.notify(*args, **kwargs)

    scheduler = ReminderScheduler(
        h.world.store, h.rules, h.lead, TurnsOff(), h.world.clock, local_zone=UTC_ZONE
    )
    h.at(START - 2 * MIN)
    assert scheduler.run_once() == 0
    assert h.world.get(meeting.id).remind_state is RemindState.PENDING


def test_without_action_handlers_reminders_still_show(h: Harness) -> None:
    h.world.put()
    scheduler = ReminderScheduler(
        h.world.store, h.rules, h.lead, h.notifications, h.world.clock, local_zone=UTC_ZONE
    )
    h.at(START - 2 * MIN)
    assert scheduler.run_once() == 1


# --- In-app fallback and the category. ---


def test_refused_native_notification_becomes_an_in_app_notice(mw: World) -> None:
    h = Harness(mw, FakeNotifier(result="refused"))
    meeting = h.world.put(title="Planning", join_url=SECRET_URL)
    h.at(START - 2 * MIN)
    assert h.scheduler.run_once() == 1
    (notice,) = h.notifications.notices()
    assert notice.category == "reminders"
    assert notice.title == "Planning"
    assert notice.key == f"reminder:{meeting.id}:{epoch(START)}"
    assert [a.id for a in notice.actions] == ["record", "join-record", "snooze", "skip"]


def test_server_without_actions_gets_the_in_app_notice_with_all_four(mw: World) -> None:
    h = Harness(mw, FakeNotifier(actions=False))
    h.world.put(join_url=SECRET_URL)
    h.at(START - 2 * MIN)
    assert h.scheduler.run_once() == 1
    (notice,) = h.notifications.notices()
    assert len(notice.actions) == MAX_NOTIFICATION_ACTIONS


def test_category_off_shows_nothing_and_claims_nothing(h: Harness) -> None:
    meeting = h.world.put()
    h.notifications.set_enabled("reminders", False)
    h.at(START - 2 * MIN)
    assert h.scheduler.run_once() == 0
    assert h.sender.sent == [] and h.notifications.notices() == []
    stored = h.world.get(meeting.id)
    assert stored.remind_state is RemindState.PENDING
    assert stored.reminded_for_start_utc is None
    # Turned back on within the window: the reminder still comes.
    h.notifications.set_enabled("reminders", True)
    h.at(START - 1 * MIN)
    assert h.scheduler.run_once() == 1


def test_updates_category_off_does_not_stop_reminders(h: Harness) -> None:
    h.world.put()
    h.notifications.set_enabled("updates", False)
    h.at(START - 2 * MIN)
    assert h.scheduler.run_once() == 1


# --- What a reminder carries. ---


def test_actions_with_a_join_url(h: Harness) -> None:
    h.world.put(join_url=SECRET_URL)
    h.at(START - 2 * MIN)
    h.scheduler.run_once()
    (sent,) = h.sender.sent
    assert [(a.id, a.label) for a in sent.actions] == [
        ("record", "Record"),
        ("join-record", "Join & record"),
        ("snooze", "Snooze"),
        ("skip", "Skip"),
    ]


def test_no_join_action_without_a_join_url(h: Harness) -> None:
    h.world.put(join_url=None)
    h.at(START - 2 * MIN)
    h.scheduler.run_once()
    (sent,) = h.sender.sent
    assert [a.id for a in sent.actions] == ["record", "snooze", "skip"]


def test_no_url_token_or_secret_in_the_notification_or_logs(
    h: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    meeting = h.world.put(title=SECRET_TITLE, join_url=SECRET_URL)
    h.at(START - 2 * MIN)
    with caplog.at_level(logging.DEBUG):
        h.scheduler.run_once()
    (sent,) = h.sender.sent
    text = " ".join(
        [sent.title, sent.body]
        + [a.id for a in sent.actions]
        + [a.label for a in sent.actions]
        + [nid for nid, _ in h.registered]
    )
    assert "SECRET-URL" not in text and "https" not in text
    informative = [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO]
    assert not any(SECRET_TITLE in m or "SECRET-URL" in m for m in informative)
    assert not any(SECRET_TITLE in r.getMessage() for r in caplog.records)
    assert meeting.id in h.registered[0][0]


def test_body_is_the_local_start_time(mw: World) -> None:
    h = Harness(mw)
    berlin = ZoneInfo("Europe/Berlin")
    scheduler = ReminderScheduler(
        mw.store, h.rules, h.lead, h.notifications, mw.clock, local_zone=berlin
    )
    h.world.put()
    h.at(START - 2 * MIN)
    scheduler.run_once()
    (sent,) = h.sender.sent
    assert sent.body == "Starts at " + START.astimezone(berlin).strftime("%H:%M")


def test_body_uses_the_system_zone_by_default(mw: World) -> None:
    h = Harness(mw)
    scheduler = ReminderScheduler(mw.store, h.rules, h.lead, h.notifications, mw.clock)
    h.world.put()
    h.at(START - 2 * MIN)
    scheduler.run_once()
    (sent,) = h.sender.sent
    assert sent.body == "Starts at " + START.astimezone().strftime("%H:%M")


# --- Titles (Review Focus 5). ---


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("\n\u202e" + "x" * 500, "x" * 79 + "…"),
        ("", "Meeting"),
        ("  \n\t\r ", "Meeting"),
        ("\u202e\u2066\u200f", "Meeting"),
        ("<b>x</b>", "<b>x</b>"),
        ("a\r\nb\x00c\x1bd\u2028e", "a b c d e"),
        ("  Weekly   \t sync  ", "Weekly sync"),
        ("x" * 80, "x" * 80),
        ("x" * 81, "x" * 79 + "…"),
        ("Plan 🧑‍💻 review", "Plan 🧑‍💻 review"),
        ("a\ud800b", "a b"),
        ("\udfff", "Meeting"),
        ("ab\u200bcd\ufeff\u2060e\u00adf", "abcdef"),
        ("\u200b\ufeff\u2060\u00ad\u200e", "Meeting"),
        ("\u200d\u200b", "Meeting"),
        ("\u200dTeam\u200d", "Team"),
        ("x" * 79 + "\u200d" + "y" * 5, "x" * 79 + "…"),
    ],
)
def test_plain_title(raw: str, expected: str) -> None:
    assert plain_title(raw) == expected
    assert len(plain_title(raw)) <= 80


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("\n\u202e" + "x" * 500, "x" * 79 + "…"),
        ("", "Meeting"),
        ("<b>x</b>", "<b>x</b>"),
    ],
)
def test_notification_title_is_bounded_plain_text(mw: World, raw: str, expected: str) -> None:
    h = Harness(mw)
    h.world.put(title=raw)
    h.at(START - 2 * MIN)
    assert h.scheduler.run_once() == 1
    (sent,) = h.sender.sent
    assert sent.title == expected


# --- Overlap, wake, moves. ---


def test_two_meetings_at_one_start_get_two_notifications(h: Harness) -> None:
    one = h.world.put("uid-1", title="One")
    two = h.world.put("uid-2", title="Two")
    h.at(START - 2 * MIN)
    assert h.scheduler.run_once() == 2
    assert sorted(n.title for n in h.sender.sent) == ["One", "Two"]
    ids = {nid for nid, _ in h.registered}
    assert ids == {
        f"reminder:{one.id}:{epoch(START)}",
        f"reminder:{two.id}:{epoch(START)}",
    }


def test_wake_four_minutes_after_the_start_shows_in_progress(h: Harness) -> None:
    h.world.put(join_url=SECRET_URL)
    h.at(START + 4 * MIN)
    assert h.scheduler.run_once() == 1
    (sent,) = h.sender.sent
    assert sent.body == "In progress, started at " + START.strftime("%H:%M")
    # Snooze is "no later than the start", which has passed: not offered.
    assert [a.id for a in sent.actions] == ["record", "join-record", "skip"]


def test_wake_twenty_five_minutes_after_the_start_shows_nothing(h: Harness) -> None:
    h.world.put()
    h.at(START + 25 * MIN)
    assert h.scheduler.run_once() == 0


def test_three_missed_meetings_each_get_an_in_progress_reminder(h: Harness) -> None:
    for key in ("uid-1", "uid-2", "uid-3"):
        h.world.put(key)
    h.at(START + 4 * MIN)
    assert h.scheduler.run_once() == 3
    assert all(n.body.startswith("In progress") for n in h.sender.sent)


def test_moved_meeting_is_reminded_again(h: Harness) -> None:
    meeting = h.world.put()
    h.at(START - 2 * MIN)
    assert h.scheduler.run_once() == 1
    later = START + timedelta(hours=1)
    moved = h.world.put(start=later)
    assert moved.id == meeting.id
    assert h.scheduler.run_once() == 0
    h.at(later - 2 * MIN)
    assert h.scheduler.run_once() == 1
    assert h.registered[-1] == (f"reminder:{meeting.id}:{epoch(later)}", meeting.id)


def test_snoozed_meeting_is_shown_again_at_the_snooze_time(h: Harness) -> None:
    meeting = h.world.put()
    h.at(START - 2 * MIN)
    assert h.scheduler.run_once() == 1
    assert h.world.store.snooze(meeting.id, START - 1 * MIN)
    assert h.scheduler.run_once() == 0
    h.at(START - 1 * MIN)
    assert h.scheduler.run_once() == 1
    assert h.scheduler.run_once() == 0


# --- The thread. ---


class Waits:
    """A `wait` that records each timeout and tells the test the thread is sleeping."""

    def __init__(self) -> None:
        self.timeouts: list[float] = []
        self.returned: list[bool] = []
        self.sleeping = threading.Event()
        self._lock = threading.Lock()

    def __call__(self, timeout: float, event: threading.Event) -> bool:
        with self._lock:
            self.timeouts.append(timeout)
        self.sleeping.set()
        woken = event.wait(5.0)
        self.sleeping.clear()
        with self._lock:
            self.returned.append(woken)
        return woken

    def count(self) -> int:
        with self._lock:
            return len(self.timeouts)

    def until(self, predicate: Callable[[], bool], limit: float = 5.0) -> None:
        deadline = time.monotonic() + limit
        while not predicate():
            assert time.monotonic() < deadline, "timed out"
            time.sleep(0.005)


def threaded(mw: World, sender: FakeNotifier | None = None) -> tuple[Harness, Waits]:
    waits = Waits()
    return Harness(mw, sender, wait=waits), waits


def test_start_runs_a_plan_at_once_then_sleeps(mw: World) -> None:
    h, waits = threaded(mw)
    h.world.put()
    h.at(START - 2 * MIN)
    h.scheduler.start()
    try:
        waits.until(lambda: waits.count() >= 1)
        assert len(h.sender.sent) == 1
    finally:
        h.scheduler.stop()


def test_poke_wakes_the_sleeping_thread(mw: World) -> None:
    h, waits = threaded(mw)
    h.at(START - 2 * MIN)
    h.scheduler.start()
    try:
        waits.until(lambda: waits.count() >= 1 and waits.sleeping.is_set())
        assert h.sender.sent == []
        h.world.put()  # a sync added a meeting that is due now
        h.scheduler.poke()
        waits.until(lambda: len(h.sender.sent) == 1)
        waits.until(lambda: waits.count() >= 2)
    finally:
        h.scheduler.stop()


def test_stop_during_the_wait_returns_and_joins(mw: World) -> None:
    h, waits = threaded(mw)
    h.scheduler.start()
    waits.until(lambda: waits.sleeping.is_set())
    began = time.monotonic()
    h.scheduler.stop()
    assert time.monotonic() - began < 2.0
    assert not h.scheduler.running
    h.scheduler.stop()  # idempotent


def test_start_is_idempotent(mw: World) -> None:
    h, waits = threaded(mw)
    h.scheduler.start()
    h.scheduler.start()
    try:
        waits.until(lambda: waits.sleeping.is_set())
        workers = [t for t in threading.enumerate() if t.name == "scribe-reminders"]
        assert len(workers) == 1
    finally:
        h.scheduler.stop()
    assert not [t for t in threading.enumerate() if t.name == "scribe-reminders"]


def test_can_start_again_after_stop(mw: World) -> None:
    h, waits = threaded(mw)
    h.scheduler.start()
    waits.until(lambda: waits.count() >= 1)
    h.scheduler.stop()
    h.scheduler.start()
    try:
        waits.until(lambda: waits.count() >= 2)
        assert h.scheduler.running
    finally:
        h.scheduler.stop()


def test_sender_raising_does_not_kill_the_loop(mw: World, caplog: pytest.LogCaptureFixture) -> None:
    class Raising(FakeNotifier):
        def send(self, notification: Notification) -> SendResult:
            raise RuntimeError(SECRET_TITLE)

    h, waits = threaded(mw, Raising())
    h.world.put("uid-1")
    h.at(START - 2 * MIN)
    with caplog.at_level(logging.DEBUG):
        h.scheduler.start()
        try:
            waits.until(lambda: waits.count() >= 1)
            h.world.put("uid-2")
            h.scheduler.poke()
            waits.until(lambda: waits.count() >= 2)
            assert h.scheduler.running
        finally:
            h.scheduler.stop()
    assert {RemindState.SHOWN} == {
        m.remind_state for m in h.world.store.list_meetings(START - MIN, START + MIN)
    }
    assert SECRET_TITLE not in caplog.text


def test_a_failing_plan_is_logged_by_type_and_the_loop_continues(
    mw: World, caplog: pytest.LogCaptureFixture
) -> None:
    h, waits = threaded(mw)
    failing = [True]
    real = h.world.store.list_meetings

    def flaky(start: datetime, end: datetime) -> list[MeetingRecord]:
        if failing[0]:
            failing[0] = False
            raise RuntimeError("SECRET-detail")
        return real(start, end)

    h.world.store.list_meetings = flaky  # type: ignore[method-assign]
    h.world.put()
    h.at(START - 2 * MIN)
    with caplog.at_level(logging.DEBUG):
        h.scheduler.start()
        try:
            waits.until(lambda: waits.count() >= 1)
            h.scheduler.poke()
            waits.until(lambda: len(h.sender.sent) == 1)
        finally:
            h.scheduler.stop()
    assert "RuntimeError" in caplog.text
    assert "SECRET-detail" not in caplog.text
    assert waits.timeouts[0] == RETRY_S


# --- When the thread wakes. ---


def test_sleeps_until_the_next_reminder_is_due(h: Harness) -> None:
    h.world.put()
    h.at(START - 2 * MIN - timedelta(seconds=30))
    assert h.scheduler.next_wait() == pytest.approx(30.0)


def test_sleep_is_bounded_when_nothing_is_due_soon(h: Harness) -> None:
    assert h.scheduler.next_wait() == MAX_SLEEP_S
    h.world.put()
    h.at(START - timedelta(hours=2))
    assert h.scheduler.next_wait() == MAX_SLEEP_S


def test_no_busy_loop_when_a_due_reminder_cannot_be_shown(h: Harness) -> None:
    """Category off: the due reminder stays due (unclaimed); the thread must still sleep."""
    h.world.put()
    h.notifications.set_enabled("reminders", False)
    h.at(START - 2 * MIN)
    assert h.scheduler.next_wait() >= MIN_SLEEP_S
    h.at(START - 2 * MIN - timedelta(milliseconds=1))
    assert h.scheduler.next_wait() >= MIN_SLEEP_S


def test_thread_uses_the_computed_wait(mw: World) -> None:
    h, waits = threaded(mw)
    h.world.put()
    h.at(START - 2 * MIN - timedelta(seconds=20))
    h.scheduler.start()
    try:
        waits.until(lambda: waits.count() >= 1)
    finally:
        h.scheduler.stop()
    assert waits.timeouts[0] == pytest.approx(20.0)


def test_default_wait_returns_when_the_event_is_set() -> None:
    event = threading.Event()
    assert default_wait(0.01, event) is False
    event.set()
    assert default_wait(5.0, event) is True


def test_naive_clock_is_refused(h: Harness) -> None:
    h.at(datetime(2026, 12, 14, 12, 0))
    with pytest.raises(ValueError):
        h.scheduler.run_once()


# --- Fix round 2. ---


def test_sanitised_titles_always_encode() -> None:
    for raw in ("a\ud800b", "\udc00" * 100, "\ud83d", "x\udfff" * 50):
        plain_title(raw).encode("utf-8")


class Wrapped:
    """The real store, with one method replaced."""

    def __init__(self, store: Any, **overrides: Any) -> None:
        self._store = store
        self._overrides = overrides

    def _method(self, name: str) -> Any:
        return self._overrides.get(name) or getattr(self._store, name)

    def list_meetings(self, start: datetime, end: datetime) -> list[MeetingRecord]:
        return self._method("list_meetings")(start, end)

    def claim_reminder(self, meeting_id: str, start: datetime, now: datetime) -> bool:
        return self._method("claim_reminder")(meeting_id, start, now)


def test_surrogate_title_is_sent_and_listed(mw: World) -> None:
    h = Harness(mw, FakeNotifier(result="refused"))
    h.world.put()

    def listed(start: datetime, end: datetime) -> list[MeetingRecord]:
        return [
            m.model_copy(update={"title": "Plan\ud800ning"})
            for m in h.world.store.list_meetings(start, end)
        ]

    scheduler = ReminderScheduler(
        Wrapped(h.world.store, list_meetings=listed),
        h.rules,
        h.lead,
        h.notifications,
        h.world.clock,
        local_zone=UTC_ZONE,
    )
    h.at(START - 2 * MIN)
    assert scheduler.run_once() == 1
    (notice,) = h.notifications.notices()
    assert notice.title == "Plan ning"
    notice.title.encode("utf-8")


def test_a_claim_lost_to_another_scheduler_sends_nothing(h: Harness) -> None:
    h.world.put()
    scheduler = ReminderScheduler(
        Wrapped(h.world.store, claim_reminder=lambda *_: False),
        h.rules,
        h.lead,
        h.notifications,
        h.world.clock,
        action_handlers=h.handlers_for,
        local_zone=UTC_ZONE,
    )
    h.at(START - 2 * MIN)
    assert scheduler.run_once() == 0
    assert h.sender.sent == [] and h.notifications.notices() == []
    assert h.registered == []


def test_reminder_ninety_seconds_away_sleeps_the_maximum(h: Harness) -> None:
    h.world.put()
    h.at(START - 2 * MIN - timedelta(seconds=90))
    assert h.scheduler.next_wait() == MAX_SLEEP_S


class Ticking:
    """A clock that moves 10 ms on every read."""

    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        now = self.now
        self.now += timedelta(milliseconds=10)
        return now


def test_a_reminder_that_fell_due_during_the_cycle_waits_briefly(h: Harness) -> None:
    h.world.put()
    clock = Ticking(START - 2 * MIN - timedelta(milliseconds=5))
    reads: list[datetime] = []

    def counted() -> datetime:
        reads.append(clock())
        return reads[-1]

    scheduler = ReminderScheduler(
        h.world.store, h.rules, h.lead, h.notifications, counted, local_zone=UTC_ZONE
    )
    assert scheduler.cycle() == MIN_SLEEP_S
    assert h.sender.sent == []  # not due at the cycle's planning time
    assert len(reads) == 2  # one plan per cycle: the wait comes from the same plan


def test_one_plan_per_cycle(h: Harness) -> None:
    h.world.put("uid-1")
    h.world.put("uid-2", start=START + 10 * MIN)
    plans: list[int] = []
    real = h.world.store.list_meetings

    def counted(start: datetime, end: datetime) -> list[MeetingRecord]:
        plans.append(1)
        return real(start, end)

    scheduler = ReminderScheduler(
        Wrapped(h.world.store, list_meetings=counted),
        h.rules,
        h.lead,
        h.notifications,
        h.world.clock,
        local_zone=UTC_ZONE,
    )
    h.at(START - 2 * MIN)
    assert scheduler.cycle() == MAX_SLEEP_S  # the other is due in 10 minutes
    assert len(h.sender.sent) == 1
    assert plans == [1]
    h.at(START + 8 * MIN - timedelta(seconds=12))
    assert scheduler.cycle() == pytest.approx(12.0)


def test_cycle_failure_propagates_to_the_thread(h: Harness) -> None:
    def broken(start: datetime, end: datetime) -> list[MeetingRecord]:
        raise RuntimeError("x")

    scheduler = ReminderScheduler(
        Wrapped(h.world.store, list_meetings=broken),
        h.rules,
        h.lead,
        h.notifications,
        h.world.clock,
    )
    with pytest.raises(RuntimeError):
        scheduler.cycle()


def test_a_poke_during_a_send_is_not_lost(mw: World) -> None:
    h, waits = threaded(mw)

    class Poking(FakeNotifier):
        def send(self, notification: Notification) -> SendResult:
            h.scheduler.poke()
            return super().send(notification)

    h.sender = Poking()
    h.notifications = NotificationService(
        h.sender, h.settings, BUILTIN_CATEGORIES, h.events.append, lambda _: None
    )
    h.scheduler = h.build()
    h.world.put()
    h.at(START - 2 * MIN)
    h.scheduler.start()
    try:
        waits.until(lambda: len(waits.returned) >= 1)
        waits.until(lambda: waits.count() >= 2)
    finally:
        h.scheduler.stop()
    assert waits.returned[0] is True  # the first wait ended at once: it re-planned
    assert len(h.sender.sent) == 1


def test_stop_during_a_batch_sends_no_more(mw: World) -> None:
    h, waits = threaded(mw)

    class Stopping(FakeNotifier):
        def send(self, notification: Notification) -> SendResult:
            h.scheduler.stop()  # from the scheduler's own thread: does not join itself
            return super().send(notification)

    h.sender = Stopping()
    h.notifications = NotificationService(
        h.sender, h.settings, BUILTIN_CATEGORIES, h.events.append, lambda _: None
    )
    h.scheduler = h.build()
    for key in ("uid-1", "uid-2", "uid-3"):
        h.world.put(key)
    h.at(START - 2 * MIN)
    h.scheduler.start()
    waits.until(lambda: not [t for t in threading.enumerate() if t.name == "scribe-reminders"])
    assert len(h.sender.sent) == 1
    assert waits.count() == 0
    pending = [
        m
        for m in h.world.store.list_meetings(START - MIN, START + MIN)
        if m.remind_state is RemindState.PENDING
    ]
    assert len(pending) == 2  # not claimed either: they are shown after the next start


def test_a_raising_wait_is_survived(mw: World, caplog: pytest.LogCaptureFixture) -> None:
    calls: list[float] = []

    def raising(timeout: float, event: threading.Event) -> bool:
        calls.append(timeout)
        raise OSError("SECRET-detail")

    h = Harness(mw, wait=raising)
    with caplog.at_level(logging.DEBUG):
        h.scheduler.start()
        deadline = time.monotonic() + 5
        while not calls:
            assert time.monotonic() < deadline
            time.sleep(0.005)
        assert h.scheduler.running
        began = time.monotonic()
        h.scheduler.stop()  # the fallback sleep ends at once on stop
        assert time.monotonic() - began < 2.0
    assert "OSError" in caplog.text and "SECRET-detail" not in caplog.text
    assert len(calls) == 1  # no busy loop: the fallback sleep is RETRY_S


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="time.tzset is POSIX only")
def test_body_follows_a_change_of_the_system_time_zone(
    mw: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = Harness(mw, FakeNotifier())
    scheduler = ReminderScheduler(mw.store, h.rules, h.lead, h.notifications, mw.clock)
    h.world.put("uid-1")
    h.world.put("uid-2", start=START + 30 * MIN)
    try:
        monkeypatch.setenv("TZ", "Asia/Tokyo")
        time.tzset()
        h.at(START - 2 * MIN)
        assert scheduler.run_once() == 1
        # The user moves to New York; nothing in the process calls tzset but the scheduler.
        monkeypatch.setenv("TZ", "America/New_York")
        h.at(START + 28 * MIN)
        assert scheduler.run_once() == 1
    finally:
        monkeypatch.undo()
        time.tzset()
    tokyo, new_york = h.sender.sent
    assert tokyo.body == "Starts at " + START.astimezone(ZoneInfo("Asia/Tokyo")).strftime("%H:%M")
    later = START + 30 * MIN
    assert new_york.body == "Starts at " + later.astimezone(ZoneInfo("America/New_York")).strftime(
        "%H:%M"
    )


def test_body_across_a_daylight_saving_change(mw: World) -> None:
    """Berlin springs forward at 01:00 UTC on 28 March 2027 (02:00 -> 03:00 local)."""
    h = Harness(mw)
    berlin = ZoneInfo("Europe/Berlin")
    scheduler = ReminderScheduler(
        mw.store, h.rules, h.lead, h.notifications, mw.clock, local_zone=berlin
    )
    start = datetime(2027, 3, 28, 1, 30, tzinfo=ZoneInfo("UTC"))
    h.world.put(start=start)
    h.lead.set_lead_minutes(60)
    h.at(start - 60 * MIN)  # 00:30 UTC = 01:30 CET, before the change
    assert scheduler.run_once() == 1
    (sent,) = h.sender.sent
    assert sent.body == "Starts at 03:30"  # CEST, UTC+2


class QuickWaits(Waits):
    """A `wait` that returns at once (time passes in the test's eyes only) until `after`
    waits were asked for; then it sleeps as `Waits` does."""

    def __init__(self, after: int) -> None:
        super().__init__()
        self.after = after

    def __call__(self, timeout: float, event: threading.Event) -> bool:
        if self.count() < self.after:
            with self._lock:
                self.timeouts.append(timeout)
            return False
        return super().__call__(timeout, event)


def test_planning_that_keeps_failing_backs_off_and_logs_once_per_streak(
    mw: World, caplog: pytest.LogCaptureFixture
) -> None:
    waits = QuickWaits(after=8)
    h = Harness(mw, wait=waits)
    failures = [7]
    real = h.world.store.list_meetings

    def unusable(start: datetime, end: datetime) -> list[MeetingRecord]:
        if failures[0]:
            failures[0] -= 1
            raise RuntimeError("SECRET-detail")
        return real(start, end)

    h.world.store.list_meetings = unusable  # type: ignore[method-assign]
    h.at(START - timedelta(hours=2))
    with caplog.at_level(logging.DEBUG):
        h.scheduler.start()
        try:
            waits.until(lambda: waits.count() >= 8)
        finally:
            h.scheduler.stop()

    assert waits.timeouts[:8] == [5.0, 10.0, 20.0, 40.0, 60.0, 60.0, 60.0, MAX_SLEEP_S]
    mine = [r for r in caplog.records if r.name == "scribe.core.reminders"]
    assert [(r.levelno, r.getMessage()) for r in mine if r.levelno >= logging.INFO] == [
        (logging.WARNING, "Reminder planning failed: RuntimeError."),
        (logging.INFO, "Reminder planning works again after 7 failed tries."),
    ]
    assert "SECRET-detail" not in caplog.text


def test_a_new_failure_streak_starts_again_at_the_short_retry(mw: World) -> None:
    waits = QuickWaits(after=5)
    h = Harness(mw, wait=waits)
    plan = iter([True, True, False, True, False])
    real = h.world.store.list_meetings

    def flaky(start: datetime, end: datetime) -> list[MeetingRecord]:
        if next(plan, False):
            raise RuntimeError("busy")
        return real(start, end)

    h.world.store.list_meetings = flaky  # type: ignore[method-assign]
    h.at(START - timedelta(hours=2))
    h.scheduler.start()
    try:
        waits.until(lambda: waits.count() >= 5)
    finally:
        h.scheduler.stop()

    assert waits.timeouts[:5] == [5.0, 10.0, MAX_SLEEP_S, 5.0, MAX_SLEEP_S]
