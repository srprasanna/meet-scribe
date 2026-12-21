"""Sends notifications by category, with an in-app notice when the OS cannot show one.

Notices are kept in memory only. Titles and bodies pass through a redactor first, so no secret or
meeting path reaches the OS or the UI.

An action runs the notification's own handler for it, if `notify` was given one, else the handler
registered for that action id with `register_action`. Own handlers live as long as their
notification: they go when the notice is dismissed, replaced by key or dropped, and when a native
click has been handled; they are never logged or shown.
"""

import logging
import threading
import uuid
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from scribe.core.ports import (
    DataUnavailable,
    Notification,
    NotificationAction,
    NotificationSender,
    SettingsStore,
)
from scribe.core.text_checks import without_lone_surrogates
from scribe.events.models import CoreEvent, NoticesChanged, SettingsChanged
from scribe.notifications.categories import NotificationCategory

log = logging.getLogger(__name__)

_MAX_LIVE = 100
_MAX_NOTICES = 50

Outcome = Literal["native", "in_app", "suppressed"]


class UnknownCategory(KeyError):
    """No notification category has this id."""

    def __str__(self) -> str:
        return "This kind of notification does not exist."


class UnknownNotice(KeyError):
    """No notice has this id: it may have been dismissed."""

    def __str__(self) -> str:
        return "This notice no longer exists."


class UnknownAction(KeyError):
    """The notice has no such action."""

    def __str__(self) -> str:
        return "This notice has no such action."


@dataclass(frozen=True)
class Notice:
    id: str
    category: str
    title: str
    body: str
    actions: tuple[NotificationAction, ...]
    page: str | None
    key: str | None = None
    handlers: Mapping[str, Callable[[], None]] = field(
        default_factory=lambda: {}, repr=False, compare=False
    )


@dataclass(frozen=True)
class _Live:
    page: str | None
    actions: frozenset[str]
    handlers: Mapping[str, Callable[[], None]]


def _no_redaction(text: str) -> str:
    return text


