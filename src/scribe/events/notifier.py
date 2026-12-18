"""`BusNotifier`: turns the core's change areas into events on the bus.

It lives here, not in `scribe.core`, because core must not import the event models. Events carry
only their type: no ids, titles, addresses or text.

Listeners (`listen`) hear each area after its event is published: the app uses one to plan
reminders again when the agenda, the rules, the accounts or the reminder settings change.
"""

import logging
import threading
from collections.abc import Callable

from scribe.core.ports import ChangeArea
from scribe.events.bus import EventBus
from scribe.events.models import (
    CalendarAccountsChanged,
    CalendarAgendaChanged,
    CalendarRulesChanged,
    CoreEvent,
    SettingsChanged,
)

_log = logging.getLogger(__name__)


class BusNotifier:
    """A `ChangeNotifier` that publishes one event per `notify`, then tells its listeners."""

    def __init__(self, bus: EventBus) -> None:
        self._bus = bus
        self._lock = threading.Lock()
        self._listeners: list[Callable[[ChangeArea], None]] = []

    def listen(self, listener: Callable[[ChangeArea], None]) -> None:
        """Call `listener(area)` after each event. It runs on the notifying thread and must
        not block; what it raises is logged (by type) and goes no further."""
        with self._lock:
            self._listeners.append(listener)

    def notify(self, area: ChangeArea) -> None:
        """Publish the event for `area`. An unknown area raises `ValueError` and publishes
        nothing: the core's callers catch and log the error type, so a typo is not silent."""
        self._bus.publish(_event(area))
        with self._lock:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(area)
            except Exception as error:
                _log.warning("A change listener failed: %s.", type(error).__name__)


def _event(area: str) -> CoreEvent:
    match area:
        case "accounts":
            return CalendarAccountsChanged()
        case "agenda":
            return CalendarAgendaChanged()
        case "rules":
            return CalendarRulesChanged()
        case "reminders":
            return SettingsChanged(area="reminders")
        case _:
            raise ValueError(f"Unknown change area: {area!r}")
