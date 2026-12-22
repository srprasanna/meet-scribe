"""A calendar vendor that exists only in tests: its declaration and its provider."""

import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar, cast

import httpx2

from scribe.core.calendar_types import (
    AccountIdentity,
    AuthorizationCodeGrant,
    CalendarEvent,
    EventStatus,
    Grant,
    RawCalendar,
    RawChanges,
    RefreshGrant,
    ResponseStatus,
    StoredTokens,
    TokenResponse,
    VendorProblem,
    Window,
)
from scribe.core.registry import (
    CredentialField,
    OAuthSignIn,
    ProviderKind,
    Registration,
    VendorDeclaration,
)
from scribe.providers._common.oauth import build_authorize_url
from scribe.providers.calendar.base import CalendarProvider, ReadOnlyHttp

FAKE_CAPABILITIES = frozenset(
    {"delta-sync", "multiple-calendars", "join-link-data", "response-status"}
)


FAKE_REGISTRATION = (
    CredentialField("client_id", "Client ID", secret=False),
    CredentialField("client_secret", "Client secret", secret=True, required=False),
)


def fake_calendar_declaration(**overrides: Any) -> VendorDeclaration:
    vendor = VendorDeclaration(
        id="fake-calendar",
        name="Fake calendar",
        kind=ProviderKind.CALENDAR,
        capabilities=tuple(sorted(FAKE_CAPABILITIES)),
        sign_in=OAuthSignIn(
            scopes=("read",),
            registration=FAKE_REGISTRATION,
        ),
        multi_account=True,
    )
    return replace(vendor, **overrides)


# --- A whole fake vendor: a `CalendarProvider` subclass speaking a tiny JSON protocol. ---
#
# Token endpoint: POST https://fake.test/token (form). Identity: GET /me. Calendars:
# GET /calendars. Events: GET /calendars/<id>/events?start=&end= for a full read; a delta
# position or a next-page cursor is itself the URL to GET. A page is
# {"items": [...], "removed": [...], "next": url|null, "position": str|null}. Errors carry
# {"error": code, "error_description": text}; the description stands for vendor text.

FAKE_BASE = "https://fake.test"
FAKE_SCOPES = ("read",)


