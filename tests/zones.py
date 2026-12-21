"""Changing the process time zone in a test. Only POSIX can: Windows has no `time.tzset`."""

import time
from datetime import datetime, timedelta
from typing import Any

import pytest

_tzset: Any = getattr(time, "tzset", None)

CAN_SET_ZONE = _tzset is not None


def set_zone(monkeypatch: pytest.MonkeyPatch, zone: str) -> None:
    """Make `zone` the local zone for the test; skips where the platform cannot."""
    if _tzset is None:
        pytest.skip("the process time zone can only be changed on POSIX")
    monkeypatch.setenv("TZ", zone)
    _tzset()


def reapply_zone() -> None:
    """Re-read `TZ` after the environment was restored; does nothing on Windows."""
    if _tzset is not None:
        _tzset()


def require_utc_zone() -> None:
    """Skip a test that reads "today" from a local zone it cannot pin, unless that zone is UTC."""
    if _tzset is None and datetime.now().astimezone().utcoffset() != timedelta(0):
        pytest.skip("this test needs the local zone to be UTC, which only POSIX can pin")
