"""Windows toast notifications (design D8, D11)."""

import logging
import threading
from collections.abc import Callable
from typing import Protocol

from scribe.core.datadir import InstallType
from scribe.core.ports import Notification, SenderCapabilities
from scribe.system.notifications.base import NotifierRefused, PlatformNotifier

log = logging.getLogger(__name__)

# The Tauri identifier the NSIS and MSI installers register as the AppUserModelID.
APP_ID = "com.srprasanna.meetscribe"
APP_NAME = "Meet Scribe"
_INSTALLED: frozenset[str] = frozenset({"nsis", "msi"})


class Toaster(Protocol):
    def show(self, notification: Notification, on_activated: Callable[[str | None], None]) -> None:
        """Show a toast. `on_activated(None)` for a body click, `(action_id)` for a button.

        Raises `NotifierRefused` when Windows will not show it.
        """
        ...


class _WinToaster:
    """The only code that touches `windows_toasts`."""

    def __init__(self) -> None:
        from windows_toasts import (  # pyright: ignore[reportMissingImports]
            InteractableWindowsToaster,
        )

        self._toaster = InteractableWindowsToaster(APP_NAME, APP_ID)

    def show(self, notification: Notification, on_activated: Callable[[str | None], None]) -> None:
        from windows_toasts import (  # pyright: ignore[reportMissingImports]
            NotificationSetting,
            Toast,
            ToastActivatedEventArgs,
            ToastButton,
        )

        setting = self._toaster.notification_setting
        if setting is not None and setting != NotificationSetting.Enabled:
            raise NotifierRefused(f"Windows notifications are off ({setting.name})")

        def clicked(args: ToastActivatedEventArgs) -> None:
            on_activated(args.arguments or None)

        toast = Toast(
            [notification.title, notification.body],
            actions=[ToastButton(a.label, a.id) for a in notification.actions],
            on_activated=clicked,
        )
        try:
            self._toaster.show_toast(toast)
        except OSError as exc:
            raise NotifierRefused("Windows refused the notification") from exc


def _default_toaster() -> Toaster:
    return _WinToaster()


class WindowsNotifier(PlatformNotifier):
    def __init__(
        self,
        install_type: InstallType,
        toaster_factory: Callable[[], Toaster] | None = None,
    ) -> None:
        super().__init__()
        self._install_type = install_type
        self._factory = toaster_factory or _default_toaster
        self._toaster: Toaster | None = None
        self._lock = threading.Lock()

    def _probe(self) -> SenderCapabilities:
        if self._install_type not in _INSTALLED:
            return SenderCapabilities(
                available=False, actions=False, reason="Notifications need the installed app."
            )
        return SenderCapabilities(available=True, actions=True)

    def _show(self, notification: Notification) -> None:
        with self._lock:
            if self._toaster is None:
                self._toaster = self._factory()
            toaster = self._toaster
        notification_id = notification.id
        toaster.show(notification, lambda action_id: self._activated(notification_id, action_id))

    def _close(self) -> None:
        with self._lock:
            self._toaster = None
