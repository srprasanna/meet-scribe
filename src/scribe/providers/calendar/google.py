"""Google calendars through the Calendar API (design D2, D6): plain HTTPS, no SDK.

Sign-in is authorization code + PKCE with a client ID and a client secret (Google's desktop and
web clients both have one). The secret comes from the registration the base builds: the sign-in
form for a code exchange, the vault for a refresh. It is only ever put in the token POST, never
in a URL, a log line or an exception. Sign-in asks for exactly `calendar.readonly`, `openid` and
`email`, with `access_type=offline` and `prompt=consent` so that Google returns a refresh token.
Who signed in is read from the ID token the token endpoint returns; no extra call is made.

Positions. A stored position is the `nextSyncToken` of the last page of a read, as it is. A sync
token request carries no `timeMin`/`timeMax` (Google refuses them), so it covers the window of
the read that produced the token. Pages inside one read are cursors that carry what the next
request needs again: `page|full|<pageToken>` (the window comes from the caller) and
`page|sync|<syncToken>|<pageToken>`. A token is never a URL: the only addresses requested are
built here from the Google API host, and every token is checked for safe characters before it is
used. Callers treat a position as opaque; it is never logged.

Nothing here logs: the base logs counts and problem names only. Vendor error text is read only in
`_classify_error` and `_classify_redirect_error`, to recognise a full shared registration (best
effort: Google mostly shows that in the browser and never comes back).
"""

import base64
import binascii
import json
import re
from datetime import UTC, date, datetime, timedelta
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
    OAuthSignIn,
    ProviderKind,
    Registration,
    VendorDeclaration,
)
from scribe.providers._common.oauth import build_authorize_url
from scribe.providers.calendar.base import CLIENT_ID, CLIENT_SECRET, CalendarProvider, ReadOnlyHttp

API = "https://www.googleapis.com/calendar/v3"
_API_HOST = "www.googleapis.com"
_AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN = "https://oauth2.googleapis.com/token"
SCOPES = ("https://www.googleapis.com/auth/calendar.readonly", "openid", "email")
CAPABILITIES = frozenset({"delta-sync", "multiple-calendars", "join-link-data", "response-status"})

_PAGE_SIZE = "250"
_CALENDAR_PAGES = 10
_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_UNSAFE_URL = re.compile(r"[\x00-\x20\x7f\\]")
# What a sync token or page token may hold. "|" is left out: it separates a cursor's parts.
_TOKEN_RE = re.compile(r"[A-Za-z0-9_\-=.~+/]{1,2048}")
_RATE_LIMIT_REASONS = frozenset({"ratelimitexceeded", "userratelimitexceeded"})
_USER_CAP = re.compile(r"user cap|user limit|maximum number of users|too many users", re.IGNORECASE)

_RESPONSES = {
    "accepted": ResponseStatus.ACCEPTED,
    "tentative": ResponseStatus.TENTATIVE,
    "declined": ResponseStatus.DECLINED,
    "needsAction": ResponseStatus.NOT_ANSWERED,
}


REGISTRATION = (
    CredentialField("client_id", "Client ID", secret=False),
    CredentialField("client_secret", "Client secret", secret=True),
)


