"""Microsoft 365 calendars through Microsoft Graph (design D2, D6): plain HTTPS, no SDK.

A public client with PKCE: the registration is a client ID and an authority, never a secret.
Sign-in asks for exactly `Calendars.Read`, `User.Read` and `offline_access`; the only POST is
the token endpoint (the base enforces it).

Positions. A Graph delta query is bound to the window it started with, so a delta position is
`delta|<window end, UTC, YYYY-MM-DDTHH:MM:SSZ>|<@odata.deltaLink>`. Pages inside one read are
cursors in the same shape with `page` instead of `delta`. Callers treat a position as opaque; it
is never logged. When the requested window end is more than a day beyond the stored one, the
position is reported invalid and the base reads the whole window again (design D6).

Nothing here logs: the base logs counts and problem names only. Vendor error text is read only in
`_classify_error`.
"""

import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar, cast
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

import httpx2

from scribe.core.calendar_types import (
    AccountIdentity,
    AuthorizationCodeGrant,
    CalendarEvent,
    EventStatus,
    Grant,
    ProviderProblem,
    RawCalendar,
    RawChanges,
    RefreshGrant,
    ResponseStatus,
    TokenResponse,
    VendorProblem,
    Window,
)
from scribe.core.registry import (
    CredentialField,
    InvalidRegistration,
    OAuthSignIn,
    ProviderKind,
    Registration,
    VendorDeclaration,
)
from scribe.providers._common.oauth import build_authorize_url
from scribe.providers.calendar.base import AUTHORITY, CLIENT_ID, CalendarProvider, ReadOnlyHttp

GRAPH = "https://graph.microsoft.com/v1.0"
_GRAPH_HOST = "graph.microsoft.com"
_LOGIN = "https://login.microsoftonline.com"
DEFAULT_AUTHORITY = "common"
SCOPES = ("Calendars.Read", "User.Read", "offline_access")
CAPABILITIES = frozenset({"delta-sync", "multiple-calendars", "join-link-data", "response-status"})

_PAGE_SIZE = 'odata.maxpagesize=100, outlook.timezone="UTC"'
_MAX_DRIFT = timedelta(days=1)
_CALENDAR_PAGES = 10
_END_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

_GUID = r"[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}"
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_AUTHORITY_RE = re.compile(
    rf"(?:common|organizations|consumers|{_GUID}|(?=.{{1,253}}$){_LABEL}(?:\.{_LABEL})+)"
)
_CODE_RE = re.compile(r"^\s*AADSTS(\d+)")

_ADMIN_CONSENT = frozenset({"65001", "90094"})
_BLOCKED = frozenset({"53003"})
_REVOKED = frozenset({"70008", "50173"})
# Graph's 410 codes for delta state that is gone (compared lower-cased).
_EXPIRED_STATE = frozenset({"syncstatenotfound", "resyncrequired", "errorsyncstatenotfound"})
_UNSAFE_URL = re.compile(r"[\x00-\x20\x7f\\]")

_RESPONSES = {
    "accepted": ResponseStatus.ACCEPTED,
    "tentativelyAccepted": ResponseStatus.TENTATIVE,
    "declined": ResponseStatus.DECLINED,
    "notResponded": ResponseStatus.NOT_ANSWERED,
    "organizer": ResponseStatus.ORGANISER,
    "none": ResponseStatus.NOT_ANSWERED,
}


class InvalidAuthority(InvalidRegistration):
    """The authority is not `common`, `organizations`, `consumers`, a tenant GUID or a domain."""

    def __init__(self) -> None:
        super().__init__("The authority is not valid.")


def authority_of(registration: Registration) -> str:
    """The registration's authority (default `common`), or raise `InvalidAuthority`.

    Checked before it goes into a URL: no slashes, no `@`, no `..`, only letters, digits, dots
    and hyphens.
    """
    value = (registration.values.get(AUTHORITY) or DEFAULT_AUTHORITY).strip()
    if _AUTHORITY_RE.fullmatch(value) is None:
        raise InvalidAuthority
    return value


REGISTRATION = (
    CredentialField("client_id", "Application (client) ID", secret=False),
    CredentialField("authority", "Authority (common, or a tenant)", secret=False, required=False),
)