class NotificationService:
    def __init__(
        self,
        sender: NotificationSender,
        settings: SettingsStore,
        categories: Sequence[NotificationCategory],
        publish: Callable[[CoreEvent], None],
        show_window: Callable[[str | None], None],
        redact: Callable[[str], str] = _no_redaction,
    ) -> None:
        self._sender = sender
        self._settings = settings
        self._categories = {category.id: category for category in categories}
        self._publish = publish
        self._show_window = show_window
        self._redact = redact
        self._lock = threading.Lock()
        self._handlers: dict[str, Callable[[], None]] = {}
        self._notices: list[Notice] = []
        self._live: OrderedDict[str, _Live] = OrderedDict()
        sender.set_activation_handler(self.on_activated)

    def register_action(self, action_id: str, handler: Callable[[], None]) -> None:
        with self._lock:
            self._handlers[action_id] = handler

    def _category(self, category: str) -> NotificationCategory:
        try:
            return self._categories[category]
        except KeyError:
            raise UnknownCategory(category) from None

    def is_enabled(self, category: str) -> bool:
        known = self._category(category)
        try:
            value = self._settings.get("notifications." + known.id)
        except DataUnavailable:
            return known.default
        return value if isinstance(value, bool) else known.default

    def set_enabled(self, category: str, enabled: bool, *, announce: bool = True) -> bool:
        """Turning a category off also takes down its notices still showing in the app.

        `announce=False` leaves the events to the caller, which may hold a lock meanwhile; the
        result says whether notices were removed (the caller then announces `NoticesChanged`).
        """
        known = self._category(category)
        self._settings.set("notifications." + known.id, enabled)
        removed = False
        if not enabled:
            with self._lock:
                kept = [n for n in self._notices if n.category != known.id]
                removed = len(kept) != len(self._notices)
                self._notices = kept
        if announce:
            self._publish(SettingsChanged(area="notifications"))
            if removed:
                self._publish(NoticesChanged())
        return removed

    def categories_view(self) -> list[tuple[NotificationCategory, bool]]:
        return [(c, self.is_enabled(c.id)) for c in self._categories.values()]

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
    ) -> Outcome:
        """`handlers` are this notification's own, by action id (each must be one of
        `actions`, else `ValueError`); they take precedence over `register_action`'s.

        `in_app_only` skips the sender entirely: the notice is shown in the app only, for text
        that must not leave it (a link to copy). Such a notice answers the user's own action, not an
        unsolicited event, so the category's on/off setting does not gate it; the category id
        only groups it (an unknown id is still an error)."""
        wanted = tuple(actions)
        own = dict(handlers or {})
        if not own.keys() <= {a.id for a in wanted}:
            raise ValueError("A handler is given for an action the notification does not have")
        if in_app_only:
            self._category(category)  # an unknown id is still an error
        elif not self.is_enabled(category):
            return "suppressed"
        # A lone surrogate cannot be encoded for the OS or the UI (a calendar title may hold one).
        title = without_lone_surrogates(self._redact(title))
        body = without_lone_surrogates(self._redact(body))
        notification = Notification(uuid.uuid4().hex, title, body, wanted)
        capabilities = None if in_app_only else self._sender.capabilities()
        if capabilities is None:
            log.debug("Notification shown in the app: in-app only")
        elif capabilities.available and (capabilities.actions or not wanted):
            # Remembered before sending: a click can arrive before `send` returns.
            with self._lock:
                self._live[notification.id] = _Live(page, frozenset(a.id for a in wanted), own)
                while len(self._live) > _MAX_LIVE:
                    self._live.popitem(last=False)
            result = self._sender.send(notification)
            if result == "sent":
                return "native"
            with self._lock:
                self._live.pop(notification.id, None)
            log.debug("Notification shown in the app: the system did not take it (%s)", result)
        else:
            log.debug(
                "Notification shown in the app: %s",
                capabilities.reason or "the system cannot show it with its actions",
            )
        notice = Notice(uuid.uuid4().hex, category, title, body, wanted, page, key, own)
        with self._lock:
            if key is not None:
                self._notices = [n for n in self._notices if n.key != key]
            self._notices.append(notice)
            del self._notices[:-_MAX_NOTICES]
        self._publish(NoticesChanged())
        return "in_app"

    def notices(self) -> list[Notice]:
        with self._lock:
            return list(self._notices)

    def dismiss(self, notice_id: str) -> None:
        with self._lock:
            kept = [n for n in self._notices if n.id != notice_id]
            changed = len(kept) != len(self._notices)
            self._notices = kept
        if changed:
            self._publish(NoticesChanged())

    def run_action(self, notice_id: str, action_id: str) -> None:
        with self._lock:
            notice = next((n for n in self._notices if n.id == notice_id), None)
            if notice is None:
                raise UnknownNotice(notice_id)
            handler = notice.handlers.get(action_id)
            if handler is None:
                handler = self._handlers.get(action_id)
            if handler is None or action_id not in {a.id for a in notice.actions}:
                raise UnknownAction(action_id)
        handler()
        self.dismiss(notice_id)

    def on_activated(self, notification_id: str, action_id: str | None) -> None:
        """Called by the sender, from its own thread, when the user clicks a notification."""
        with self._lock:
            live = self._live.pop(notification_id, None)  # once: a second click finds nothing
        if live is None:
            return
        handler = None
        if action_id is not None:
            handler = live.handlers.get(action_id)
            if handler is None:
                with self._lock:
                    handler = self._handlers.get(action_id)
        if action_id is None:
            self._show_window(live.page)
            return
        if action_id not in live.actions or handler is None:
            log.debug("A notification action has no handler")
            return
        try:
            handler()
        except Exception as error:
            # By type only: an exception's text may hold what the handler worked on.
            log.warning("A notification action failed: %s", type(error).__name__)
