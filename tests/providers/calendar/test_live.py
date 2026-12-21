"""Live calendar tests: a real, sign-in-free sync per vendor, to notice when a vendor's answers
stop having the shape the recordings use. Marked `live`, so skipped by default.

Credentials come only from the environment variables named in `fixtures/README.md`. Nothing
here prints or logs a token, title, address or join link, and no assertion message holds one.
"""

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest

from scribe.core.calendar_types import (
    CalendarInfo,
    SourceEvent,
    SyncResult,
    WatchedCalendar,
    Window,
)
from tests.providers.calendar.live_support import (
    LiveCredentials,
    build_provider,
    credentials_from_env,
    describe_missing,
)

pytestmark = pytest.mark.live


@pytest.fixture(autouse=True)
def network_attempts() -> Iterator[list[object]]:
    """Replaces the calendar suite's no-network guard: these tests are the exception."""
    yield []


def _credentials(vendor: str) -> LiveCredentials:
    credentials = credentials_from_env(vendor, os.environ)
    if credentials is None:
        names = ", ".join(describe_missing(vendor, os.environ))
        pytest.skip(f"Live {vendor} test needs these environment variables: {names}")
    return credentials


def _problems(calendars: list[CalendarInfo], result: SyncResult) -> list[str]:
    """Codes of the shape problems found. Codes only, never a value."""
    problems: list[str] = []
    if not calendars:
        problems.append("no-calendars")
    for calendar in calendars:
        if not (
            isinstance(calendar, CalendarInfo) and calendar.id and isinstance(calendar.name, str)
        ):
            problems.append("calendar-shape")
    for event in result.events:
        if not isinstance(event, SourceEvent):
            problems.append("event-type")
            continue
        if not (event.event_id and event.dedupe_key):
            problems.append("event-id")
        if event.start.tzinfo is None or event.end.tzinfo is None:
            problems.append("event-naive-time")
        elif event.start > event.end:
            problems.append("event-ends-before-start")
        if not isinstance(event.title, str):
            problems.append("event-title-type")
    return problems


def verify_shapes(
    calendars: list[CalendarInfo], result: SyncResult, again: SyncResult | None, *, delta: bool
) -> None:
    """Assert the answers still have the shape the recordings use.

    pytest prints the repr of the objects behind a failed `assert`, and those hold titles,
    addresses and links. So nothing here asserts on an event, calendar or result: every check is
    reduced to a plain boolean or a list of codes first.
    """
    problems = _problems(calendars, result)
    shapes_ok = not problems
    assert shapes_ok, "shape problems: " + ", ".join(sorted(set(problems)))
    full = result.full
    assert full, "a read without a position must cover the whole window"
    if delta:
        has_position = bool(result.position)
        assert has_position, "the full read gave no position to continue from"
        assert again is not None
        incremental = not again.full
        assert incremental, "a fresh position was refused straight away"
        has_next = bool(again.position)
        assert has_next, "the incremental read gave no next position"


def _check_sync(vendor: str, *, delta: bool) -> None:
    credentials = _credentials(vendor)
    live = build_provider(credentials)
    now = datetime.now(UTC)
    window = Window(start=now, end=now + timedelta(days=14))

    calendars = live.provider.list_calendars(live.account)
    found = bool(calendars)
    assert found, "the account lists no calendars"
    chosen = next((c for c in calendars if c.is_primary), calendars[0])
    watched = WatchedCalendar(
        account_id=live.account.id,
        calendar_id=chosen.id,
        name="live",
        is_primary=chosen.is_primary,
        watched=True,
        position=None,
        position_kind=None,
        synced_through=None,
    )
    result = live.provider.sync(live.account, watched, None, window)
    again = None
    if delta and result.position:
        again = live.provider.sync(live.account, watched, result.position, window)
    verify_shapes(calendars, result, again, delta=delta)


def test_live_microsoft_sync() -> None:
    _check_sync("microsoft", delta=True)


def test_live_google_sync() -> None:
    _check_sync("google", delta=True)
