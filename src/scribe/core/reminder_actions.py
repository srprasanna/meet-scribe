"""What the buttons of a meeting reminder do (design D7).

`handlers_for(notification_id, meeting_id)` gives one reminder its own handlers, by action id;
the scheduler passes them to `NotificationService.notify(handlers=...)`, so they live and die with
that notification (nothing is registered globally, and after a restart nothing runs). The handlers
only set data: Record and Join & record mark the meeting for recording, nothing here records
anything, and no action ever creates a rule.

- `record`: marks the meeting (by the user).
- `join-record`: marks the meeting first, then opens the meeting's join URL as it is at click
  time (never carried in an action id or notification text). The meeting stays marked whatever
  happens next, and the notice is in-app only (never a native notification) and shows whatever
  the category's setting, as it answers the click. If the opener refuses the address
  (`ValueError`: not https, control characters, too long) the notice has a fixed text and no
  address, which is not trusted enough to show. If the browser fails to launch (`OSError` or
  anything else) the notice, "The link did not open", shows the exact address for copying: it
  passed the opener's checks, so it is bounded. A meeting without a join URL is marked and
  nothing opens (the scheduler does not offer the button then).
- `snooze`: the reminder is due again at `min(now + 1 minute, start)`, and the scheduler is
  poked. At or after the start it does nothing: a snooze ends no later than the start.
- `skip`: the meeting's reminder is skipped, and the scheduler is poked.

Each handler acts once: a second click (the in-app banner can run a handler twice under
concurrent clicks) finds it spent and does nothing. A meeting that has gone since the reminder
is a quiet no-op.

Wiring (Task 34): `handlers_for` is passed to the scheduler as `action_handlers`, and
`scheduler.poke` is bound late to the `poke` argument, because the two refer to each other.
Logs hold meeting ids and exception type names only, never titles or links.
"""

import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Protocol

from scribe.core.calendar_types import MeetingRecord
from scribe.core.meetings import MeetingNotFound
from scribe.core.ports import ChangeNotifier, NotificationAction, UrlOpener
from scribe.core.reminders import AGENDA_PAGE, CATEGORY

__all__ = ["LINK_FAILED_TITLE", "ReminderActions"]

_log = logging.getLogger(__name__)

LINK_FAILED_TITLE = "The link did not open"
SNOOZE_FOR = timedelta(minutes=1)
_CATEGORY = CATEGORY
_COPY_NOTE = "Copy this address into your browser: "
_REFUSED_BODY = "This meeting's link is not a safe web address, so it was not opened."


class ActionMeetings(Protocol):
    """What the actions use of `MeetingService`."""

    def get(self, meeting_id: str) -> MeetingRecord | None: ...

    def mark(self, meeting_id: str, marked: bool) -> None: ...

    def skip(self, meeting_id: str, skipped: bool) -> None: ...


class ActionStore(Protocol):
    """What the actions use of the calendar store."""

    def snooze(self, meeting_id: str, until: datetime) -> bool: ...


class ActionNotifications(Protocol):
    """What the actions use of `NotificationService`."""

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
        in_app_only: bool = False,
    ) -> str: ...


class ReminderActions:
    def __init__(
        self,
        meetings: ActionMeetings,
        store: ActionStore,
        opener: UrlOpener,
        notifications: ActionNotifications,
        clock: Callable[[], datetime],
        notifier: ChangeNotifier,
        poke: Callable[[], None],
    ) -> None:
        self._meetings = meetings
        self._store = store
        self._opener = opener
        self._notifications = notifications
        self._clock = clock
        self._notifier = notifier
        self._poke = poke

    def handlers_for(
        self, notification_id: str, meeting_id: str
    ) -> Mapping[str, Callable[[], None]]:
        """The four handlers of one reminder, each acting on `meeting_id` and only once.

        `notification_id` is not used to look anything up: the handlers are the notification's
        own, so the id only ties them to it in the caller.
        """
        del notification_id
        return {
            "record": _Once(lambda: self._record(meeting_id)),
            "join-record": _Once(lambda: self._join_record(meeting_id)),
            "snooze": _Once(lambda: self._snooze(meeting_id)),
            "skip": _Once(lambda: self._skip(meeting_id)),
        }

    # --- The actions. ---

    def _record(self, meeting_id: str) -> None:
        self._mark(meeting_id)

    def _mark(self, meeting_id: str) -> bool:
        """Marks the meeting; False if it is gone (nothing else may then happen)."""
        try:
            self._meetings.mark(meeting_id, True)
        except MeetingNotFound:
            _log.debug("Reminder action on meeting %s: it is gone.", meeting_id)
            return False
        return True

    def _join_record(self, meeting_id: str) -> None:
        if not self._mark(meeting_id):
            return
        meeting = self._meetings.get(meeting_id)
        url = meeting.join_url if meeting is not None else None
        if not url:
            return
        try:
            self._opener.open(url)
        except ValueError as error:  # the opener refused the address: never echo it
            _log.warning("A meeting link was refused: %s.", type(error).__name__)
            self._link_failed(meeting_id, _REFUSED_BODY)
        except Exception as error:  # OSError, or any launch failure: the address passed its checks
            _log.warning("A meeting link did not open: %s.", type(error).__name__)
            self._link_failed(meeting_id, _COPY_NOTE + url)

    def _link_failed(self, meeting_id: str, body: str) -> None:
        try:
            self._notifications.notify(
                _CATEGORY,
                LINK_FAILED_TITLE,
                body,
                page=AGENDA_PAGE,
                key=f"link-failed:{meeting_id}",
                in_app_only=True,
            )
        except Exception as error:
            _log.warning("The link notice was not shown: %s.", type(error).__name__)

    def _snooze(self, meeting_id: str) -> None:
        meeting = self._meetings.get(meeting_id)
        if meeting is None:
            _log.debug("Reminder action on meeting %s: it is gone.", meeting_id)
            return
        now = self._clock()
        if now >= meeting.start_utc:
            return  # started: a snooze would show the reminder again at once
        until = min(now + SNOOZE_FOR, meeting.start_utc)
        if self._store.snooze(meeting_id, until):  # False: gone, or skipped since
            self._changed()

    def _skip(self, meeting_id: str) -> None:
        try:
            self._meetings.skip(meeting_id, True)
        except MeetingNotFound:
            _log.debug("Reminder action on meeting %s: it is gone.", meeting_id)
            return
        self._changed()

    def _changed(self) -> None:
        try:
            self._notifier.notify("reminders")
        except Exception as error:
            _log.warning("A reminder change was not announced: %s.", type(error).__name__)
        self._poke()


class _Once:
    """Runs its action the first time it is called; later and concurrent calls do nothing.

    The lock is held while the action runs (one lock per handler, so other reminders are not
    held up): that is what makes a concurrent second click wait and then find it spent, and a
    failed attempt, which leaves it unspent, retryable. The cost is that a slow action (a
    browser launch) holds the second click for its duration."""

    def __init__(self, action: Callable[[], None]) -> None:
        self._action = action
        self._lock = threading.Lock()
        self._spent = False

    def __call__(self) -> None:
        with self._lock:
            if self._spent:
                return
            self._action()
            self._spent = True
