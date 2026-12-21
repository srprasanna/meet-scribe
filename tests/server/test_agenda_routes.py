"""The agenda, meeting, rule and reminder-setting routes (design D8), over the real core services
and a real store, with a fake browser.

Every response is checked for the join URL and for the word `cleared` (a user's clear is stored
that way and never leaves the core), and every log record at INFO or above for the user's own
data: the URL, the organiser's address, a rule key and an account address.
"""

import logging
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from inspect import iscoroutinefunction
from pathlib import Path
from typing import Any, cast

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from scribe.core.calendar_types import CalendarInfo, MarkedBy
from scribe.core.meetings import MeetingService
from scribe.core.ports import ChangeArea
from scribe.core.reminder_settings import ReminderSettings
from scribe.core.rules import RuleService
from scribe.server.errors import CodedRoute
from scribe.server.routes import calendar
from scribe.server.services import Services
from scribe.storage.calendar import CalendarStore
from tests.core.meeting_helpers import (
    NOW,
    SECRET_ORGANISER,
    SECRET_TITLE,
    SECRET_URL,
    START,
    selects,
)
from tests.core.meeting_helpers import World as Meetings
from tests.fakes.openers import FakeUrlOpener
from tests.server.conftest import TOKEN, ClientWith
from tests.zones import CAN_SET_ZONE, reapply_zone, require_utc_zone, set_zone

SECRET_KEY = "SECRET-series-key-4c1d"
ADDRESS = "a1@example.com"
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
FOREVER = {"from": "2026-12-14T00:00:00+00:00", "to": "2026-12-20T00:00:00+00:00"}


@dataclass
class Agenda:
    client: TestClient
    services: Services
    store: CalendarStore
    meetings: Meetings

    @property
    def opener(self) -> FakeUrlOpener:
        return cast(FakeUrlOpener, self.services.url_opener)

    def put(self, key: str = "uid-1", **kwargs: Any) -> str:
        return self.meetings.put(key, **kwargs).id

    def agenda(self, **params: str) -> list[dict[str, Any]]:
        response = self.client.get("/calendar/agenda", params={**FOREVER, **params})
        assert response.status_code == 200, response.text
        return response.json()["items"]

    def rules(self) -> list[dict[str, Any]]:
        response = self.client.get("/calendar/rules")
        assert response.status_code == 200, response.text
        return response.json()["rules"]

    def stored(self, meeting_id: str) -> Any:
        meeting = self.store.get_meeting(meeting_id)
        assert meeting is not None
        return meeting


def _wire(services: Services) -> tuple[CalendarStore, Meetings]:
    store = CalendarStore(services.db)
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
    meetings = MeetingService(store, services.notifier, services.clock)
    services.meetings = meetings
    services.rules = RuleService(store, meetings, services.notifier, services.clock)
    services.reminder_settings = ReminderSettings(services.db, services.notifier)
    return store, Meetings(store)


@pytest.fixture
def a(
    client_with: ClientWith,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Agenda]:
    caplog.set_level(logging.DEBUG)
    if CAN_SET_ZONE:
        set_zone(monkeypatch, "UTC")
    client, services = client_with(tmp_path, clock=lambda: NOW)
    store, meetings = _wire(services)
    responses: list[httpx2.Response] = []
    client.event_hooks["response"] = [responses.append]
    yield Agenda(client, services, store, meetings)
    for response in responses:
        response.read()
        assert SECRET_URL not in response.text, response.text
        assert "cleared" not in response.text.lower(), response.text
    # In teardown `caplog.records` holds only teardown's records: read the test's own.
    records = [*caplog.get_records("setup"), *caplog.get_records("call")]
    shown = [
        record.getMessage()
        for record in records
        if record.levelno >= logging.INFO and record.name.startswith("scribe")
    ]
    for message in shown:
        for private in (SECRET_URL, SECRET_ORGANISER, SECRET_KEY, ADDRESS, "https://"):
            assert private not in message, message
    monkeypatch.undo()
    reapply_zone()


# --- Authorization and shape. ---

_NEW = ("/calendar/agenda", "/calendar/meetings/", "/calendar/rules", "/settings/reminders")


def _routes() -> list[APIRoute]:
    found = [*calendar.router.routes, *calendar.settings_router.routes]
    routes = [route for route in found if isinstance(route, APIRoute)]
    return [route for route in routes if route.path.startswith(_NEW)]


def _calls() -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []
    for route in _routes():
        path = route.path.replace("{meeting_id}", "m" * 32).replace("{rule_id}", "r" * 32)
        calls.extend((method, path) for method in route.methods or ())
    return calls


def test_the_new_routes_are_the_ones_expected() -> None:
    assert sorted(_calls()) == sorted(
        [
            ("GET", "/calendar/agenda"),
            ("PUT", "/calendar/meetings/" + "m" * 32 + "/mark"),
            ("PUT", "/calendar/meetings/" + "m" * 32 + "/skip"),
            ("POST", "/calendar/meetings/" + "m" * 32 + "/join"),
            ("POST", "/calendar/meetings/" + "m" * 32 + "/rules"),
            ("GET", "/calendar/rules"),
            ("POST", "/calendar/rules"),
            ("DELETE", "/calendar/rules/" + "r" * 32),
            ("GET", "/settings/reminders"),
            ("PUT", "/settings/reminders"),
        ]
    )


