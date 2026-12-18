"""Fixtures for the meeting and rule tests."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from scribe.core.calendar_types import CalendarInfo
from scribe.storage.calendar import CalendarStore
from scribe.storage.database import Database
from tests.core.meeting_helpers import NOW, World
from tests.storage.helpers import opened


@pytest.fixture
def meeting_db(tmp_path: Path) -> Iterator[Database]:
    database = opened(tmp_path)
    yield database
    database.close()


@pytest.fixture
def mw(meeting_db: Database) -> World:
    store = CalendarStore(meeting_db)
    for account in ("a1", "a2"):
        store.add_account(
            account_id=account,
            vendor_id="microsoft",
            address=f"{account}@example.com",
            display_name=account,
            client_id="client",
            authority=None,
            registration_source="own",
            now=NOW,
        )
        store.replace_calendars(account, [CalendarInfo("cal", "Calendar", True)])
        store.set_watched(account, ["cal"])
    return World(store)
