"""A calendar vendor that exists only in tests: its declaration and its provider."""

import threading
from dataclasses import replace
from datetime import datetime, timedelta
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


def fake_calendar_declaration(**overrides: Any) -> VendorDeclaration:
    vendor = VendorDeclaration(
        id="fake-calendar",
        name="Fake calendar",
        kind=ProviderKind.CALENDAR,
        capabilities=("events",),
        sign_in=OAuthSignIn(
            scopes=("read",),
            registration=(
                CredentialField("client_id", "Client ID", secret=False),
                CredentialField("client_secret", "Client secret", secret=True, required=False),
            ),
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


class FakeCalendarProvider(CalendarProvider):
    capabilities: ClassVar[frozenset[str]] = frozenset(
        {"delta-sync", "multiple-calendars", "join-link-data", "response-status"}
    )
    scopes: ClassVar[tuple[str, ...]] = FAKE_SCOPES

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