class GoogleCalendar(CalendarProvider, vendor="google"):
    capabilities: ClassVar[frozenset[str]] = CAPABILITIES
    scopes: ClassVar[tuple[str, ...]] = SCOPES
    registration: ClassVar[tuple[CredentialField, ...]] = REGISTRATION

    def _authorize_url(
        self, registration: Registration, challenge: str, state: str, redirect_uri: str
    ) -> str:
        return build_authorize_url(
            _AUTHORIZE,
            {
                "client_id": registration.values[CLIENT_ID],
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "scope": " ".join(self.scopes),
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "access_type": "offline",
                "prompt": "consent",
            },
        )

    def _token_request(self, registration: Registration, grant: Grant) -> TokenResponse:
        data = {"client_id": registration.values[CLIENT_ID]}
        if secret := registration.values.get(CLIENT_SECRET):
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
        body = self._post_token(_TOKEN, data).json()
        return TokenResponse(
            access_token=body["access_token"],
            refresh_token=body.get("refresh_token"),
            expires_at=self._now() + timedelta(seconds=int(body["expires_in"])),
            id_token=body.get("id_token"),
        )

    def _identity(self, tokens: TokenResponse) -> AccountIdentity:
        claims = _claims(tokens.id_token)
        address = claims.get("email")
        if not isinstance(address, str) or not address.strip():
            raise ProviderProblem(VendorProblem.OTHER)
        name = claims.get("name")
        return AccountIdentity(
            address=address,
            display_name=name if isinstance(name, str) and name.strip() else address,
        )

    def _fetch_calendars(self, http: ReadOnlyHttp, token: str) -> list[RawCalendar]:
        found: list[RawCalendar] = []
        page: str | None = None
        for _ in range(_CALENDAR_PAGES):
            params = {"maxResults": "250"} | ({"pageToken": page} if page else {})
            body = _obj(
                http.get(
                    _google_url(f"{API}/users/me/calendarList"),
                    params=params,
                    headers=_auth(token),
                ).json()
            )
            found.extend(
                RawCalendar(
                    id=item["id"],
                    name=item.get("summaryOverride") or item.get("summary") or "",
                    is_primary=bool(item.get("primary")),
                )
                for item in (_obj(i) for i in cast("list[object]", body.get("items") or []))
                if isinstance(item.get("id"), str)
            )
            page = _token_of(body.get("nextPageToken"))
            if page is None:
                break
        return found

    def _fetch_changes(
        self,
        http: ReadOnlyHttp,
        token: str,
        calendar_id: str,
        position: str | None,
        window: Window,
    ) -> RawChanges:
        sync_token, page_token = _parse_position(position)
        params = {"singleEvents": "true", "maxResults": _PAGE_SIZE}
        if sync_token is None:
            params |= {"timeMin": _utc(window.start), "timeMax": _utc(window.end)}
        else:
            params["syncToken"] = sync_token
        if page_token is not None:
            params["pageToken"] = page_token
        url = _google_url(f"{API}/calendars/{quote(calendar_id, safe='')}/events")
        body = _obj(http.get(url, params=params, headers=_auth(token)).json())
        items: list[object] = []
        removed: list[str] = []
        for item in cast("list[object]", body.get("items") or []):
            if _obj(item).get("status") == "cancelled":
                removed.append(str(_obj(item).get("id") or ""))
            else:
                items.append(item)
        next_page = _token_of(body.get("nextPageToken"))
        final = None if next_page else _token_of(body.get("nextSyncToken"))
        if next_page is not None:
            cursor = (
                f"page|full|{next_page}"
                if sync_token is None
                else f"page|sync|{sync_token}|{next_page}"
            )
            return RawChanges(items, [r for r in removed if r], cursor, None)
        return RawChanges(items, [r for r in removed if r], None, final)

    def _to_event(self, raw: object) -> CalendarEvent | None:
        item = _obj(raw)
        if not item:
            return None
        start, all_day = _when(_obj(item["start"]))
        end, _ = _when(_obj(item["end"]), fallback=start)
        organiser = _obj(item.get("organizer"))
        return CalendarEvent(
            event_id=item["id"],
            start=start,
            end=end,
            title=item.get("summary") or "",
            ical_uid=item.get("iCalUID") or None,
            series_key=item.get("recurringEventId") or None,
            etag=item.get("etag"),
            all_day=all_day,
            status=EventStatus.CANCELLED
            if item.get("status") == "cancelled"
            else EventStatus.CONFIRMED,
            response=_response(item),
            organiser_name=organiser.get("displayName"),
            organiser_address=organiser.get("email"),
            join_url=_join_url(item),
            location=item.get("location"),
            description=item.get("description"),
        )

    def _classify_redirect_error(
        self, error: str | None, subcode: str | None, description: str | None
    ) -> VendorProblem | None:
        if _is_user_cap(error, description):
            return VendorProblem.USER_CAP_REACHED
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
        if error == "invalid_grant":
            return VendorProblem.ACCESS_REVOKED
        if _is_user_cap(error, body.get("error_description")):
            return VendorProblem.USER_CAP_REACHED
        if status == 410:
            return VendorProblem.POSITION_INVALID
        if status == 403:
            reasons = {
                str(_obj(entry).get("reason")).lower()
                for entry in cast("list[object]", _obj(error).get("errors") or [])
            }
            if reasons & _RATE_LIMIT_REASONS:
                return VendorProblem.RATE_LIMITED
        return VendorProblem.OTHER


