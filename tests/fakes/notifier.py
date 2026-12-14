"""A `NotificationSender` that records what it was asked to show."""

from collections.abc import Callable

from scribe.core.ports import Notification, SenderCapabilities, SendResult


class FakeNotifier:
    def __init__(
        self, available: bool = True, actions: bool = True, result: SendResult = "sent"
    ) -> None:
        self.available = available
        self.actions = actions
        self.result: SendResult = result
        self.sent: list[Notification] = []
        self.closed = False
        self._handler: Callable[[str, str | None], None] | None = None

    def capabilities(self) -> SenderCapabilities:
        reason = None if self.available else "Notifications are off"
        return SenderCapabilities(available=self.available, actions=self.actions, reason=reason)

    def send(self, notification: Notification) -> SendResult:
        if not self.available:
            return "unavailable"
        if notification.actions and not self.actions:
            return "unavailable"
        if self.result == "sent":
            self.sent.append(notification)
        return self.result

    def set_activation_handler(self, handler: Callable[[str, str | None], None]) -> None:
        self._handler = handler

    def close(self) -> None:
        self.closed = True

    def activate(self, notification_id: str, action_id: str | None = None) -> None:
        if self._handler is not None:
            self._handler(notification_id, action_id)
