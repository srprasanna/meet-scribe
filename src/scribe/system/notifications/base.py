"""Shared behaviour of the platform notification senders (template method)."""

import abc
import logging
import threading
from collections import OrderedDict
from collections.abc import Callable

from scribe.core.ports import Notification, SenderCapabilities, SendResult

log = logging.getLogger(__name__)

_SEEN_LIMIT = 256


class NotifierRefused(Exception):
    """The OS refused the notification (for example the user turned them off)."""


class NotifierUnavailable(Exception):
    """The notification service cannot be reached."""


class PlatformNotifier(abc.ABC):
    """Implements `NotificationSender`; vendors only implement the three hooks."""

    def __init__(self) -> None:
        self._handler: Callable[[str, str | None], None] | None = None
        self._seen: OrderedDict[tuple[str, str | None], None] = OrderedDict()
        self._seen_lock = threading.Lock()

    @abc.abstractmethod
    def _probe(self) -> SenderCapabilities:
        """Report what the platform can do right now."""

    @abc.abstractmethod
    def _show(self, notification: Notification) -> None:
        """Show it. Raise `NotifierRefused` or `NotifierUnavailable`."""

    @abc.abstractmethod
    def _close(self) -> None:
        """Release platform resources."""

    def capabilities(self) -> SenderCapabilities:
        try:
            return self._probe()
        except Exception as exc:
            log.debug("Notification probe failed", exc_info=True)
            return SenderCapabilities(
                available=False, actions=False, reason=f"{type(exc).__name__} while probing"
            )

    def send(self, notification: Notification) -> SendResult:
        caps = self.capabilities()
        if not caps.available:
            return "unavailable"
        if notification.actions and not caps.actions:
            return "unavailable"
        try:
            self._show(notification)
        except NotifierRefused:
            return "refused"
        except NotifierUnavailable:
            log.debug("Notification service unavailable", exc_info=True)
            return "unavailable"
        except Exception:
            log.debug("Notification failed", exc_info=True)
            return "unavailable"
        return "sent"

    def set_activation_handler(self, handler: Callable[[str, str | None], None]) -> None:
        self._handler = handler

    def close(self) -> None:
        self._close()

    def _activated(self, notification_id: str, action_id: str | None) -> None:
        handler = self._handler
        if handler is None:
            return
        key = (notification_id, action_id)
        with self._seen_lock:
            if key in self._seen:
                return
            self._seen[key] = None
            while len(self._seen) > _SEEN_LIMIT:
                self._seen.popitem(last=False)
        try:
            handler(notification_id, action_id)
        except Exception:
            log.warning("A notification activation handler failed")
            log.debug("Activation handler error", exc_info=True)