def test_the_new_routes_run_in_threads_and_answer_coded_errors() -> None:
    routes = _routes()
    assert len(routes) == 10
    assert not any(iscoroutinefunction(route.endpoint) for route in routes)
    assert all(isinstance(route, CodedRoute) for route in routes)


@pytest.mark.parametrize(("method", "path"), _calls())
def test_every_new_route_needs_the_token(a: Agenda, method: str, path: str) -> None:
    meeting = a.put(join_url=SECRET_URL)
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": f"Basic {TOKEN}"}):
        response = a.client.request(  # pyright: ignore
            method, path, headers={"Authorization": "", **headers}, json={"value": True}
        )
        assert response.status_code == 401
        assert response.json() == {"detail": "unauthorized"}
    assert a.opener.urls == [] and a.rules() == []
    assert a.stored(meeting).marked_for_recording is False


def test_without_the_services_the_routes_answer_services_unavailable(
    client_with: ClientWith, tmp_path: Path
) -> None:
    client, _ = client_with(tmp_path)
    calls = [
        ("get", "/calendar/agenda", None),
        ("put", "/calendar/meetings/x/mark", {"value": True}),
        ("put", "/calendar/meetings/x/skip", {"value": True}),
        ("post", "/calendar/meetings/x/join", None),
        ("post", "/calendar/meetings/x/rules", {"scope": "series", "action": "never"}),
        ("get", "/calendar/rules", None),
        ("post", "/calendar/rules", {"scope": "series", "key": "k", "action": "never"}),
        ("delete", "/calendar/rules/x", None),
        ("get", "/settings/reminders", None),
        ("put", "/settings/reminders", {"lead_minutes": 5}),
    ]
    for method, path, body in calls:
        response = client.request(method, path, json=body)  # pyright: ignore
        assert response.status_code == 503, (method, path)
        assert response.json()["code"] == "services_unavailable"


# --- The agenda. ---


def test_the_agenda_lists_meetings_by_start_then_id(a: Agenda) -> None:
    late = a.put("late", start=START + 2 * HOUR, title="Late")
    first = a.put("x", start=START, title="First")
    second = a.put("y", start=START, title="Second")
    a.put("outside", start=NOW + 10 * DAY)

    items = a.agenda()

    assert [item["id"] for item in items] == [*sorted([first, second]), late]
    assert [item["title"] for item in items][-1] == "Late"


def test_an_item_has_exactly_these_fields_and_never_the_url(a: Agenda) -> None:
    a.put("1", join_url=SECRET_URL, title=SECRET_TITLE)
    a.put("2", account="a2", start=START + HOUR)
    a.put("2", start=START + HOUR)

    with_link, without = a.agenda()

    assert set(with_link) == {
        "id",
        "title",
        "start",
        "end",
        "platform",
        "join_available",
        "account_addresses",
        "marked_for_recording",
        "skipped",
        "rule",
    }
    assert with_link["title"] == SECRET_TITLE
    assert with_link["join_available"] is True and with_link["platform"] == "teams"
    assert with_link["account_addresses"] == [ADDRESS]
    assert with_link["marked_for_recording"] is False and with_link["skipped"] is False
    assert with_link["rule"] is None
    assert datetime.fromisoformat(with_link["start"]) == START
    assert datetime.fromisoformat(with_link["end"]) == START + HOUR
    assert without["join_available"] is False and without["platform"] == "none"
    assert without["account_addresses"] == [ADDRESS, "a2@example.com"]
    assert SECRET_URL not in str(a.agenda())


def test_the_agenda_shows_marks_skips_and_rules(a: Agenda) -> None:
    meeting = a.put("1", series="series-1")
    assert (
        a.client.put(f"/calendar/meetings/{meeting}/mark", json={"value": True}).status_code == 204
    )
    assert (
        a.client.put(f"/calendar/meetings/{meeting}/skip", json={"value": True}).status_code == 204
    )
    response = a.client.post(
        "/calendar/rules", json={"scope": "series", "key": "series-1", "action": "never"}
    )
    assert response.status_code == 201

    (item,) = a.agenda()

    assert item["marked_for_recording"] is True and item["skipped"] is True
    assert item["rule"] == "never"


