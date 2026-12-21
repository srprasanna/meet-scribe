"""A failing live assertion must not print what it found: pytest shows the repr of the objects
behind a failed `assert`, and those hold titles, attendees and join links."""

from datetime import UTC, datetime, timedelta

import pytest

from scribe.core.calendar_types import CalendarInfo, Platform, SourceEvent, SyncResult
from tests.providers.calendar.test_live import verify_shapes

SECRETS = (
    "SECRET TITLE",
    "secret.person@corp-real.test",
    "https://teams.microsoft.com/l/meetup-join/SECRETJOIN",
    "SECRET CALENDAR",
    "SECRET ICAL",
    "SECRET POSITION",
)
NOW = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)


def _event(*, end: datetime, start: datetime = NOW, event_id: str = "e1") -> SourceEvent:
    return SourceEvent(
        account_id="a",
        calendar_id="c",
        event_id=event_id,
        etag=None,
        ical_uid="SECRET ICAL",
        series_key=None,
        dedupe_key="SECRET ICAL",
        title="SECRET TITLE",
        start=start,
        end=end,
        organiser_name="SECRET TITLE",
        organiser_address="secret.person@corp-real.test",
        platform=Platform.TEAMS,
        join_url="https://teams.microsoft.com/l/meetup-join/SECRETJOIN",
    )


def _result(
    events: list[SourceEvent], *, full: bool = True, position: str | None = "SECRET POSITION"
) -> SyncResult:
    return SyncResult(events=events, removed_event_ids=[], position=position, full=full)


def _failure(calendars: list[CalendarInfo], result: SyncResult, again: SyncResult | None) -> str:
    with pytest.raises(AssertionError) as failed:
        verify_shapes(calendars, result, again, delta=True)
    return failed.exconly() + str(failed.getrepr(style="long"))


GOOD_CAL = [CalendarInfo(id="c", name="SECRET CALENDAR", is_primary=True)]


def test_the_good_case_passes() -> None:
    result = _result([_event(end=NOW + timedelta(hours=1))])
    verify_shapes(GOOD_CAL, result, _result([], full=False), delta=True)


def _cases() -> dict[str, tuple[list[CalendarInfo], SyncResult, SyncResult | None]]:
    ok = _event(end=NOW + timedelta(hours=1))
    fine_again = _result([], full=False)
    naive = NOW.replace(tzinfo=None)
    return {
        "backwards": (GOOD_CAL, _result([ok, _event(end=NOW - timedelta(hours=1))]), fine_again),
        "no-id": (
            GOOD_CAL,
            _result([_event(end=NOW + timedelta(hours=1), event_id="")]),
            fine_again,
        ),
        "naive": (GOOD_CAL, _result([_event(start=naive, end=naive)]), fine_again),
        "not-full": (GOOD_CAL, _result([ok], full=False), fine_again),
        "no-position": (GOOD_CAL, _result([ok], position=None), fine_again),
        "again-full": (GOOD_CAL, _result([ok]), _result([ok], full=True)),
        "again-no-position": (GOOD_CAL, _result([ok]), _result([ok], full=False, position=None)),
    }


@pytest.mark.parametrize("scenario", list(_cases()))
def test_a_failing_shape_check_prints_no_value(scenario: str) -> None:
    calendars, result, again = _cases()[scenario]
    shown = _failure(calendars, result, again)
    assert "AssertionError" in shown  # it did fail, and loudly enough to read
    for secret in SECRETS:
        assert secret not in shown


def test_a_failing_calendar_check_prints_no_value() -> None:
    bad = [CalendarInfo(id="", name="SECRET CALENDAR", is_primary=False)]
    shown = _failure(bad, _result([]), _result([], full=False))
    assert "SECRET CALENDAR" not in shown
    shown = _failure([], _result([]), _result([], full=False))
    assert "SECRET" not in shown
