"""The Google contract case: Calendar API answers served from hand-built recordings.

`recordings/google/*.json` follow Google's documented response shapes with synthetic data only
(Task 13 replaces them with true recordings). Each file is `{"status", "headers", "body"}`.
"""

import json
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx2

from scribe.core.calendar_types import Platform, VendorProblem
from scribe.core.ports import AccountSecrets
from scribe.core.registry import BuiltinSource, Registration
from scribe.providers.calendar.base import CalendarProvider
from scribe.providers.calendar.google import GOOGLE, GoogleCalendar

RECORDINGS = Path(__file__).parent / "recordings" / "google"
CALENDAR_ID = "person@example.com"
VENDOR_TEXT = "google-vendor-text-that-must-not-surface"
# The sync token the recorded first read ends with; the stored position is the token itself.
POSITION = "synthetic-sync-1"

_TOKEN_METHODS = frozenset({"sign_in", "calendars_refresh", "sync_refresh"})
_ALL_METHODS = frozenset({"sign_in", "calendars", "sync", "calendars_refresh", "sync_refresh"})


def recording(name: str) -> dict[str, Any]:
    return json.loads((RECORDINGS / f"{name}.json").read_text())


def reply(name: str) -> httpx2.Response:
    rec = recording(name)
    return httpx2.Response(rec["status"], json=rec["body"], headers=rec["headers"])


class GoogleCase:
    id = "google"
    declaration = GOOGLE
    registration = Registration(
        {"client_id": "synthetic-client-id.example.invalid", "client_secret": "synthetic-secret-1"}
    )
    expected_scopes: tuple[str, ...] = (
        "https://www.googleapis.com/auth/calendar.readonly",
        "openid",
        "email",
    )
    calendar_id = CALENDAR_ID
    position = POSITION
    vendor_text = VENDOR_TEXT
    keep_id = "keepevent1"
    odd_id = "oddevent1"
    join_platform = Platform.MEET
    expects_join_url = True
    retry_after_header = False
    problems: Mapping[VendorProblem, frozenset[str]] = {
        VendorProblem.ACCESS_REVOKED: _TOKEN_METHODS,
        VendorProblem.RATE_LIMITED: _ALL_METHODS,
        VendorProblem.UNREACHABLE: _ALL_METHODS,
        VendorProblem.OTHER: _ALL_METHODS,
    }

    def make(
        self,
        http: httpx2.Client,
        secrets: AccountSecrets,
        clock: Callable[[], datetime],
        sleep: Callable[[float], None],
        builtins: BuiltinSource | None = None,
    ) -> CalendarProvider:
        return GoogleCalendar(http, secrets, clock, sleep=sleep, builtins=builtins)

    def transport(self, scenario: str) -> httpx2.BaseTransport:
        return httpx2.MockTransport(_Google(scenario))


class _Google:
    def __init__(self, scenario: str) -> None:
        self.scenario = scenario

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if self.scenario.startswith("problem:"):
            return self._problem(VendorProblem(self.scenario.removeprefix("problem:")), request)
        path = request.url.path
        if request.url.host == "oauth2.googleapis.com":
            return reply("token") if request.method == "POST" else httpx2.Response(404)
        if path == "/calendar/v3/users/me/calendarList":
            return reply("calendars")
        if path.startswith("/calendar/v3/calendars/") and path.endswith("/events"):
            return reply(self._events(request))
        return httpx2.Response(404, json={"error": {"code": 404, "message": "not found"}})

    def _problem(self, problem: VendorProblem, request: httpx2.Request) -> httpx2.Response:
        if problem is VendorProblem.UNREACHABLE:
            raise httpx2.ConnectError("synthetic connection failure", request=request)
        if problem is VendorProblem.RATE_LIMITED:
            return reply("problem_rate_limited")
        if problem is VendorProblem.OTHER:
            return reply("problem_other")
        return reply("problem_access_revoked")

    def _events(self, request: httpx2.Request) -> str:
        if self.scenario == "invalid_position":
            return "invalid_position_gone" if "syncToken" in request.url.params else "first_sync"
        return self.scenario