def test_the_range_is_overlap_and_a_meeting_in_progress_is_listed(a: Agenda) -> None:
    running = a.put("running", start=NOW - HOUR // 2)
    ended = a.put("ended", start=NOW - 3 * HOUR)
    a.put("later", start=NOW + 2 * DAY)

    items = a.agenda(**{"from": NOW.isoformat(), "to": (NOW + DAY).isoformat()})

    assert [item["id"] for item in items] == [running]
    assert ended not in [item["id"] for item in items]


def test_the_default_window_is_today_to_14_days(a: Agenda) -> None:
    require_utc_zone()
    earlier = a.put("earlier", start=NOW.replace(hour=1), title="Earlier today")
    a.put("yesterday", start=NOW - DAY)
    inside = a.put("inside", start=NOW + 13 * DAY)
    a.put("beyond", start=NOW + 15 * DAY)

    response = a.client.get("/calendar/agenda")

    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == [earlier, inside]


def test_the_default_window_follows_the_users_day(
    a: Agenda, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_zone(monkeypatch, "Asia/Kolkata")  # 17:30 on the 14th when it is 12:00 UTC
    early = a.put("early", start=NOW.replace(hour=0))  # 05:30 on the 14th there
    a.put("before", start=NOW - DAY)  # the 13th there

    response = a.client.get("/calendar/agenda")

    assert [item["id"] for item in response.json()["items"]] == [early]


def test_only_from_or_only_to_keeps_the_other_default(a: Agenda) -> None:
    near = a.put("near", start=NOW + DAY)
    a.put("far", start=NOW + 12 * DAY)

    only_to = a.client.get("/calendar/agenda", params={"to": (NOW + 3 * DAY).isoformat()})
    only_from = a.client.get("/calendar/agenda", params={"from": (NOW + 5 * DAY).isoformat()})

    assert [i["id"] for i in only_to.json()["items"]] == [near]
    assert len(only_from.json()["items"]) == 1 and only_from.json()["items"][0]["id"] != near


def test_a_range_of_31_days_is_allowed_and_more_is_not(a: Agenda) -> None:
    start = NOW
    ok = a.client.get(
        "/calendar/agenda", params={"from": start.isoformat(), "to": (start + 31 * DAY).isoformat()}
    )
    too_long = a.client.get(
        "/calendar/agenda",
        params={
            "from": start.isoformat(),
            "to": (start + 31 * DAY + timedelta(seconds=1)).isoformat(),
        },
    )

    assert ok.status_code == 200
    assert too_long.status_code == 422
    assert too_long.json()["code"] == "invalid_range"
    assert too_long.json()["detail"]


@pytest.mark.parametrize("delta", [timedelta(0), -HOUR])
def test_a_range_that_does_not_move_forward_is_refused(a: Agenda, delta: timedelta) -> None:
    response = a.client.get(
        "/calendar/agenda", params={"from": NOW.isoformat(), "to": (NOW + delta).isoformat()}
    )

    assert response.status_code == 422
    assert response.json()["code"] == "invalid_range"


@pytest.mark.parametrize(
    "params",
    [
        {"from": "2026-12-14T00:00:00", "to": "2026-12-15T00:00:00+00:00"},
        {"from": "2026-12-14T00:00:00+00:00", "to": "2026-12-15T00:00:00"},
        {"from": "2026-12-14"},
        {"from": "tomorrow"},
        {"to": ""},
    ],
)
def test_a_naive_or_malformed_time_is_refused(a: Agenda, params: dict[str, str]) -> None:
    response = a.client.get("/calendar/agenda", params=params)

    assert response.status_code == 422
    assert "detail" in response.json()


def test_times_with_other_offsets_are_instants(a: Agenda) -> None:
    meeting = a.put("1", start=START)

    items = a.agenda(
        **{"from": "2026-12-14T16:00:00+05:00", "to": "2026-12-14T23:00:00+05:00"}  # 11:00-18:00Z
    )

    assert [item["id"] for item in items] == [meeting]


@pytest.mark.parametrize(
    "params",
    [
        {"from": "0001-01-01T00:00:00+14:00", "to": "0001-01-05T00:00:00+14:00"},
        {"from": "9999-12-31T23:00:00-12:00", "to": "9999-12-31T23:30:00-12:00"},
        {"from": "9999-12-31T00:00:00Z"},
        {"to": "0001-01-01T00:00:00+14:00"},
        {"to": "9999-12-31T23:59:59-12:00"},
        {"from": "0001-01-02T00:00:00+14:00"},
        {"from": "9998-12-30T00:00:00-12:00", "to": "9999-01-02T00:00:00-12:00"},
        {"from": "1969-12-31T00:00:00Z", "to": "1970-01-02T00:00:00Z"},
        {"from": "8999-12-31T23:00:00Z", "to": "9000-01-01T01:00:00Z"},
    ],
)
def test_an_absurd_range_is_invalid_range_not_a_crash(a: Agenda, params: dict[str, str]) -> None:
    response = a.client.get("/calendar/agenda", params=params)

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "invalid_range" and body["detail"]


def test_the_edges_of_the_allowed_instants_work(a: Agenda) -> None:
    ok = a.client.get(
        "/calendar/agenda",
        params={"from": "1970-01-01T00:00:00Z", "to": "1970-01-02T00:00:00Z"},
    )
    late = a.client.get("/calendar/agenda", params={"from": "8999-12-01T00:00:00Z"})

    assert ok.status_code == 200 and late.status_code == 200


@pytest.mark.parametrize(
    ("zone", "clock", "included", "left_out"),
    [
        # 01:30 on the 15th there: today began at 18:30Z on the 14th.
        (
            "Asia/Kolkata",
            "2026-12-14T20:00:00+00:00",
            "2026-12-14T19:00:00+00:00",
            "2026-12-14T12:00:00+00:00",
        ),
        # 19:00 on the 13th there: today began at 08:00Z on the 13th.
        (
            "America/Los_Angeles",
            "2026-12-14T03:00:00+00:00",
            "2026-12-13T10:00:00+00:00",
            "2026-12-13T05:00:00+00:00",
        ),
    ],
)
def test_the_default_window_starts_at_the_users_local_midnight(
    a: Agenda,
    monkeypatch: pytest.MonkeyPatch,
    zone: str,
    clock: str,
    included: str,
    left_out: str,
) -> None:
    set_zone(monkeypatch, zone)
    a.services.clock = lambda: datetime.fromisoformat(clock)
    wanted = a.put("in", start=datetime.fromisoformat(included))
    a.put("out", start=datetime.fromisoformat(left_out))

    items = a.client.get("/calendar/agenda").json()["items"]

    assert [item["id"] for item in items] == [wanted]


def test_a_link_of_blanks_is_not_a_link_to_join(a: Agenda) -> None:
    a.put("1", join_url="   ")

    (item,) = a.agenda()

    assert item["join_available"] is False


def test_a_clear_of_a_rule_mark_through_the_api_stays_cleared(a: Agenda) -> None:
    meeting = a.put("1", series="series-1")
    rule = {"scope": "series", "key": "series-1", "action": "auto_record"}
    a.client.post("/calendar/rules", json=rule)
    assert a.agenda()[0]["marked_for_recording"] is True

    assert (
        a.client.put(f"/calendar/meetings/{meeting}/mark", json={"value": False}).status_code == 204
    )
    assert a.agenda()[0]["marked_for_recording"] is False

    a.client.post("/calendar/rules", json=rule)  # saved again
    assert a.agenda()[0]["marked_for_recording"] is False
    a.meetings.put("1", series="series-1", title="Renamed")  # a sync refreshes it
    cast(RuleService, a.services.rules).apply_auto_record([meeting])
    assert a.agenda()[0]["marked_for_recording"] is False


# --- Mark and skip. ---


@pytest.mark.parametrize("action", ["mark", "skip"])
def test_mark_and_skip_set_and_clear(a: Agenda, action: str) -> None:
    meeting = a.put()
    field = "marked_for_recording" if action == "mark" else "skipped"

    assert (
        a.client.put(f"/calendar/meetings/{meeting}/{action}", json={"value": True}).status_code
        == 204
    )
    assert a.agenda()[0][field] is True
    assert (
        a.client.put(f"/calendar/meetings/{meeting}/{action}", json={"value": False}).status_code
        == 204
    )
    assert a.agenda()[0][field] is False


def test_a_mark_is_the_users_and_nothing_else_happens(a: Agenda) -> None:
    meeting = a.put(join_url=SECRET_URL)

    a.client.put(f"/calendar/meetings/{meeting}/mark", json={"value": True})

    assert a.stored(meeting).marked_by is MarkedBy.USER
    assert a.opener.urls == []
    assert a.rules() == []


@pytest.mark.parametrize("action", ["mark", "skip"])
def test_an_unknown_meeting_is_404(a: Agenda, action: str) -> None:
    response = a.client.put(f"/calendar/meetings/nope/{action}", json={"value": True})

    assert response.status_code == 404
    body = response.json()
    assert body["code"] == "unknown_meeting" and body["detail"] and body["missing"] == []


@pytest.mark.parametrize("action", ["mark", "skip"])
@pytest.mark.parametrize("body", [{}, {"value": "yes"}, {"value": 1}, {"value": None}, [], "x"])
def test_a_value_that_is_not_a_boolean_is_refused(a: Agenda, action: str, body: object) -> None:
    meeting = a.put()

    response = a.client.put(f"/calendar/meetings/{meeting}/{action}", json=body)

    assert response.status_code == 422
    assert a.stored(meeting).marked_for_recording is False and a.stored(meeting).skipped is False


def test_clearing_a_mark_that_is_not_there_changes_nothing(a: Agenda) -> None:
    meeting = a.put()
    before = a.stored(meeting)

    response = a.client.put(f"/calendar/meetings/{meeting}/mark", json={"value": False})

    assert response.status_code == 204
    assert a.stored(meeting) == before
    assert a.stored(meeting).marked_by is not MarkedBy.CLEARED
    # So an auto-record rule made afterwards still marks it: no clear was recorded.
    a.client.post(
        "/calendar/rules",
        json={"scope": "organiser", "key": "org@example.com", "action": "auto_record"},
    )
    assert a.stored(meeting).marked_for_recording is True


def test_clearing_a_mark_that_is_there_blocks_auto_record_and_is_not_exposed(a: Agenda) -> None:
    meeting = a.put()
    a.client.put(f"/calendar/meetings/{meeting}/mark", json={"value": True})
    a.client.put(f"/calendar/meetings/{meeting}/mark", json={"value": False})

    a.client.post(
        "/calendar/rules",
        json={"scope": "organiser", "key": "org@example.com", "action": "auto_record"},
    )

    assert a.stored(meeting).marked_by is MarkedBy.CLEARED
    assert a.stored(meeting).marked_for_recording is False
    (item,) = a.agenda()
    assert item["marked_for_recording"] is False
    assert "marked_by" not in item


def test_a_cancelled_meeting_is_gone_with_its_mark(a: Agenda) -> None:
    meeting = a.put("1")
    a.client.put(f"/calendar/meetings/{meeting}/mark", json={"value": True})

    a.store.apply_events("a1", "cal", [], ["a1-1"], replace_all=False, now=NOW)

    assert a.agenda() == []
    assert (
        a.client.put(f"/calendar/meetings/{meeting}/mark", json={"value": True}).status_code == 404
    )


# --- Join. ---


def test_join_opens_the_stored_link_and_answers_nothing(a: Agenda) -> None:
    meeting = a.put(join_url=SECRET_URL)

    response = a.client.post(f"/calendar/meetings/{meeting}/join")

    assert response.status_code == 204 and response.content == b""
    assert a.opener.urls == [SECRET_URL]
    assert a.stored(meeting).marked_for_recording is False  # joining does not mark


def test_join_reads_the_link_when_it_is_called(a: Agenda) -> None:
    meeting = a.put(join_url=SECRET_URL)
    moved = SECRET_URL + "-moved"
    a.meetings.put("uid-1", start=START, join_url=moved)

    assert a.client.post(f"/calendar/meetings/{meeting}/join").status_code == 204

    assert a.opener.urls == [moved]


def test_join_takes_no_address_from_the_request(a: Agenda) -> None:
    meeting = a.put(join_url=SECRET_URL)

    a.client.post(
        f"/calendar/meetings/{meeting}/join?url=https://evil.example/",
        json={"url": "https://evil.example/"},
    )

    assert a.opener.urls == [SECRET_URL]


def test_join_without_a_link_is_404_no_join_url(a: Agenda) -> None:
    meeting = a.put()

    response = a.client.post(f"/calendar/meetings/{meeting}/join")

    assert response.status_code == 404
    body = response.json()
    assert body["code"] == "no_join_url" and body["detail"] and body["missing"] == []
    assert a.opener.urls == []


def test_join_of_an_unknown_meeting_is_404_unknown_meeting(a: Agenda) -> None:
    response = a.client.post("/calendar/meetings/nope/join")

    assert response.status_code == 404
    assert response.json()["code"] == "unknown_meeting"


@pytest.mark.parametrize(
    "error",
    [OSError(f"cannot start xdg-open {SECRET_URL}"), ValueError(SECRET_URL)],
    ids=["os", "value"],
)
def test_join_that_does_not_open_answers_open_failed_without_the_link(
    a: Agenda, error: Exception
) -> None:
    meeting = a.put(join_url=SECRET_URL)
    a.opener.error = error

    response = a.client.post(f"/calendar/meetings/{meeting}/join")

    assert response.status_code == 503
    body = response.json()
    assert body["code"] == "open_failed" and body["detail"] and body["missing"] == []
    assert "http" not in response.text and "xdg-open" not in response.text
    assert a.stored(meeting).marked_for_recording is False


# --- Rules. ---


def test_rules_are_created_listed_and_deleted(a: Agenda) -> None:
    assert a.rules() == []

    created = a.client.post(
        "/calendar/rules", json={"scope": "series", "key": "series-1", "action": "never"}
    )

    assert created.status_code == 201
    rule = created.json()
    assert set(rule) == {"id", "scope", "key", "action", "created_at", "label"}
    assert rule["label"] is None  # no meeting of the series is stored
    assert isinstance(rule["id"], str) and rule["id"]
    assert (rule["scope"], rule["key"], rule["action"]) == ("series", "series-1", "never")
    assert datetime.fromisoformat(rule["created_at"]) == NOW
    assert a.rules() == [rule]

    assert a.client.delete(f"/calendar/rules/{rule['id']}").status_code == 204
    assert a.rules() == []


def test_a_second_rule_for_the_same_series_replaces_the_first(a: Agenda) -> None:
    body = {"scope": "series", "key": "series-1"}
    a.client.post("/calendar/rules", json={**body, "action": "never"})
    second = a.client.post("/calendar/rules", json={**body, "action": "always"})

    assert second.status_code == 201
    assert [rule["action"] for rule in a.rules()] == ["always"]
    assert a.rules()[0]["id"] == second.json()["id"]


def test_an_organiser_rule_is_kept_in_lower_case(a: Agenda) -> None:
    response = a.client.post(
        "/calendar/rules",
        json={"scope": "organiser", "key": "  Org@Example.COM ", "action": "always"},
    )

    assert response.status_code == 201
    assert response.json()["key"] == "org@example.com"


def test_deleting_an_unknown_or_deleted_rule_is_404(a: Agenda) -> None:
    rule = a.client.post(
        "/calendar/rules", json={"scope": "series", "key": "k", "action": "never"}
    ).json()["id"]
    a.client.delete(f"/calendar/rules/{rule}")

    for rule_id in (rule, "nope"):
        response = a.client.delete(f"/calendar/rules/{rule_id}")
        assert response.status_code == 404
        body = response.json()
        assert body["code"] == "unknown_rule" and body["detail"] and body["missing"] == []


@pytest.mark.parametrize(
    "key",
    [
        "",
        "   ",
        "x" * 513,
        "line\nbreak",
        "tab\there",
        "nul\x00",
        "bidi\u202eoverride",
        "bidi\u2066isolate",
        "zero\u200bwidth",
        "bom\ufeff",
        "sep\u2028line",
    ],
)
@pytest.mark.parametrize("scope", ["series", "organiser"])
def test_a_key_that_is_empty_too_long_or_hidden_is_refused(a: Agenda, scope: str, key: str) -> None:
    response = a.client.post(
        "/calendar/rules", json={"scope": scope, "key": key, "action": "never"}
    )

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "invalid_rule" and body["detail"]
    assert key.strip() not in body["detail"] or not key.strip()
    assert a.rules() == []


def test_a_key_of_512_characters_is_allowed(a: Agenda) -> None:
    response = a.client.post(
        "/calendar/rules", json={"scope": "series", "key": "k" * 512, "action": "never"}
    )

    assert response.status_code == 201


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"scope": "series", "key": "k"},
        {"scope": "everyone", "key": "k", "action": "never"},
        {"scope": "series", "key": "k", "action": "record"},
        {"scope": "series", "key": 5, "action": "never"},
        {"scope": "series", "key": None, "action": "never"},
        [],
    ],
)
def test_a_malformed_rule_is_refused(a: Agenda, body: object) -> None:
    response = a.client.post("/calendar/rules", json=body)

    assert response.status_code == 422
    assert a.rules() == []


