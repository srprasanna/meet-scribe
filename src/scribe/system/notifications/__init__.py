"""Desktop notification senders."""

import sys

from scribe.core.datadir import InstallType
from scribe.core.ports import (
    Notification,
    NotificationSender,
    SenderCapabilities,
    SendResult,
)

__all__ = ["UnavailableSender", "default_sender"]


class UnavailableSender:
    """Never sends. Used for unsupported platforms and until adapters exist."""

    def __init__(self, reason: str) -> None:
        self._reason = reason

    def capabilities(self) -> SenderCapabilities:
        return SenderCapabilities(available=False, actions=False, reason=self._reason)

    def send(self, notification: Notification) -> SendResult:
        return "unavailable"

    def set_activation_handler(self, handler: object) -> None:
        return None

    def close(self) -> None:
        return None


def default_sender(install_type: InstallType) -> NotificationSender:
    if sys.platform == "win32":
        from scribe.system.notifications.windows import WindowsNotifier

        return WindowsNotifier(install_type)
    if sys.platform.startswith("linux"):
        from scribe.system.notifications.linux import LinuxNotifier

        return LinuxNotifier()
    return UnavailableSender("Desktop notifications are not supported yet")
