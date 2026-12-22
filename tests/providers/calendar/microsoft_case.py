"""The Microsoft contract case: Graph answers served from hand-built recordings.

`recordings/microsoft/*.json` follow Graph's documented response shapes with synthetic data only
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
from scribe.providers.calendar.microsoft import MICROSOFT, MicrosoftCalendar

RECORDINGS = Path(__file__).parent / "recordings" / "microsoft"
CALENDAR_ID = "AAMkAGExampleWorkCalendar="
VENDOR_TEXT = "ms-vendor-text-that-must-not-surface"
DELTA_LINK = (
    f"https://graph.microsoft.com/v1.0/me/calendars/{CALENDAR_ID}"
    "/calendarView/delta?$deltatoken=synthetic-token-1"
)
# The position the vendor stores: kind, window end (UTC) and the delta link, joined by "|".
POSITION = f"delta|2026-12-31T09:00:00Z|{DELTA_LINK}"

_TOKEN_PROBLEMS = {
    VendorProblem.ACCESS_REVOKED: "problem_access_revoked",
    VendorProblem.ADMIN_CONSENT_REQUIRED: "problem_admin_consent_required",
    VendorProblem.BLOCKED_BY_POLICY: "problem_blocked_by_policy",
}
_TOKEN_METHODS = frozenset({"sign_in", "calendars_refresh", "sync_refresh"})
_ALL_METHODS = frozenset({"sign_in", "calendars", "sync", "calendars_refresh", "sync_refresh"})


def recording(name: str) -> dict[str, Any]:
    return json.loads((RECORDINGS / f"{name}.json").read_text())


def reply(name: str) -> httpx2.Response:
    rec = recording(name)
    return httpx2.Response(rec["status"], json=rec["body"], headers=rec["headers"])


class MicrosoftCase:
    id = "microsoft"
    declaration = MICROSOFT
    registration = Registration({"client_id": "00000000-0000-4000-8000-0000000000aa"})
    expected_scopes: tuple[str, ...] = ("Calendars.Read", "User.Read", "offline_access")
    calendar_id = CALENDAR_ID
    position = POSITION
    vendor_text = VENDOR_TEXT
    keep_id = "AAMkADkeep="
    odd_id = "AAMkADodd="
    join_platform = Platform.TEAMS
    expects_join_url = True
    retry_after_header = True
    problems: Mapping[VendorProblem, frozenset[str]] = {
        **{problem: _TOKEN_METHODS for problem in _TOKEN_PROBLEMS},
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
        return MicrosoftCalendar(http, secrets, clock, sleep=sleep, builtins=builtins)

    def transport(self, scenario: str) -> httpx2.BaseTransport:
        return httpx2.MockTransport(_Graph(scenario))


class _Graph:
    def __init__(self, scenario: str) -> None:
        self.scenario = scenario

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if self.scenario.startswith("problem:"):
            return self._problem(VendorProblem(self.scenario.removeprefix("problem:")), request)
        path = request.url.path
        if request.url.host == "login.microsoftonline.com":
            return reply("token") if request.method == "POST" else httpx2.Response(404)
        if path == "/v1.0/me":
            return reply("me")
        if path == "/v1.0/me/calendars":
            return reply("calendars")
        if path.endswith("/calendarView/delta"):
            return reply(self._events(request))
        return httpx2.Response(404, json={"error": {"code": "NotFound"}})

    def _problem(self, problem: VendorProblem, request: httpx2.Request) -> httpx2.Response:
        if problem is VendorProblem.UNREACHABLE:
            raise httpx2.ConnectError("synthetic connection failure", request=request)
        if problem is VendorProblem.RATE_LIMITED:
            return reply("problem_rate_limited")
        if problem is VendorProblem.OTHER:
            return reply("problem_other")
        return reply(_TOKEN_PROBLEMS[problem])

    def _events(self, request: httpx2.Request) -> str:
        incremental = "$deltatoken" in str(request.url) or "$skiptoken" in str(request.url)
        if self.scenario == "invalid_position":
            return "invalid_position_gone" if incremental else "first_sync"
        return self.scenario
