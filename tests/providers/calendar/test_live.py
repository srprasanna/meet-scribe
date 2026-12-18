"""Live calendar tests: a real, sign-in-free sync per vendor, to notice when a vendor's answers
stop having the shape the recordings use. Marked `live`, so skipped by default.

Credentials come only from the environment variables named in `fixtures/README.md`. Nothing
here prints or logs a token, title, address or join link, and no assertion message holds one.
"""

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest

from scribe.core.calendar_types import CalendarInfo, SourceEvent, WatchedCalendar, Window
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


def _check_sync(vendor: str, *, delta: bool) -> None:
    credentials = _credentials(vendor)
    live = build_provider(credentials)
    now = datetime.now(UTC)
    window = Window(start=now, end=now + timedelta(days=14))

    calendars = live.provider.list_calendars(live.account)
    assert calendars, "the account lists no calendars"
    assert all(isinstance(c, CalendarInfo) and c.id and isinstance(c.name, str) for c in calendars)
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

    assert result.full, "a read without a position must cover the whole window"
    for event in result.events:
        assert isinstance(event, SourceEvent), "an event did not parse to the core's event type"
        assert event.event_id and event.dedupe_key, "an event lost its id or dedupe key"
        assert event.start.tzinfo is not None and event.end.tzinfo is not None
        assert event.start <= event.end, "an event ends before it starts"
        assert isinstance(event.title, str)
    if delta:
        assert result.position, "the full read gave no position to continue from"
        again = live.provider.sync(live.account, watched, result.position, window)
        assert not again.full, "a fresh position was refused straight away"
        assert again.position, "the incremental read gave no next position"


def test_live_microsoft_sync() -> None:
    _check_sync("microsoft", delta=True)


def test_live_google_sync() -> None:
    _check_sync("google", delta=True)