def test_a_mark_never_makes_a_rule(a: Agenda) -> None:
    meeting = a.put(series="series-1")

    a.client.put(f"/calendar/meetings/{meeting}/mark", json={"value": True})
    a.client.put(f"/calendar/meetings/{meeting}/skip", json={"value": True})
    a.client.post(f"/calendar/meetings/{meeting}/join")

    assert a.rules() == []


def test_an_auto_record_rule_marks_upcoming_meetings_and_its_removal_clears_only_its_marks(
    a: Agenda,
) -> None:
    by_rule = a.put("1", series="series-1")
    by_user = a.put("2", series="series-1", start=START + 2 * HOUR)
    a.client.put(f"/calendar/meetings/{by_user}/mark", json={"value": True})

    rule = a.client.post(
        "/calendar/rules", json={"scope": "series", "key": "series-1", "action": "auto_record"}
    ).json()

    assert [i["marked_for_recording"] for i in a.agenda()] == [True, True]
    assert [i["rule"] for i in a.agenda()] == ["auto_record", "auto_record"]
    assert a.stored(by_rule).marked_by is MarkedBy.RULE

    a.client.delete(f"/calendar/rules/{rule['id']}")

    assert [i["marked_for_recording"] for i in a.agenda()] == [False, True]
    assert a.stored(by_user).marked_by is MarkedBy.USER


