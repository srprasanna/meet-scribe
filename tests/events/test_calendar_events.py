"""Calendar events: type-only payloads, and `BusNotifier` turning change areas into events.

The sync tests run the real `CalendarSyncService` over a real `EventBus`.
"""

import asyncio
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import cast, get_args

import pytest
from pydantic import ValidationError

from scribe.core.calendar_sync import CalendarSyncService
from scribe.core.calendar_types import CalendarInfo, VendorProblem
from scribe.core.ports import ChangeArea, ChangeNotifier, CredentialsRejected
from scribe.core.registry import ProviderRegistry
from scribe.events.bus import EventBus
from scribe.events.models import (
    CalendarAccountsChanged,
    CalendarAgendaChanged,
    CalendarRulesChanged,
    CoreEvent,
    EventEnvelope,
    SettingsChanged,
)
from scribe.events.notifier import BusNotifier
from scribe.server.services import DATA_DIR_ENV, build_services
from scribe.storage.database import Database
from tests.core.calendar_helpers import FAKE, Script, delta, ev, full
from tests.core.test_calendar_accounts_manage import harness
from tests.core.test_calendar_accounts_signin import NOW, Harness
from tests.fakes.calendar_vendor import fake_calendar_declaration
from tests.fakes.credentials import FakeBackend
from tests.storage.helpers import opened

EXPECTED: dict[ChangeArea, CoreEvent] = {
    "accounts": CalendarAccountsChanged(),
    "agenda": CalendarAgendaChanged(),
    "rules": CalendarRulesChanged(),
    "reminders": SettingsChanged(area="reminders"),
}


def collect(action: Callable[[BusNotifier], object]) -> list[CoreEvent]:
    """Runs `action` with a notifier over a real bus and returns what was published."""

    async def run() -> list[CoreEvent]:
        bus = EventBus()
        sub = bus.subscribe(asyncio.get_running_loop())
        action(BusNotifier(bus))
        events: list[CoreEvent] = []
        while (event := await sub.get(timeout=0.05)) is not None:
            events.append(event)
        return events

    return asyncio.run(run())


def test_every_change_area_has_an_expected_event() -> None:
    assert set(EXPECTED) == set(get_args(ChangeArea.__value__))


@pytest.mark.parametrize("area", list(EXPECTED))
def test_each_area_publishes_exactly_one_event(area: ChangeArea) -> None:
    assert collect(lambda n: n.notify(area)) == [EXPECTED[area]]


@pytest.mark.parametrize(
    ("model", "type_"),
    [
        (CalendarAccountsChanged, "calendar.accounts.changed"),
        (CalendarAgendaChanged, "calendar.agenda.changed"),
        (CalendarRulesChanged, "calendar.rules.changed"),
    ],
)
def test_calendar_events_carry_only_their_type(
    model: type[CalendarAccountsChanged | CalendarAgendaChanged | CalendarRulesChanged], type_: str
) -> None:
    assert model().model_dump(mode="json") == {"type": type_}
    assert list(model.model_fields) == ["type"]
    assert EventEnvelope.model_validate({"type": type_}).root == model()


def test_envelope_accepts_every_event_the_notifier_publishes() -> None:
    for event in EXPECTED.values():
        assert EventEnvelope.model_validate(event.model_dump(mode="json")).root == event


def test_settings_changed_accepts_the_reminders_area_and_refuses_others() -> None:
    assert SettingsChanged(area="reminders").model_dump(mode="json") == {
        "type": "settings.changed",
        "area": "reminders",
    }
    with pytest.raises(ValidationError):
        SettingsChanged.model_validate({"type": "settings.changed", "area": "calendar"})


def test_areas_fan_out_one_event_each_in_order() -> None:
    def tell(n: BusNotifier) -> None:
        n.notify("accounts")
        n.notify("agenda")
        n.notify("agenda")
        n.notify("reminders")

    assert collect(tell) == [
        CalendarAccountsChanged(),
        CalendarAgendaChanged(),
        CalendarAgendaChanged(),
        SettingsChanged(area="reminders"),
    ]


def test_an_unknown_area_raises_and_publishes_nothing() -> None:
    """Callers catch what `notify` raises and log its type, so a typo cannot go unnoticed."""

    def tell(n: BusNotifier) -> None:
        with pytest.raises(ValueError, match="area"):
            n.notify("nope")  # pyright: ignore[reportArgumentType]

    assert collect(tell) == []


def test_bus_notifier_is_a_change_notifier() -> None:
    notifier: ChangeNotifier = BusNotifier(EventBus())
    assert notifier.notify.__name__ == "notify"


def test_listeners_hear_every_area_after_its_event_is_published() -> None:
    heard: list[tuple[ChangeArea, int]] = []

    def tell(n: BusNotifier) -> None:
        n.listen(lambda area: heard.append((area, 1)))
        n.listen(lambda area: heard.append((area, 2)))
        n.notify("agenda")
        n.notify("reminders")

    assert collect(tell) == [CalendarAgendaChanged(), SettingsChanged(area="reminders")]
    assert heard == [("agenda", 1), ("agenda", 2), ("reminders", 1), ("reminders", 2)]


