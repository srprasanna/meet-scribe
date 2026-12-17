"""When to check for updates and whether one may be installed. The UI calls the updater itself."""

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from scribe.core.datadir import InstallType
from scribe.core.ports import DataUnavailable, RecordingState, SettingsStore
from scribe.core.tray import TrayMenu

log = logging.getLogger(__name__)

_AUTO_CHECK = "updates.auto_check"
_LAST_SUCCESS = "updates.last_success"
_NOTIFIED = "updates.notified_version"
_INTERVAL = timedelta(hours=24)
_SELF_UPDATING: frozenset[str] = frozenset({"nsis", "msi", "appimage"})
_NOT_SELF_UPDATING = (
    "This installation is not updated by the app. Download the new version from the releases page."
)
_RECORDING = "A recording is in progress. Install the update after it ends."


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class AvailableUpdate:
    version: str
    notes: str | None


@dataclass(frozen=True)
class UpdatesView:
    auto_check: bool
    check_due: bool
    last_success: datetime | None
    install_type: InstallType
    self_updating: bool
    install_allowed: bool
    blocked_reason: str | None
    available: AvailableUpdate | None


class UpdateObserver(Protocol):
    """Told, with no lock held, what the service did."""

    def changed(self) -> None:
        """What `view()` shows has changed."""
        ...

    def announce(self, update: AvailableUpdate) -> None:
        """An update this user has not been told about yet."""
        ...


class UpdateService:
    """Policy only: the schedule, the last success, the update found and whether to install.

    A check sends nothing but what the updater plugin sends. Building this emits nothing to the
    tray, which is not to be written to before the core says READY.
    """

    def __init__(
        self,
        settings: SettingsStore,
        recording: RecordingState,
        install_type: InstallType,
        tray: TrayMenu,
        clock: Callable[[], datetime] = utc_now,
        observer: UpdateObserver | None = None,
    ) -> None:
        self._observer = observer
        self._notified: str | None = None  # this launch only, for when settings cannot keep it
        self._settings = settings
        self._recording = recording
        self._install_type: InstallType = install_type
        self._tray = tray
        self._clock = clock
        self._lock = threading.Lock()
        self._last_attempt: datetime | None = None  # this launch only
        self._available: AvailableUpdate | None = None

    def auto_check(self) -> bool:
        """On unless the user turned it off. Raises `DataUnavailable`."""
        return self._settings.get(_AUTO_CHECK) is not False

    def set_auto_check(self, enabled: bool) -> None:
        self._settings.set(_AUTO_CHECK, enabled)

    def view(self) -> UpdatesView:
        """Never raises: unreadable settings only mean that no check is due."""
        try:
            auto = self.auto_check()
            last_success = self._read_last_success()
            readable = True
        except DataUnavailable:
            auto, last_success, readable = True, None, False
        now = self._clock()
        with self._lock:
            attempt = self._last_attempt
            if attempt is not None and attempt > now:
                # The clock went back. Counting from now keeps checks neither stuck nor constant.
                attempt = self._last_attempt = now
            due = readable and auto and (attempt is None or now - attempt >= _INTERVAL)
            available = self._available
        self_updating = self._install_type in _SELF_UPDATING
        recording = self._recording.is_recording()
        reason = None
        if not self_updating:
            reason = _NOT_SELF_UPDATING
        elif recording:
            reason = _RECORDING
        return UpdatesView(
            auto_check=auto,
            check_due=due,
            last_success=last_success,
            install_type=self._install_type,
            self_updating=self_updating,
            install_allowed=reason is None,
            blocked_reason=reason,
            available=available,
        )

    def record_result(self, ok: bool, available: AvailableUpdate | None) -> None:
        """What a check found. A failed one changes nothing but when the next is due.

        Raises `DataUnavailable` if the success cannot be kept; only the attempt is then recorded.
        """
        now = self._clock()
        with self._lock:
            # First, so that a success that cannot be kept does not leave a check due at every poll.
            self._last_attempt = now
        if not ok:
            return
        self._settings.set(_LAST_SUCCESS, now.isoformat())
        with self._lock:
            self._available = available
        # After the lock is let go: the tray writes to the shell, which may be slow to read.
        self._tray.set_update(available.version if available else None)
        announce = available is not None and self._claim(available.version)
        if self._observer is not None:
            self._observer.changed()
            if announce and available is not None:
                self._observer.announce(available)

    def reset(self) -> None:
        """Forgets the update found and the one announced, as after all data is deleted."""
        with self._lock:
            self._available = None
            self._notified = None
        try:
            self._settings.set(_NOTIFIED, None)
        except DataUnavailable:
            log.debug("The announced version could not be cleared")
        self._tray.set_update(None)
        if self._observer is not None:
            self._observer.changed()

    def _claim(self, version: str) -> bool:
        """True once per version: records that it is to be announced."""
        try:
            stored = self._settings.get(_NOTIFIED)
        except DataUnavailable:
            stored = None
        with self._lock:
            if version in (stored, self._notified):
                return False
            self._notified = version
        try:
            self._settings.set(_NOTIFIED, version)
        except DataUnavailable:
            log.debug("The announced version could not be kept")
        return True

    def _read_last_success(self) -> datetime | None:
        value = self._settings.get(_LAST_SUCCESS)
        if not isinstance(value, str):
            return None
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        return parsed if parsed.tzinfo else None