def test_a_rule_key_is_never_logged(a: Agenda, caplog: pytest.LogCaptureFixture) -> None:
    a.put(series=SECRET_KEY)
    rule = a.client.post(
        "/calendar/rules", json={"scope": "series", "key": SECRET_KEY, "action": "auto_record"}
    ).json()
    a.client.delete(f"/calendar/rules/{rule['id']}")

    assert SECRET_KEY not in caplog.text


# --- Rules made from a meeting (Task 38b): the server resolves the key. ---


NO_KEY_DETAIL = "This meeting has no series or organiser address to make a rule from."


def _from_meeting(a: Agenda, meeting_id: str, **body: Any) -> httpx2.Response:
    return a.client.post(
        f"/calendar/meetings/{meeting_id}/rules",
        json={"scope": "series", "action": "never", **body},
    )


def test_a_series_rule_is_made_from_a_meeting(a: Agenda) -> None:
    meeting = a.put(series="series-1", title="Standup")

    response = _from_meeting(a, meeting, scope="series", action="always")

    assert response.status_code == 201
    rule = response.json()
    assert set(rule) == {"id", "scope", "key", "action", "created_at", "label"}
    assert (rule["scope"], rule["key"], rule["action"]) == ("series", "series-1", "always")
    assert rule["label"] == "Standup"
    assert datetime.fromisoformat(rule["created_at"]) == NOW
    assert a.rules() == [rule]