class MicrosoftCalendar(CalendarProvider, vendor="microsoft"):
    capabilities: ClassVar[frozenset[str]] = CAPABILITIES
    scopes: ClassVar[tuple[str, ...]] = SCOPES
    registration: ClassVar[tuple[CredentialField, ...]] = REGISTRATION

    def _authorize_url(
        self, registration: Registration, challenge: str, state: str, redirect_uri: str
    ) -> str:
        return build_authorize_url(
            f"{_LOGIN}/{authority_of(registration)}/oauth2/v2.0/authorize",
            {
                "client_id": registration.values[CLIENT_ID],
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "response_mode": "query",
                "scope": " ".join(self.scopes),
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )

    def _token_request(self, registration: Registration, grant: Grant) -> TokenResponse:
        data = {"client_id": registration.values[CLIENT_ID], "scope": " ".join(self.scopes)}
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
        url = f"{_LOGIN}/{authority_of(registration)}/oauth2/v2.0/token"
        body = self._post_token(url, data).json()
        return TokenResponse(
            access_token=body["access_token"],
            refresh_token=body.get("refresh_token"),
            expires_at=self._now() + timedelta(seconds=int(body["expires_in"])),
            id_token=body.get("id_token"),
        )

    def _identity(self, tokens: TokenResponse) -> AccountIdentity:
        me = self._read_only_http.get(f"{GRAPH}/me", headers=_auth(tokens.access_token)).json()
        address = me.get("mail") or me["userPrincipalName"]
        return AccountIdentity(address=address, display_name=me.get("displayName") or address)

    def _fetch_calendars(self, http: ReadOnlyHttp, token: str) -> list[RawCalendar]:
        found: list[RawCalendar] = []
        url: str | None = f"{GRAPH}/me/calendars"
        for _ in range(_CALENDAR_PAGES):
            if url is None:
                break
            body = http.get(_graph_url(url), headers=_auth(token)).json()
            found.extend(
                RawCalendar(
                    id=item["id"],
                    name=item.get("name") or "",
                    is_primary=bool(item.get("isDefaultCalendar")),
                )
                for item in body.get("value", [])
            )
            url = body.get("@odata.nextLink")
        return found

    def _fetch_changes(
        self,
        http: ReadOnlyHttp,
        token: str,
        calendar_id: str,
        position: str | None,
        window: Window,
    ) -> RawChanges:
        headers = {**_auth(token), "Prefer": _PAGE_SIZE}
        if position is None:
            end = _utc(window.end)
            response = http.get(
                f"{GRAPH}/me/calendars/{quote(calendar_id, safe='')}/calendarView/delta",
                params={"startDateTime": _utc(window.start), "endDateTime": end},
                headers=headers,
            )
        else:
            kind, end, url = _parse_position(position)
            if kind == "delta" and _end_of(end) + _MAX_DRIFT < window.end:
                raise ProviderProblem(VendorProblem.POSITION_INVALID)
            response = http.get(url, headers=headers)
        body = _obj(response.json())
        items: list[object] = []
        removed: list[str] = []
        for item in cast("list[object]", body.get("value") or []):
            if "@removed" in _obj(item):
                removed.append(str(_obj(item).get("id") or ""))
            else:
                items.append(item)
        next_link = body.get("@odata.nextLink")
        delta_link = body.get("@odata.deltaLink")
        return RawChanges(
            items=items,
            removed_ids=[r for r in removed if r],
            next_page=_cursor("page", end, next_link) if next_link else None,
            position=_cursor("delta", end, delta_link) if delta_link and not next_link else None,
        )

    def _to_event(self, raw: object) -> CalendarEvent | None:
        item = _obj(raw)
        if not item:
            return None
        organiser = _obj(_obj(item.get("organizer")).get("emailAddress"))
        return CalendarEvent(
            event_id=item["id"],
            start=_when(item["start"]),
            end=_when(item["end"]),
            title=item.get("subject") or "",
            ical_uid=item.get("iCalUId") or None,
            series_key=item.get("seriesMasterId") or None,
            etag=item.get("@odata.etag"),
            all_day=bool(item.get("isAllDay")),
            status=EventStatus.CANCELLED if item.get("isCancelled") else EventStatus.CONFIRMED,
            response=_RESPONSES.get(
                _obj(item.get("responseStatus")).get("response") or "", ResponseStatus.UNKNOWN
            ),
            organiser_name=organiser.get("name"),
            organiser_address=organiser.get("address"),
            join_url=_obj(item.get("onlineMeeting")).get("joinUrl"),
            location=_obj(item.get("location")).get("displayName"),
            description=_obj(item.get("body")).get("content"),
        )

    def _classify_redirect_error(
        self, error: str | None, subcode: str | None, description: str | None
    ) -> VendorProblem | None:
        """The sign-in redirect carries the AADSTS code first in its description (for example
        `access_denied` with AADSTS65001 when an administrator must approve the app)."""
        number = subcode.removeprefix("AADSTS") if subcode else None
        if number in _ADMIN_CONSENT:
            return VendorProblem.ADMIN_CONSENT_REQUIRED
        if number in _BLOCKED:
            return VendorProblem.BLOCKED_BY_POLICY
        return super()._classify_redirect_error(error, subcode, description)

    def _classify_error(self, response: httpx2.Response) -> VendorProblem:
        status = response.status_code
        if status in (429, 503):
            return VendorProblem.RATE_LIMITED
        try:
            body = _obj(response.json())
        except ValueError:
            return VendorProblem.OTHER
        error = body.get("error")
        if status == 410:
            code = _obj(error).get("code")
            known = isinstance(code, str) and code.lower() in _EXPIRED_STATE
            return VendorProblem.POSITION_INVALID if known else VendorProblem.OTHER
        codes = _aad_codes(body)
        if codes & _ADMIN_CONSENT:
            return VendorProblem.ADMIN_CONSENT_REQUIRED
        if codes & _BLOCKED:
            return VendorProblem.BLOCKED_BY_POLICY
        if codes & _REVOKED or error == "invalid_grant":
            return VendorProblem.ACCESS_REVOKED
        return VendorProblem.OTHER


def _aad_codes(body: Mapping[str, Any]) -> set[str]:
    """The AADSTS numbers of a token-endpoint error: its `error_codes` and the description's
    leading `AADSTS<n>`. The text itself is not kept."""
    codes: set[str] = set()
    listed = body.get("error_codes")
    if isinstance(listed, list):
        codes.update(str(code) for code in cast(list[object], listed))
    description = body.get("error_description")
    if isinstance(description, str) and (match := _CODE_RE.match(description)):
        codes.add(match.group(1))
    return codes


def _obj(value: object) -> dict[str, Any]:
    """`value` if it is a JSON object, else an empty one (Graph sends null for absent parts)."""
    return cast("dict[str, Any]", value) if isinstance(value, dict) else {}


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _graph_url(url: str) -> str:
    """`url` if it is a Graph address; a link anywhere else would be sent the access token."""
    try:
        parts = urlsplit(url)
        ok = _UNSAFE_URL.search(url) is None and (
            parts.scheme == "https"
            and parts.hostname == _GRAPH_HOST
            and parts.port is None
            and not parts.username
            and not parts.password
        )
    except ValueError:
        ok = False
    if not ok:
        raise ProviderProblem(VendorProblem.OTHER)
    return url


def _utc(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime(_END_FORMAT)


def _end_of(text: str) -> datetime:
    return datetime.strptime(text, _END_FORMAT).replace(tzinfo=UTC)


def _cursor(kind: str, end: str, link: str) -> str:
    return f"{kind}|{end}|{_graph_url(link)}"


def _parse_position(position: str) -> tuple[str, str, str]:
    """(kind, window end, link) of a position or cursor; anything else is an invalid position."""
    kind, _, rest = position.partition("|")
    end, _, link = rest.partition("|")
    try:
        _end_of(end)
        _graph_url(link)
    except ValueError, ProviderProblem:
        raise ProviderProblem(VendorProblem.POSITION_INVALID) from None
    if kind not in ("delta", "page"):
        raise ProviderProblem(VendorProblem.POSITION_INVALID)
    return kind, end, link


def _when(value: Mapping[str, Any]) -> datetime:
    """A Graph `dateTimeTimeZone` as an aware datetime (Graph answers in UTC unless asked)."""
    moment = datetime.fromisoformat(value["dateTime"])
    if moment.tzinfo is not None:
        return moment
    zone = value.get("timeZone") or "UTC"
    return moment.replace(tzinfo=UTC if zone == "UTC" else ZoneInfo(zone))


MICROSOFT = VendorDeclaration(
    id="microsoft",
    name="Microsoft 365",
    kind=ProviderKind.CALENDAR,
    capabilities=("delta-sync", "multiple-calendars", "join-link-data", "response-status"),
    sign_in=OAuthSignIn(
        scopes=SCOPES,
        registration=REGISTRATION,
        builtin=True,
    ),
    multi_account=True,
)
