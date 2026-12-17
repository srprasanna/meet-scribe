"""The calendar contract's cases: one per registered vendor, plus the fake.

A vendor case (Tasks 11 and 12) serves recorded HTTP for each scenario from `transport` and
follows these conventions, so the one suite in `test_contract.py` can run unchanged:

- Calendar `calendar_id` exists, and `calendars` lists it among others.
- `first_sync`: a full read with one event, id `KEEP_ID`, titled, timed inside the contract
  window (now to +14 days), carrying a Microsoft Teams join link; it ends with a position.
- `declined`, `all_day`, `cancelled`: a read (full or incremental) with the event `KEEP_ID` and
  one more, id `ODD_ID`, that is declined, all-day or cancelled.
- `recurring`: three occurrences of one series, in the window, with different ids.
- `empty_delta`: a read from `position` with no change, ending with `position` again.
- `one_change`: a read from `position` with exactly one event.
- `invalid_position`: a read from any position is refused as the vendor refuses a stale one; a
  full read works.
- `endless_pages`: every page names a next page, for ever.
- `problem:<VendorProblem value>`: every request gets that vendor answer, whose text is
  `vendor_text`.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol

import httpx2

from scribe.core.ports import AccountSecrets
from scribe.core.registry import Registration, VendorDeclaration
from scribe.providers.calendar.base import CalendarProvider
from tests.fakes.calendar_vendor import (
    FAKE_POSITION,
    FAKE_VENDOR_TEXT,
    FakeCalendarProvider,
    fake_calendar_declaration,
    fake_calendar_transport,
)

NOW = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)
KEEP_ID = "keep-1"
ODD_ID = "odd-1"


class ContractCase(Protocol):
    id: str
    declaration: VendorDeclaration
    registration: Registration
    expected_scopes: tuple[str, ...]
    calendar_id: str
    position: str
    vendor_text: str

    def make(
        self,
        http: httpx2.Client,
        secrets: AccountSecrets,
        clock: Callable[[], datetime],
        sleep: Callable[[float], None],
    ) -> CalendarProvider: ...

    def transport(self, scenario: str) -> httpx2.BaseTransport: ...


class FakeCase:
    id = "fake"
    declaration = fake_calendar_declaration()
    registration = Registration({"client_id": "client-1"})
    expected_scopes: tuple[str, ...] = ("read",)
    calendar_id = "cal-1"
    position = FAKE_POSITION
    vendor_text = FAKE_VENDOR_TEXT

    def make(
        self,
        http: httpx2.Client,
        secrets: AccountSecrets,
        clock: Callable[[], datetime],
        sleep: Callable[[float], None],
    ) -> CalendarProvider:
        return FakeCalendarProvider(http, secrets, clock, sleep=sleep)

    def transport(self, scenario: str) -> httpx2.BaseTransport:
        return fake_calendar_transport(scenario)


# Tasks 11 and 12 append the Microsoft and Google cases here.
CASES: list[ContractCase] = [FakeCase()]