def test_an_organiser_rule_is_made_from_a_meeting_with_the_address_as_its_label(
    a: Agenda,
) -> None:
    meeting = a.put(organiser="Boss@Example.COM", title="Standup")

    response = _from_meeting(a, meeting, scope="organiser", action="never")

    assert response.status_code == 201
    rule = response.json()
    assert (rule["scope"], rule["key"], rule["label"]) == (
        "organiser",
        "boss@example.com",
        "boss@example.com",
    )
    assert a.rules() == [rule]


def test_a_series_rules_label_is_the_latest_titled_meeting_of_the_series(a: Agenda) -> None:
    first = a.put("a", series="s", title="Old name")
    a.put("b", series="s", title="New name", start=START + DAY)

    rule = _from_meeting(a, first, scope="series").json()

    assert rule["label"] == "New name"
    assert [r["label"] for r in a.rules()] == ["New name"]


def test_the_label_of_each_listed_rule_is_its_own(a: Agenda) -> None:
    one = a.put("a", series="s1", title="One", organiser="one@example.com")
    two = a.put("b", series="s2", title="Two", organiser="two@example.com")
    _from_meeting(a, one, scope="series")
    _from_meeting(a, two, scope="organiser")
    a.client.post("/calendar/rules", json={"scope": "series", "key": "gone", "action": "never"})

    # Rules made in the same instant are ordered by id: compare without the order.
    assert {r["key"]: r["label"] for r in a.rules()} == {
        "s1": "One",
        "two@example.com": "two@example.com",
        "gone": None,
    }


def test_listing_rules_labels_them_all_in_one_query(a: Agenda) -> None:
    for n in range(20):
        meeting = a.put(f"k{n}", series=f"s{n}", title=f"Title {n}")
        _from_meeting(a, meeting, scope="series")

    with selects(a.store) as seen:
        listed = a.rules()

    assert len(listed) == 20 and all(r["label"] for r in listed)
    assert len(seen) == 2, seen  # the rules, and one query for every title


