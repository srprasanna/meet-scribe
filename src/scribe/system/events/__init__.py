"""Wake and network watchers: the platform's implementations of `PowerWatcher`/`NetworkWatcher`."""

import logging
import sys
from collections.abc import Callable

from scribe.core.ports import NetworkWatcher, PowerWatcher, WatcherUnavailable

log = logging.getLogger(__name__)


class UnavailableWatcher:
    """A watcher for a platform with no implementation (yet): `start` always raises.

    `SystemEvents` logs that and falls back to the clock-gap detector for wake.
    """

    def start(self, on_event: Callable[[], None]) -> None:
        raise WatcherUnavailable("This platform cannot report these events")

    def stop(self) -> None:
        return None


def default_watchers(platform: str = sys.platform) -> tuple[PowerWatcher, NetworkWatcher]:
    """The wake and network watchers for `platform`."""
    if platform == "win32":
        from scribe.system.events.windows import WindowsNetworkWatcher, WindowsPowerWatcher

        return WindowsPowerWatcher(), WindowsNetworkWatcher()
    if platform == "linux":
        from scribe.system.events.linux import JeepneyBus, LinuxNetworkWatcher, LinuxPowerWatcher

        # One bus (connection and thread) per watcher, so each starts and stops on its own.
        return LinuxPowerWatcher(JeepneyBus()), LinuxNetworkWatcher(JeepneyBus())
    return UnavailableWatcher(), UnavailableWatcher()