class FakeCalendarProvider(CalendarProvider, vendor="fake-calendar"):
    capabilities: ClassVar[frozenset[str]] = FAKE_CAPABILITIES
    scopes: ClassVar[tuple[str, ...]] = FAKE_SCOPES
    registration: ClassVar[tuple[CredentialField, ...]] = FAKE_REGISTRATION

    def _authorize_url(
        self, registration: Registration, challenge: str, state: str, redirect_uri: str
    ) -> str:
        return build_authorize_url(
            f"{FAKE_BASE}/authorize",
            {
                "client_id": registration.values["client_id"],
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "scope": " ".join(self.scopes),
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )

    def _token_request(self, registration: Registration, grant: Grant) -> TokenResponse:
        data = {"client_id": registration.values["client_id"]}
        if secret := registration.values.get("client_secret"):
            data["client_secret"] = secret
        match grant:
            case AuthorizationCodeGrant(code=code, verifier=verifier, redirect_uri=uri):
                data |= {
                    "grant_type": "authorization_code",
                    "code": code,
                    "code_verifier": verifier,
                    "redirect_uri": uri,
                }
            case RefreshGrant(refresh_token=refresh):
                data |= {"grant_type": "refresh_token", "refresh_token": refresh}
        body = self._post_token(f"{FAKE_BASE}/token", data).json()
        return TokenResponse(
            access_token=body["access_token"],
            refresh_token=body.get("refresh_token"),
            expires_at=self._now() + timedelta(seconds=int(body["expires_in"])),
            id_token=body.get("id_token"),
        )

    def _identity(self, tokens: TokenResponse) -> AccountIdentity:
        body = self._read_only_http.get(f"{FAKE_BASE}/me", headers=_auth(tokens.access_token))
        me = body.json()
        return AccountIdentity(address=me["address"], display_name=me["name"])

    def _fetch_calendars(self, http: ReadOnlyHttp, token: str) -> list[RawCalendar]:
        body = http.get(f"{FAKE_BASE}/calendars", headers=_auth(token)).json()
        return [
            RawCalendar(id=c["id"], name=c["name"], is_primary=bool(c.get("primary")))
            for c in body["value"]
        ]

    def _fetch_changes(
        self,
        http: ReadOnlyHttp,
        token: str,
        calendar_id: str,
        position: str | None,
        window: Window,
    ) -> RawChanges:
        if position is None:
            response = http.get(
                f"{FAKE_BASE}/calendars/{calendar_id}/events",
                params={"start": window.start.isoformat(), "end": window.end.isoformat()},
                headers=_auth(token),
            )
        else:
            response = http.get(position, headers=_auth(token))
        body = response.json()
        return RawChanges(
            items=list(body.get("items", [])),
            removed_ids=list(body.get("removed", [])),
            next_page=body.get("next"),
            position=body.get("position"),
        )

    def _to_event(self, raw: object) -> CalendarEvent | None:
        if not isinstance(raw, dict):
            return None
        item = cast(dict[str, Any], raw)
        if item.get("ignore"):
            return None
        return CalendarEvent(
            event_id=item["id"],
            start=datetime.fromisoformat(item["start"]),
            end=datetime.fromisoformat(item["end"]),
            title=item.get("title", ""),
            ical_uid=item.get("ical_uid"),
            series_key=item.get("series_key"),
            etag=item.get("etag"),
            all_day=bool(item.get("all_day", False)),
            status=EventStatus(item.get("status", "confirmed")),
            response=ResponseStatus(item.get("response", "unknown")),
            organiser_name=item.get("organiser_name"),
            organiser_address=item.get("organiser_address"),
            join_url=item.get("join_url"),
            location=item.get("location"),
            description=item.get("description"),
        )

    def _classify_error(self, response: httpx2.Response) -> VendorProblem:
        if response.status_code == 429:
            return VendorProblem.RATE_LIMITED
        if response.status_code == 410:
            return VendorProblem.POSITION_INVALID
        if response.status_code >= 500:
            return VendorProblem.UNREACHABLE
        try:
            code = response.json().get("error")
        except ValueError:
            return VendorProblem.OTHER
        return _FAKE_ERRORS.get(code, VendorProblem.OTHER)


_FAKE_ERRORS = {
    "invalid_grant": VendorProblem.ACCESS_REVOKED,
    "admin_consent": VendorProblem.ADMIN_CONSENT_REQUIRED,
    "blocked": VendorProblem.BLOCKED_BY_POLICY,
}


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class FakeAccountSecrets:
    """`AccountSecrets` in memory; `log` records saves so tests can check their order."""

    def __init__(self, log: list[str] | None = None) -> None:
        self.stored: dict[str, StoredTokens] = {}
        self.secrets: dict[str, str] = {}
        self.log = log if log is not None else []
        self._lock = threading.Lock()

    def tokens(self, account_id: str) -> StoredTokens | None:
        with self._lock:
            return self.stored.get(account_id)

    def save_tokens(self, account_id: str, tokens: StoredTokens) -> None:
        with self._lock:
            self.log.append(f"save_tokens {account_id}")
            self.stored[account_id] = tokens

    def client_secret(self, account_id: str) -> str | None:
        return self.secrets.get(account_id)


# --- The fake vendor's recorded-style answers, one transport per contract scenario. ---

FAKE_POSITION = f"{FAKE_BASE}/delta?pos=1"
FAKE_NEXT_POSITION = f"{FAKE_BASE}/delta?pos=2"
FAKE_VENDOR_TEXT = "fake-vendor-text-that-must-not-surface"
FAKE_JOIN_URL = "https://teams.microsoft.com/l/meetup-join/19%3ameeting_example%40thread.v2/0"
_START = datetime(2026, 12, 17, 10, 0, tzinfo=UTC)

# Problem scenarios: (status, error code). Every request gets the answer.
_PROBLEMS: dict[VendorProblem, tuple[int, str]] = {
    VendorProblem.ACCESS_REVOKED: (400, "invalid_grant"),
    VendorProblem.ADMIN_CONSENT_REQUIRED: (403, "admin_consent"),
    VendorProblem.BLOCKED_BY_POLICY: (403, "blocked"),
    VendorProblem.RATE_LIMITED: (429, "slow_down"),
    VendorProblem.UNREACHABLE: (503, "unavailable"),
    VendorProblem.OTHER: (400, "boom"),
}

FAKE_PROBLEMS = frozenset(_PROBLEMS)


def _ev(event_id: str, hours: float = 1, **fields: Any) -> dict[str, Any]:
    start = _START + timedelta(hours=hours)
    item: dict[str, Any] = {
        "id": event_id,
        "title": f"Synthetic meeting {event_id}",
        "start": start.isoformat(),
        "end": (start + timedelta(minutes=30)).isoformat(),
    }
    return item | fields


def fake_calendar_transport(scenario: str) -> httpx2.MockTransport:
    """The fake vendor as a vendor would answer in `scenario` (see tests/providers/calendar)."""
    return httpx2.MockTransport(_Scenario(scenario))


class _Scenario:
    def __init__(self, name: str) -> None:
        self.name = name

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if self.name.startswith("problem:"):
            status, code = _PROBLEMS[VendorProblem(self.name.removeprefix("problem:"))]
            headers = {"Retry-After": "1"} if status in (429, 503) else {}
            return _reply(
                {"error": code, "error_description": FAKE_VENDOR_TEXT},
                status=status,
                headers=headers,
            )
        path = request.url.path
        if path == "/token" and request.method == "POST":
            return _reply(
                {
                    "access_token": "fresh-access",
                    "refresh_token": "fresh-refresh",
                    "expires_in": 3600,
                }
            )
        if path == "/me":
            return _reply({"address": "person@example.com", "name": "Example Person"})
        if path == "/calendars":
            return _reply(
                {
                    "value": [
                        {"id": "cal-1", "name": "Work", "primary": True},
                        {"id": "cal-2", "name": "Team"},
                    ]
                }
            )
        if path.startswith("/delta"):
            return self._delta(request)
        if path.startswith("/calendars/cal-1/events"):
            return self._events(request)
        return _reply({"error": "not_found"}, status=404)

    def _events(self, request: httpx2.Request) -> httpx2.Response:
        if self.name == "endless_pages":
            page = int(request.url.params.get("n", "0")) + 1
            return _reply(
                _body(
                    [_ev(f"e{page}", hours=page / 100)],
                    next_page=f"{FAKE_BASE}/calendars/cal-1/events/more?n={page}",
                )
            )
        return _reply(_body(self._items(), position=FAKE_POSITION))

    def _delta(self, request: httpx2.Request) -> httpx2.Response:
        if self.name == "endless_pages":
            return self._events(request)
        if self.name == "invalid_position":
            return _reply({"error": "gone", "error_description": FAKE_VENDOR_TEXT}, status=410)
        removed = ["gone-1"] if self.name == "one_change" else []
        return _reply(
            _body(self._items(), removed=removed, position=FAKE_NEXT_POSITION)
            if self.name != "empty_delta"
            else _body([], position=FAKE_POSITION)
        )

    def _items(self) -> list[dict[str, Any]]:
        keep = _ev("keep-1", join_url=FAKE_JOIN_URL)
        match self.name:
            case "empty_delta":
                return []
            case "one_change":
                return [_ev("changed-1", title="Moved meeting")]
            case "declined":
                return [keep, _ev("odd-1", response="declined")]
            case "all_day":
                return [keep, _ev("odd-1", all_day=True)]
            case "cancelled":
                return [keep, _ev("odd-1", status="cancelled")]
            case "recurring":
                return [
                    _ev(
                        f"occ-{n}",
                        hours=24 * n,
                        ical_uid="series-1@example.com",
                        series_key="series-1",
                    )
                    for n in range(1, 4)
                ]
            case _:
                return [keep]


def _body(
    items: list[dict[str, Any]],
    *,
    removed: list[str] | None = None,
    next_page: str | None = None,
    position: str | None = None,
) -> dict[str, Any]:
    return {
        "items": items,
        "removed": removed or [],
        "next": next_page,
        "position": None if next_page else position,
    }


def _reply(
    body: object, *, status: int = 200, headers: dict[str, str] | None = None
) -> httpx2.Response:
    return httpx2.Response(status, json=body, headers=headers)