def test_the_rule_made_by_key_answers_with_its_label_too(a: Agenda) -> None:
    a.put(series="series-1", title="Standup")

    response = a.client.post(
        "/calendar/rules", json={"scope": "series", "key": "series-1", "action": "never"}
    )

    assert response.json()["label"] == "Standup"


def test_a_second_rule_from_the_meeting_replaces_the_first(a: Agenda) -> None:
    meeting = a.put(series="s")
    _from_meeting(a, meeting, action="never")

    second = _from_meeting(a, meeting, action="always")

    assert second.status_code == 201
    assert [(r["id"], r["action"]) for r in a.rules()] == [(second.json()["id"], "always")]


def test_a_rule_from_a_meeting_shows_on_the_agenda_and_deleting_it_removes_it(a: Agenda) -> None:
    meeting = a.put(series="s")

    rule = _from_meeting(a, meeting, action="never").json()

    assert [item["rule"] for item in a.agenda()] == ["never"]
    assert a.client.delete(f"/calendar/rules/{rule['id']}").status_code == 204
    assert a.agenda()[0]["rule"] is None and a.rules() == []


def test_auto_record_from_a_meeting_marks_it(a: Agenda) -> None:
    meeting = a.put(series="s")

    _from_meeting(a, meeting, action="auto_record")

    assert a.stored(meeting).marked_by is MarkedBy.RULE


def test_a_skipped_or_ended_meeting_can_make_a_rule(a: Agenda) -> None:
    skipped = a.put("a", series="s1")
    ended = a.put("b", series="s2", start=NOW - 3 * DAY)
    a.client.put(f"/calendar/meetings/{skipped}/skip", json={"value": True})

    assert _from_meeting(a, skipped).status_code == 201
    assert _from_meeting(a, ended).status_code == 201
    assert a.stored(skipped).skipped is True


def test_a_rule_from_an_unknown_meeting_is_the_same_404_as_the_other_meeting_routes(
    a: Agenda,
) -> None:
    others = [
        a.client.put("/calendar/meetings/nope/mark", json={"value": True}),
        a.client.put("/calendar/meetings/nope/skip", json={"value": True}),
    ]

    response = _from_meeting(a, "nope")

    assert response.status_code == 404
    assert response.json() == others[0].json() == others[1].json()
    assert response.json()["code"] == "unknown_meeting" and response.json()["missing"] == []
    assert a.rules() == []


@pytest.mark.parametrize(
    ("scope", "put"),
    [
        ("series", {"series": None}),
        ("series", {"series": "  "}),
        ("organiser", {"organiser": None}),
        ("organiser", {"organiser": "  "}),
    ],
)
def test_a_meeting_without_the_key_answers_no_rule_key(
    a: Agenda, scope: str, put: dict[str, Any]
) -> None:
    meeting = a.put(title=SECRET_TITLE, **{"series": "s", "organiser": SECRET_ORGANISER, **put})

    response = _from_meeting(a, meeting, scope=scope)

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "no_rule_key" and body["missing"] == []
    assert body["detail"] == NO_KEY_DETAIL
    assert SECRET_TITLE not in response.text and SECRET_ORGANISER not in response.text
    assert a.rules() == []


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"scope": "series"},
        {"action": "never"},
        {"scope": "everyone", "action": "never"},
        {"scope": "series", "action": "record"},
        {"scope": None, "action": "never"},
        {"scope": "series", "action": 5},
        [],
    ],
)
def test_a_malformed_rule_from_a_meeting_is_refused(a: Agenda, body: object) -> None:
    meeting = a.put(series="s")

    response = a.client.post(f"/calendar/meetings/{meeting}/rules", json=body)

    assert response.status_code == 422
    assert a.rules() == []


def test_a_key_in_the_body_is_ignored(a: Agenda) -> None:
    meeting = a.put(series="s")

    response = _from_meeting(a, meeting, key="other-key")

    assert response.status_code == 201
    assert [r["key"] for r in a.rules()] == ["s"]


def test_what_a_rule_from_a_meeting_does_is_never_logged(
    a: Agenda, caplog: pytest.LogCaptureFixture
) -> None:
    meeting = a.put(series=SECRET_KEY, title=SECRET_TITLE, organiser=SECRET_ORGANISER)
    bare = a.put("bare", series=None, organiser=None, title=SECRET_TITLE)

    for scope in ("series", "organiser"):
        rule = _from_meeting(a, meeting, scope=scope, action="auto_record").json()
        _from_meeting(a, bare, scope=scope)
        a.client.delete(f"/calendar/rules/{rule['id']}")
    _from_meeting(a, "nope")
    a.rules()

    for private in (SECRET_KEY, SECRET_TITLE, SECRET_ORGANISER):
        assert private not in caplog.text


# --- The reminder lead time. ---


def test_the_lead_time_is_2_until_changed(a: Agenda) -> None:
    response = a.client.get("/settings/reminders")

    assert response.status_code == 200
    assert response.json() == {"lead_minutes": 2}


@pytest.mark.parametrize("minutes", [0, 1, 10, 59, 60])
def test_the_lead_time_is_saved(a: Agenda, minutes: int) -> None:
    response = a.client.put("/settings/reminders", json={"lead_minutes": minutes})

    assert response.status_code == 200
    assert response.json() == {"lead_minutes": minutes}
    assert a.client.get("/settings/reminders").json() == {"lead_minutes": minutes}
    assert a.services.db.get("reminders.lead_minutes") == minutes