def test_a_failing_listener_neither_raises_nor_stops_the_others(
    caplog: pytest.LogCaptureFixture,
) -> None:
    heard: list[ChangeArea] = []

    def broken(area: ChangeArea) -> None:
        raise RuntimeError("SECRET-listener-text")

    def tell(n: BusNotifier) -> None:
        n.listen(broken)
        n.listen(heard.append)
        n.notify("rules")

    assert collect(tell) == [CalendarRulesChanged()]
    assert heard == ["rules"]
    assert "RuntimeError" in caplog.text
    assert "SECRET-listener-text" not in caplog.text


def test_an_unknown_area_reaches_no_listener() -> None:
    heard: list[ChangeArea] = []
    notifier = BusNotifier(EventBus())
    notifier.listen(heard.append)
    with pytest.raises(ValueError, match="area"):
        notifier.notify("nope")  # pyright: ignore[reportArgumentType]
    assert heard == []


# --- A real sync service over a real bus. ---


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = opened(tmp_path)
    yield database
    database.close()


def _world(db: Database, notifier: ChangeNotifier) -> tuple[Harness, CalendarSyncService, Script]:
    h = harness(db)
    script = Script()
    service = CalendarSyncService(
        h.store,
        h.service(),
        ProviderRegistry([fake_calendar_declaration()]),
        lambda _vendor: script,
        notifier,
        lambda: h.now,
    )
    return h, service, script


def _add_account(h: Harness) -> str:
    account = h.store.add_account(
        vendor_id=FAKE,
        address="person@example.com",
        display_name="Person",
        client_id="client",
        authority=None,
        registration_source="own",
        now=NOW - timedelta(days=1),
    )
    h.store.replace_calendars(account.id, [CalendarInfo("cal-1", "cal-1", True)])
    h.store.set_watched(account.id, ("cal-1",))
    return account.id


def test_a_sync_that_changes_something_publishes_one_agenda_event(db: Database) -> None:
    async def run() -> list[CoreEvent]:
        bus = EventBus()
        sub = bus.subscribe(asyncio.get_running_loop())
        h, service, script = _world(db, BusNotifier(bus))
        account_id = _add_account(h)
        script.add(account_id, "cal-1", full(ev(account_id, "e1"), ev(account_id, "e2")))
        assert service.sync_account(account_id) is True
        events: list[CoreEvent] = []
        while (event := await sub.get(timeout=0.05)) is not None:
            events.append(event)
        return events

    assert asyncio.run(run()) == [CalendarAgendaChanged()]


def test_a_sync_that_changes_nothing_publishes_nothing(db: Database) -> None:
    async def run() -> tuple[list[CoreEvent], list[CoreEvent]]:
        bus = EventBus()
        sub = bus.subscribe(asyncio.get_running_loop())
        h, service, script = _world(db, BusNotifier(bus))
        account_id = _add_account(h)
        script.add(account_id, "cal-1", full(ev(account_id, "e1")), delta())
        service.sync_account(account_id)
        first: list[CoreEvent] = []
        while (event := await sub.get(timeout=0.05)) is not None:
            first.append(event)
        assert service.sync_account(account_id) is False
        second: list[CoreEvent] = []
        while (event := await sub.get(timeout=0.05)) is not None:
            second.append(event)
        return first, second

    first, second = asyncio.run(run())
    assert first == [CalendarAgendaChanged()]
    assert second == []


def test_a_sync_that_changes_an_account_state_publishes_an_accounts_event(db: Database) -> None:
    async def run() -> list[CoreEvent]:
        bus = EventBus()
        sub = bus.subscribe(asyncio.get_running_loop())
        h, service, script = _world(db, BusNotifier(bus))
        account_id = _add_account(h)
        error = CredentialsRejected("The vendor refused.")
        error.problem = VendorProblem.ACCESS_REVOKED
        script.add(account_id, "cal-1", error)
        assert service.sync_account(account_id) is False
        events: list[CoreEvent] = []
        while (event := await sub.get(timeout=0.05)) is not None:
            events.append(event)
        return events

    assert asyncio.run(run()) == [CalendarAccountsChanged()]


def test_the_services_container_exposes_a_notifier_over_its_bus(tmp_path: Path) -> None:
    services = build_services(
        {DATA_DIR_ENV: str(tmp_path / "data")}, emit=lambda line: None, backend=FakeBackend()
    )

    async def run() -> list[CoreEvent]:
        sub = services.events.subscribe(asyncio.get_running_loop())
        services.notifier.notify("agenda")
        found = await sub.get(timeout=1)
        return [found] if found is not None else []

    try:
        assert asyncio.run(run()) == [CalendarAgendaChanged()]
    finally:
        services.db.close()


def test_listeners_run_after_the_event_is_published() -> None:
    order: list[str] = []

    class RecordingBus:
        def publish(self, event: CoreEvent) -> None:
            order.append(f"published {event.type}")

    notifier = BusNotifier(cast(EventBus, RecordingBus()))
    notifier.listen(lambda area: order.append(f"heard {area}"))
    notifier.notify("agenda")
    assert order == [f"published {CalendarAgendaChanged().type}", "heard agenda"]
