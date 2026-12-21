"""The reminder lead time: whole minutes from 0 to 60, 2 until the user changes it."""

import logging
from typing import TypeGuard

from scribe.core.ports import ChangeNotifier, DataUnavailable, SettingsStore

__all__ = ["DEFAULT_LEAD_MINUTES", "InvalidLeadTime", "ReminderSettings"]

_log = logging.getLogger(__name__)

_KEY = "reminders.lead_minutes"
DEFAULT_LEAD_MINUTES = 2
_MAX = 60


class InvalidLeadTime(ValueError):
    """The lead time is not a whole number of minutes from 0 to 60."""


def _valid(value: object) -> TypeGuard[int]:
    # A bool is an int in Python but not a number of minutes.
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= _MAX


class ReminderSettings:
    def __init__(self, settings: SettingsStore, notifier: ChangeNotifier) -> None:
        self._settings = settings
        self._notifier = notifier

    def lead_minutes(self) -> int:
        """The stored lead time; the default when none is stored, the value is not a whole
        number from 0 to 60, or the store cannot be read (reminders must keep working)."""
        try:
            value = self._settings.get(_KEY)
        except DataUnavailable:
            _log.warning("The reminder lead time could not be read; using the default.")
            return DEFAULT_LEAD_MINUTES
        if _valid(value):
            return value
        return DEFAULT_LEAD_MINUTES

    def set_lead_minutes(self, value: int) -> None:
        """Store the lead time and tell the UI. Raises `InvalidLeadTime` (nothing changes) for
        anything but a whole number from 0 to 60; `DataUnavailable` if it cannot be stored."""
        if not _valid(value):
            raise InvalidLeadTime("The lead time is a whole number of minutes from 0 to 60.")
        self._settings.set(_KEY, value)
        try:
            self._notifier.notify("reminders")
        except Exception as error:
            _log.warning("A reminder setting change was not announced: %s.", type(error).__name__)
