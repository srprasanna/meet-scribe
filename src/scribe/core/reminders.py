"""The reminder scheduler (design D7): one timer thread over the pure planner.

`run_once` plans with the current time and, for each reminder due now, first claims it in the
store (`claim_reminder`: one conditional write, so it is shown at most once per meeting and start,
across restarts and concurrent callers) and only then sends it through the notification service.
A send that fails after the claim loses that one reminder rather than repeating it: the trade-off
D7 chose. With the "reminders" category off nothing is claimed, so turning it back on while a
reminder is still due shows it. The category is checked again just before each claim; it can
still be turned off between that check and the send, and then that one reminder is claimed but
not shown (the service suppresses it). That window is a few milliseconds and is accepted.

A reminder's id is `reminder:<meeting_id>:<start_epoch>` (start in whole UTC seconds), so two
meetings at one start, or one meeting moved to a new start, never share one. The id is passed to
the notification service as the notice `key`. After the claim and before the send, the optional
`action_handlers(id, meeting_id)` factory (`ReminderActions.handlers_for`, wired at startup) gives
the reminder's own handlers by action id; they are passed to `notify(handlers=...)`, so each
reminder's buttons act on its own meeting and live as long as its notification. Handlers for
actions this reminder does not offer are dropped first. The title is
the meeting title as bounded plain text, the body the local start time, and the actions are
`record`, `join-record` (only when the meeting has a join URL), `snooze` and `skip`. An
"in progress" reminder has no `snooze`: a snooze ends no later than the start, which has passed,
so it could only show the reminder again at once. No join URL is ever in the title, the body or an
action id, and the logs hold meeting ids and exception type names only.

The thread runs `cycle` at start and after every wait: one plan, the reminders due in it, then a
wait computed from that same plan. A wait lasts until the next reminder is due, at most
`MAX_SLEEP_S` (so changed settings or a clock that jumped are seen within a minute) and at least
`MIN_SLEEP_S` (a reminder that stays due, such as one with the category off, never makes it
spin). A cycle that fails (the store busy for a moment) is retried after `RETRY_S`, doubling
with each failure in a row up to `MAX_RETRY_S`; a run of failures logs one WARNING when it starts
and one INFO line (a count) when planning works again. `stop()`
during a batch leaves the rest of it unclaimed. The start time is shown in the system's zone,
re-read before each reminder where the platform can (`time.tzset`, not on Windows). `poke()` ends
the wait early: call it when the agenda or the settings change, and after a wake. No lock is held
while planning or sending: concurrent `run_once` calls are safe because the claim decides who shows
a reminder.
"""

import logging
import threading
import time
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta, tzinfo
from typing import Protocol

from scribe.core.calendar_types import MeetingRecord, RuleRecord
from scribe.core.meetings import effective_action
from scribe.core.ports import NotificationAction
from scribe.core.reminder_plan import IN_PROGRESS_WINDOW, Due, plan

__all__ = [
    "CATEGORY",
    "MAX_RETRY_S",
    "MAX_SLEEP_S",
    "MAX_TITLE",
    "MIN_SLEEP_S",
    "RETRY_S",
    "ReminderScheduler",
    "default_wait",
    "notification_id",
    "plain_title",
    "reminder_actions",
]

_log = logging.getLogger(__name__)

CATEGORY = "reminders"
AGENDA_PAGE = "/agenda"  # an app path only: no meeting id, title or URL
MAX_SLEEP_S = 60.0
MIN_SLEEP_S = 1.0
RETRY_S = 5.0
MAX_RETRY_S = 60.0
MAX_TITLE = 80
_FALLBACK_TITLE = "Meeting"

RECORD = NotificationAction("record", "Record")
JOIN_RECORD = NotificationAction("join-record", "Join & record")
SNOOZE = NotificationAction("snooze", "Snooze")
SKIP = NotificationAction("skip", "Skip")

# Bidirectional controls: they can reorder what the user reads.
_BIDI = frozenset(
    "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069",
)
# Joiners shape emoji and some scripts inside a title; alone they show nothing.
_JOINERS = "\u200c\u200d"


class ReminderStore(Protocol):
    """What the scheduler uses of the calendar store."""

    def list_meetings(self, start: datetime, end: datetime) -> list[MeetingRecord]: ...

    def claim_reminder(self, meeting_id: str, start: datetime, now: datetime) -> bool: ...


class RuleSource(Protocol):
    """What the scheduler uses of `RuleService`."""

    def list(self) -> list[RuleRecord]: ...


class LeadTime(Protocol):
    """What the scheduler uses of `ReminderSettings`."""

    def lead_minutes(self) -> int: ...


class Notifications(Protocol):
    """What the scheduler uses of `NotificationService`."""

    def is_enabled(self, category: str) -> bool: ...

    def notify(
        self,
        category: str,
        title: str,
        body: str,
        actions: Sequence[NotificationAction] = (),
        page: str | None = None,
        key: str | None = None,
        *,
        handlers: Mapping[str, Callable[[], None]] | None = None,
    ) -> str: ...