@pytest.mark.parametrize("minutes", [-1, 61, 1000, 2**40])
def test_a_lead_time_out_of_range_is_refused_and_the_old_one_kept(a: Agenda, minutes: int) -> None:
    a.client.put("/settings/reminders", json={"lead_minutes": 7})

    response = a.client.put("/settings/reminders", json={"lead_minutes": minutes})

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "invalid_lead_time" and body["detail"] and body["missing"] == []
    assert a.client.get("/settings/reminders").json() == {"lead_minutes": 7}


@pytest.mark.parametrize(
    "body",
    [
        {"lead_minutes": True},
        {"lead_minutes": False},
        {"lead_minutes": 5.5},
        {"lead_minutes": 5.0},
        {"lead_minutes": "5"},
        {"lead_minutes": None},
        {"lead_minutes": [5]},
        {},
        [],
        5,
    ],
)
def test_a_lead_time_that_is_not_a_whole_number_is_refused(a: Agenda, body: object) -> None:
    a.client.put("/settings/reminders", json={"lead_minutes": 7})

    response = a.client.put("/settings/reminders", json=body)

    assert response.status_code == 422
    assert a.client.get("/settings/reminders").json() == {"lead_minutes": 7}


def test_changing_the_lead_time_tells_the_app(a: Agenda) -> None:
    seen: list[ChangeArea] = []

    class Seen:
        def notify(self, area: ChangeArea) -> None:
            seen.append(area)

    a.services.reminder_settings = ReminderSettings(a.services.db, Seen())

    a.client.put("/settings/reminders", json={"lead_minutes": 9})
    a.client.put("/settings/reminders", json={"lead_minutes": 99})

    assert seen == ["reminders"]


# --- The schema. ---


def _schema(a: Agenda) -> dict[str, Any]:
    return cast(FastAPI, a.client.app).openapi()


def _refs(node: object) -> set[str]:
    if isinstance(node, dict):
        items = cast(dict[str, Any], node)
        found = {items["$ref"].rsplit("/", 1)[-1]} if "$ref" in items else set()
        return found.union(*(_refs(value) for value in items.values()))
    if isinstance(node, list):
        return set().union(*(_refs(value) for value in cast(list[object], node)))
    return set()


def _responses(a: Agenda) -> dict[str, Any]:
    """The responses of the new routes, with every schema they reach spelled out."""
    spec = _schema(a)
    schemas: dict[str, Any] = spec["components"]["schemas"]
    out: dict[str, Any] = {}
    for path, methods in spec["paths"].items():
        if not path.startswith(_NEW):
            continue
        for method, operation in methods.items():
            reached = _refs(operation["responses"])
            pending = set(reached)
            while pending:
                name = pending.pop()
                new = _refs(schemas[name]) - reached
                reached |= new
                pending |= new
            out[f"{method} {path}"] = {
                "responses": operation["responses"],
                "schemas": {name: schemas[name] for name in sorted(reached)},
            }
    return out


def test_no_sensitive_fields(a: Agenda) -> None:
    responses = _responses(a)
    assert len(responses) == 10
    for route, found in responses.items():
        text = str(found).lower()
        for word in ("token", "join_url", "secret"):
            assert word not in text, (route, word)
        assert "cleared" not in text and "marked_by" not in text, route


def test_ids_are_opaque_strings(a: Agenda) -> None:
    schemas: dict[str, Any] = _schema(a)["components"]["schemas"]
    for name in ("AgendaItemInfo", "RuleInfo"):
        assert schemas[name]["properties"]["id"] == {"type": "string", "title": "Id"}


def test_the_rule_label_is_optional_text_and_the_meeting_rule_body_has_no_key(a: Agenda) -> None:
    schemas: dict[str, Any] = _schema(a)["components"]["schemas"]
    label = schemas["RuleInfo"]["properties"]["label"]
    assert sorted(option["type"] for option in label["anyOf"]) == ["null", "string"]
    assert "label" in schemas["RuleInfo"]["required"]
    assert set(schemas["MeetingRuleCreate"]["properties"]) == {"scope", "action"}


def test_the_agenda_item_says_whether_there_is_a_link_and_nothing_more(a: Agenda) -> None:
    item = _schema(a)["components"]["schemas"]["AgendaItemInfo"]["properties"]
    assert item["join_available"]["type"] == "boolean"
    assert not any("url" in name for name in item)


def test_the_schema_has_no_unused_validation_model(a: Agenda) -> None:
    schemas: dict[str, Any] = _schema(a)["components"]["schemas"]
    assert "ValidationIssue" not in schemas
    assert set(schemas["HTTPValidationError"]["properties"]) == {"detail"}


def test_a_422_can_be_a_coded_error_or_a_malformed_request(a: Agenda) -> None:
    paths: dict[str, Any] = _schema(a)["paths"]
    for path, method in (
        ("/calendar/agenda", "get"),
        ("/calendar/rules", "post"),
        ("/calendar/meetings/{meeting_id}/rules", "post"),
        ("/settings/reminders", "put"),
    ):
        schema = paths[path][method]["responses"]["422"]["content"]["application/json"]["schema"]
        assert sorted(_refs(schema)) == ["ApiError", "HTTPValidationError"], path