def _obj(value: object) -> dict[str, Any]:
    """`value` if it is a JSON object, else an empty one (Google leaves absent parts out)."""
    return cast("dict[str, Any]", value) if isinstance(value, dict) else {}


def _is_user_cap(error: object, description: object) -> bool:
    """Only with `access_denied`, so that a wrong match cannot lose an account's access."""
    return (
        error == "access_denied"
        and isinstance(description, str)
        and _USER_CAP.search(description) is not None
    )


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _google_url(url: str) -> str:
    """`url` if it is the Google API over https; the access token goes only to such addresses."""
    try:
        parts = urlsplit(url)
        ok = _UNSAFE_URL.search(url) is None and (
            parts.scheme == "https"
            and parts.hostname == _API_HOST
            and parts.port is None
            and not parts.username
            and not parts.password
        )
    except ValueError:
        ok = False
    if not ok:
        raise ProviderProblem(VendorProblem.OTHER)
    return url


def _token_of(value: object) -> str | None:
    """A page or sync token from a response: absent is None, an unsafe one fails the read."""
    if value is None:
        return None
    if not isinstance(value, str) or _TOKEN_RE.fullmatch(value) is None:
        raise ProviderProblem(VendorProblem.OTHER)
    return value


def _parse_position(position: str | None) -> tuple[str | None, str | None]:
    """(sync token, page token) of a position or cursor; anything else is an invalid position."""
    if position is None:
        return None, None
    parts = position.split("|")
    try:
        if len(parts) == 1:
            return _checked(parts[0]), None
        if parts[:2] == ["page", "full"] and len(parts) == 3:
            return None, _checked(parts[2])
        if parts[:2] == ["page", "sync"] and len(parts) == 4:
            return _checked(parts[2]), _checked(parts[3])
    except ProviderProblem:
        pass
    raise ProviderProblem(VendorProblem.POSITION_INVALID)


def _checked(token: str) -> str:
    if _TOKEN_RE.fullmatch(token) is None:
        raise ProviderProblem(VendorProblem.POSITION_INVALID)
    return token


def _utc(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime(_TIME_FORMAT)


def _claims(id_token: str | None) -> dict[str, Any]:
    """The claims of an ID token received from the token endpoint over https.

    The signature is not checked: the token comes straight from Google's endpoint, and it is
    used only to show who signed in, never to decide access.
    """
    parts = (id_token or "").split(".")
    if len(parts) != 3:
        raise ProviderProblem(VendorProblem.OTHER)
    try:
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        return _obj(json.loads(base64.urlsafe_b64decode(payload)))
    except binascii.Error, ValueError:
        raise ProviderProblem(VendorProblem.OTHER) from None


def _when(value: dict[str, Any], fallback: datetime | None = None) -> tuple[datetime, bool]:
    """(an aware datetime, whether it is a date without a time) of a Google start or end."""
    if text := value.get("dateTime"):
        moment = datetime.fromisoformat(text)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=ZoneInfo(value["timeZone"]))
        return moment, False
    if text := value.get("date"):
        day = date.fromisoformat(text)
        return datetime(day.year, day.month, day.day, tzinfo=UTC), True
    if fallback is not None:
        return fallback, False
    raise ValueError("no time")


def _response(item: dict[str, Any]) -> ResponseStatus:
    for attendee in cast("list[object]", item.get("attendees") or []):
        entry = _obj(attendee)
        if entry.get("self"):
            return _RESPONSES.get(entry.get("responseStatus") or "", ResponseStatus.UNKNOWN)
    if _obj(item.get("organizer")).get("self"):
        return ResponseStatus.ORGANISER
    return ResponseStatus.UNKNOWN


def _join_url(item: dict[str, Any]) -> str | None:
    entries = cast("list[object]", _obj(item.get("conferenceData")).get("entryPoints") or [])
    for entry in entries:
        found = _obj(entry)
        if found.get("entryPointType") == "video" and isinstance(found.get("uri"), str):
            return found["uri"]
    link = item.get("hangoutLink")
    return link if isinstance(link, str) else None


GOOGLE = VendorDeclaration(
    id="google",
    name="Google Calendar",
    kind=ProviderKind.CALENDAR,
    capabilities=("delta-sync", "multiple-calendars", "join-link-data", "response-status"),
    sign_in=OAuthSignIn(
        scopes=SCOPES,
        registration=REGISTRATION,
        builtin=True,
    ),
    multi_account=True,
)