def default_wait(timeout: float, event: threading.Event) -> bool:
    """Sleep up to `timeout` seconds; True if `event` was set (a poke or a stop)."""
    return event.wait(timeout)


def plain_title(title: str) -> str:
    """The meeting title as one line of plain text, at most `MAX_TITLE` characters.

    Control characters, lone surrogates (which cannot be encoded), line breaks and
    bidirectional controls become spaces; other invisible format characters (zero-width space,
    byte-order mark, word joiner, soft hyphen) are removed, except the zero-width joiner and
    non-joiner inside the text. Runs of white space become one space, and a longer title is cut
    with `…`. A title with nothing visible left is "Meeting". Markup is not interpreted:
    `<b>x</b>` stays those characters (senders show the title as plain text).
    """
    text = " ".join("".join(_plain_char(char) for char in title).split()).strip(_JOINERS + " ")
    if not text:
        return _FALLBACK_TITLE
    if len(text) > MAX_TITLE:
        text = text[: MAX_TITLE - 1].rstrip(_JOINERS + " ") + "…"
    return text


def _plain_char(char: str) -> str:
    if char in _BIDI:
        return " "
    kind = unicodedata.category(char)
    if kind in ("Cc", "Cs", "Zl", "Zp"):
        return " "
    if kind == "Cf" and char not in _JOINERS:
        return ""
    return char


def notification_id(meeting_id: str, start: datetime) -> str:
    """`reminder:<meeting_id>:<start_epoch>`: one per meeting and start."""
    return f"reminder:{meeting_id}:{int(start.timestamp())}"


def reminder_actions(has_join_url: bool, in_progress: bool) -> tuple[NotificationAction, ...]:
    """Record, Join & record (with a join URL), Snooze (not once started) and Skip."""
    actions = [RECORD]
    if has_join_url:
        actions.append(JOIN_RECORD)
    if not in_progress:
        actions.append(SNOOZE)
    actions.append(SKIP)
    return tuple(actions)


