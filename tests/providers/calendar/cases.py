"""The calendar contract's cases: one per registered vendor, plus the fake.

A vendor case (Tasks 11 and 12) serves recorded HTTP for each scenario from `transport`, and
declares the facts the suite compares against. Scenario conventions:

- `calendars`: lists `calendar_id` (and, if `multiple-calendars` is declared, another).
- `first_sync`: a full read of `calendar_id` with one event, id `keep_id`, with a title, a time
  inside the contract window (now to +14 days) and a join link giving `join_platform`; it ends
  with a position if `delta-sync` is declared.
- `declined`, `all_day`, `cancelled`: a read (full or incremental) with event `keep_id` and
  another, id `odd_id`, that is declined, all-day or cancelled.
- `recurring`: three or more occurrences of one series, in the window, with different ids.
- `empty_delta`: a read from `position` without change, ending with `position`.
- `one_change`: a read from `position` with exactly one event.
- `invalid_position`: a read from any position is refused as a stale one is; a full read
  works and gives `keep_id` only.
- `endless_pages`: every page, full or incremental, names a next page.
- `problem:<VendorProblem value>`: every request gets that answer, with `vendor_text` in it.
  A case lists in `problems` only the problems its vendor really has, and the methods that
  show each: `sign_in`, `calendars`, `sync` (stored token valid) and `calendars_refresh`,
  `sync_refresh` (stored token expired, so the token endpoint answers first).
"""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Protocol

import httpx2

from scribe.core.calendar_types import Platform, VendorProblem
from scribe.core.ports import AccountSecrets
from scribe.core.registry import BuiltinSource, Registration, VendorDeclaration
from scribe.providers.calendar.base import CalendarProvider
from tests.fakes.calendar_vendor import (
    FAKE_POSITION,
    FAKE_PROBLEMS,
    FAKE_VENDOR_TEXT,
    FakeCalendarProvider,
    fake_calendar_declaration,
    fake_calendar_transport,
)
from tests.providers.calendar.google_case import GoogleCase
from tests.providers.calendar.microsoft_case import MicrosoftCase

NOW = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)


class ContractCase(Protocol):
    id: str
    declaration: VendorDeclaration
    registration: Registration
    expected_scopes: tuple[str, ...]
    calendar_id: str
    position: str
    vendor_text: str
    keep_id: str
    odd_id: str
    join_platform: Platform
    expects_join_url: bool
    retry_after_header: bool
    """The recorded rate-limit answers carry a `Retry-After` header."""
    problems: Mapping[VendorProblem, frozenset[str]]

    def make(
        self,
        http: httpx2.Client,
        secrets: AccountSecrets,
        clock: Callable[[], datetime],
        sleep: Callable[[float], None],
        builtins: BuiltinSource | None = None,
    ) -> CalendarProvider: ...

    def transport(self, scenario: str) -> httpx2.BaseTransport: ...


ALL_METHODS = ("sign_in", "calendars", "sync", "calendars_refresh", "sync_refresh")


class FakeCase:
    id = "fake"
    declaration = fake_calendar_declaration()
    registration = Registration({"client_id": "client-1"})
    expected_scopes: tuple[str, ...] = ("read",)
    calendar_id = "cal-1"
    position = FAKE_POSITION
    vendor_text = FAKE_VENDOR_TEXT
    keep_id = "keep-1"
    odd_id = "odd-1"
    join_platform = Platform.TEAMS
    expects_join_url = True
    retry_after_header = True
    problems: Mapping[VendorProblem, frozenset[str]] = {
        problem: frozenset(ALL_METHODS) for problem in VendorProblem if problem in FAKE_PROBLEMS
    }

    def make(
        self,
        http: httpx2.Client,
        secrets: AccountSecrets,
        clock: Callable[[], datetime],
        sleep: Callable[[float], None],
        builtins: BuiltinSource | None = None,
    ) -> CalendarProvider:
        return FakeCalendarProvider(http, secrets, clock, sleep=sleep, builtins=builtins)

    def transport(self, scenario: str) -> httpx2.BaseTransport:
        return fake_calendar_transport(scenario)


CASES: list[ContractCase] = [FakeCase(), MicrosoftCase(), GoogleCase()]
