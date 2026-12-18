"""`BusNotifier`: turns the core's change areas into events on the bus.

It lives here, not in `scribe.core`, because core must not import the event models. Events carry
only their type: no ids, titles, addresses or text.
"""

from scribe.core.ports import ChangeArea
from scribe.events.bus import EventBus
from scribe.events.models import (
    CalendarAccountsChanged,
    CalendarAgendaChanged,
    CalendarRulesChanged,
    CoreEvent,
    SettingsChanged,
)


class BusNotifier:
    """A `ChangeNotifier` that publishes one event per `notify`."""

    def __init__(self, bus: EventBus) -> None:
        self._bus = bus

    def notify(self, area: ChangeArea) -> None:
        """Publish the event for `area`. An unknown area raises `ValueError` and publishes
        nothing: the core's callers catch and log the error type, so a typo is not silent."""
        self._bus.publish(_event(area))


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