class ReminderScheduler:
    """Shows each due reminder once; a thread runs it on time (`start`, `stop`, `poke`)."""

    def __init__(
        self,
        store: ReminderStore,
        rules: RuleSource,
        settings: LeadTime,
        notifications: Notifications,
        clock: Callable[[], datetime],
        wait: Callable[[float, threading.Event], bool] = default_wait,
        *,
        action_handlers: Callable[[str, str], Mapping[str, Callable[[], None]]] | None = None,
        local_zone: tzinfo | None = None,
    ) -> None:
        """`action_handlers(notification_id, meeting_id)` gives each reminder's own action
        handlers, before it is sent. `local_zone` formats the start time; None means the
        system's zone at the time of sending (re-read from the system each time, where the
        platform allows: `time.tzset`)."""
        self._store = store
        self._rules = rules
        self._settings = settings
        self._notifications = notifications
        self._clock = clock
        self._wait = wait
        self._action_handlers = action_handlers
        self._zone = local_zone
        self._lifecycle = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._wake = threading.Event()

    # --- Planning and sending. ---

    def run_once(self) -> int:
        """Shows every reminder due now; returns how many were shown (natively or in the app).

        Raises what reading the agenda raises, and `ValueError` for a naive clock. A failure to
        send one reminder is logged and does not stop the others.
        """
        return self._cycle(None)[0]

    def next_wait(self) -> float:
        """Seconds until the next reminder is due, from `MIN_SLEEP_S` to `MAX_SLEEP_S`,
        without showing anything."""
        now = self._clock()
        return self._wait_for(self._plan(now), now, now)

    def cycle(self) -> float:
        """What the thread does each time it wakes: `run_once`, then the seconds to sleep,
        taken from the same plan (one read of the agenda and the rules per cycle)."""
        return self._cycle(None)[1]

    def _cycle(self, stop: threading.Event | None) -> tuple[int, float]:
        now = self._clock()
        dues = self._plan(now)
        shown = 0
        if self._notifications.is_enabled(CATEGORY):
            for due, meeting in dues:
                if due.at > now:
                    continue
                if stop is not None and stop.is_set():
                    break  # stopped: the rest stay unclaimed for the next start
                try:
                    if self._show(due, meeting, now):
                        shown += 1
                except Exception as error:
                    _log.warning("A reminder was not shown: %s.", type(error).__name__)
                    _log.debug("Reminder for meeting %s not shown.", due.meeting_id)
        return shown, self._wait_for(dues, now, self._clock())

    @staticmethod
    def _wait_for(dues: list[tuple[Due, MeetingRecord]], planned: datetime, now: datetime) -> float:
        """Seconds from `now` until the first reminder that was not yet due at `planned`.

        Those due at `planned` were shown or deliberately not (category off), so they do not
        count, or a reminder that stays due would make the thread spin. One that has fallen due
        since (sending took time) waits `MIN_SLEEP_S`.
        """
        upcoming = [due.at for due, _ in dues if due.at > planned]
        if not upcoming:
            return MAX_SLEEP_S
        seconds = (min(upcoming) - now).total_seconds()
        return min(MAX_SLEEP_S, max(MIN_SLEEP_S, seconds))

    def _plan(self, now: datetime) -> list[tuple[Due, MeetingRecord]]:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("the clock must give an aware datetime")
        lead = timedelta(minutes=self._settings.lead_minutes())
        # Meetings running now (in-progress reminders) and those due before the next wake.
        horizon = now + lead + timedelta(seconds=2 * MAX_SLEEP_S)
        meetings = self._store.list_meetings(now - IN_PROGRESS_WINDOW, horizon)
        rules = self._rules.list()
        by_id = {meeting.id: meeting for meeting in meetings}
        dues = plan(now, meetings, lambda meeting: effective_action(meeting, rules), lead)
        return [(due, by_id[due.meeting_id]) for due in dues]

    def _show(self, due: Due, meeting: MeetingRecord, now: datetime) -> bool:
        if not self._notifications.is_enabled(CATEGORY):
            return False  # turned off since the plan: claim nothing
        if not self._store.claim_reminder(due.meeting_id, due.start, now):
            return False  # shown already, skipped or moved since the plan
        nid = notification_id(due.meeting_id, due.start)
        actions = reminder_actions(bool(meeting.join_url), due.in_progress)
        offered = {action.id for action in actions}
        handlers: dict[str, Callable[[], None]] = {}
        if self._action_handlers is not None:
            try:
                made = self._action_handlers(nid, due.meeting_id)
                handlers = {a: h for a, h in made.items() if a in offered}
            except Exception as error:
                # The reminder still matters more than its buttons.
                _log.warning("Reminder actions were not prepared: %s.", type(error).__name__)
        outcome = self._notifications.notify(
            CATEGORY,
            plain_title(meeting.title),
            self._body(due),
            actions,
            page=AGENDA_PAGE,
            key=nid,
            handlers=handlers,
        )
        _log.debug("Reminder for meeting %s: %s.", due.meeting_id, outcome)
        return outcome != "suppressed"

    def _body(self, due: Due) -> str:
        zone = self._zone
        if zone is None:
            _reread_system_zone()
        local = due.start.astimezone(zone).strftime("%H:%M")
        if due.in_progress:
            return f"In progress, started at {local}"
        return f"Starts at {local}"

    # --- The thread. ---

    @property
    def running(self) -> bool:
        with self._lifecycle:
            return self._thread is not None

    def start(self) -> None:
        """Starts the thread, which plans at once. Does nothing if it is running."""
        with self._lifecycle:
            if self._thread is not None:
                return
            self._stop = threading.Event()
            self._wake = threading.Event()
            thread = threading.Thread(
                target=self._run,
                args=(self._stop, self._wake),
                name="scribe-reminders",
                daemon=True,
            )
            self._thread = thread
            try:
                thread.start()
            except BaseException:
                self._thread = None
                raise

    def stop(self) -> None:
        """Stops the thread and waits for it. Does nothing if it is not running."""
        with self._lifecycle:
            thread, self._thread = self._thread, None
            self._stop.set()
            self._wake.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join()

    def poke(self) -> None:
        """Plan again now (the agenda or a setting changed, or the device woke)."""
        with self._lifecycle:
            wake = self._wake
        wake.set()

    def _run(self, stop: threading.Event, wake: threading.Event) -> None:
        failures = 0  # cycles that failed in a row
        while not stop.is_set():
            wake.clear()  # before planning: a poke during the cycle cuts the next wait short
            try:
                delay = self._cycle(stop)[1]
            except Exception as error:  # the loop must survive anything a cycle raises
                failures += 1
                if failures == 1:
                    _log.warning("Reminder planning failed: %s.", type(error).__name__)
                else:
                    _log.debug("Reminder planning failed again: %s.", type(error).__name__)
                # A store busy for a moment is retried soon; one that stays unusable less often.
                delay = min(MAX_RETRY_S, RETRY_S * 2 ** (failures - 1))
            else:
                if failures:
                    _log.info("Reminder planning works again after %d failed tries.", failures)
                failures = 0
            if stop.is_set():
                break
            try:
                self._wait(delay, wake)
            except Exception as error:
                _log.warning("The reminder wait failed: %s.", type(error).__name__)
                stop.wait(RETRY_S)  # no spinning if the wait keeps failing; stop ends it


def _reread_system_zone() -> None:
    """Make `astimezone()` see a time zone the user changed while the app runs. POSIX only:
    Windows has no `time.tzset`, and there the zone stays as the process started with it."""
    tzset = getattr(time, "tzset", None)
    if tzset is not None:
        tzset()
