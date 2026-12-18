"""Keeps real data out of the calendar recordings: one scanner, one sanitiser, one writer.

The scanner (`scan_text`, `scan_recordings`) is what `test_recordings_hold_no_real_data` runs and
what the recorder script (`scripts/record_calendar_fixtures.py`) runs on its own output before it
writes anything. A finding names the kind and the place, never the value, so a failure cannot leak
what it found.

Rules, deliberately tight (everything allowed is something the hand-built recordings already use):

- **address**: every `local@domain` must be on `example.com`, `example.invalid` (or a subdomain),
  or `example.onmicrosoft.com`; `@google.com` only for the synthetic event ids the recordings use
  (`keepevent1`, `oddevent1`, `series1`) or `synthetic-*`.
- **jwt**: any `eyJ…` three-segment string, unless its signature is `synthetic-signature` and its
  payload is itself clean.
- **token**: any run of 32+ base64/hex-like characters, unless every `/`-separated part of it is
  a path word, a short `synthetic-*` placeholder or one of the few fixed synthetic ids below
  (anchored: a real value containing "synthetic" or "Example" is still flagged).
"""

import base64
import binascii
import json
import datetime
import re
import zoneinfo
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlsplit

RECORDINGS_ROOT = Path(__file__).parent / "recordings"
VENDORS = frozenset({"microsoft", "google"})

_ADDRESS = re.compile(
    r"(?<![A-Za-z0-9._%+-])([A-Za-z0-9._%+-]+)@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)"
)
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*")
_RUN = re.compile(r"[A-Za-z0-9_+/=-]{32,}")
_GUID = re.compile(r"[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}")

_EXACT_DOMAINS = frozenset({"example.com", "example.onmicrosoft.com", "example.invalid"})
_SUBDOMAIN_OK = "example.invalid"
_GOOGLE_LOCALS = frozenset({"keepevent1", "oddevent1", "series1"})
_SYNTHETIC_SIGNATURE = "synthetic-signature"
# What a long run may be without being a token: every "/"-separated segment is a path word, a
# synthetic placeholder, or one of the fixed synthetic ids. Anchored: a real value that merely
# contains "synthetic" or "Example" is not allowed.
_PLACEHOLDER = re.compile(r"(?=.{0,64}$)(?!.*[A-Za-z0-9]{24})synthetic-[A-Za-z0-9_-]+")
_PATH_WORDS = frozenset(
    {
        "",
        "0",
        "me",
        "calendars",
        "calendarView",
        "delta",
        "v1.0",
        "users",
        "events",
        "calendar",
        "v3",
    }
)
_FIXED_RUNS = (
    re.compile(r"00000000-0000-4000-8000-\d{12}"),
    re.compile(r"040000008200E00074C5B7101A82E008(?:AAMkAD(?:keep|odd|changed)=|SERIES)"),
    re.compile(r"(?:ms|google)-vendor-text-that-must-not-surface"),
    re.compile(r"AAMkAGExample[A-Za-z0-9]{0,12}="),
    _PLACEHOLDER,
)


@dataclass(frozen=True)
class Finding:
    """What was found and where; never the value."""

    kind: str
    offset: int
    length: int


def _address_allowed(local: str, domain: str) -> bool:
    domain = domain.lower()
    if domain in _EXACT_DOMAINS or domain.endswith(f".{_SUBDOMAIN_OK}"):
        return True
    return domain == "google.com" and (local in _GOOGLE_LOCALS or local.startswith("synthetic-"))


def _segment_allowed(segment: str) -> bool:
    return segment in _PATH_WORDS or any(p.fullmatch(segment) for p in _FIXED_RUNS)


def _run_allowed(run: str) -> bool:
    return all(_segment_allowed(segment) for segment in run.split("/"))


def _decode_segment(segment: str) -> str | None:
    try:
        return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)).decode()
    except binascii.Error, UnicodeDecodeError, ValueError:
        return None


def _jwt_allowed(jwt: str) -> bool:
    _, payload, signature = jwt.split(".")
    if signature != _SYNTHETIC_SIGNATURE:
        return False
    decoded = _decode_segment(payload)
    return decoded is not None and scan_text(decoded) == []


def scan_text(text: str) -> list[Finding]:
    """Everything in `text` that looks like real data (see the module docstring)."""
    findings: list[Finding] = []
    masked = text
    for match in _JWT.finditer(text):
        if not _jwt_allowed(match.group()):
            findings.append(Finding("jwt", match.start(), len(match.group())))
        masked = masked[: match.start()] + " " * len(match.group()) + masked[match.end() :]
    for match in _ADDRESS.finditer(masked):
        if not _address_allowed(match.group(1), match.group(2)):
            findings.append(Finding("address", match.start(), len(match.group())))
    for match in _RUN.finditer(masked):
        if not _run_allowed(match.group()):
            findings.append(Finding("token", match.start(), len(match.group())))
    return findings


def scan_recordings(root: Path = RECORDINGS_ROOT) -> list[str]:
    """One line per finding in any `<vendor>/<name>.json` under `root`; empty when clean."""
    problems: list[str] = []
    for path in sorted(root.glob("*/*.json")):
        raw = path.read_text(encoding="utf-8")
        texts = [raw]
        try:
            texts.append(json.dumps(json.loads(raw), ensure_ascii=False))
        except ValueError:
            problems.append(f"{path.parent.name}/{path.name}: not valid JSON")
        for text in texts:
            problems.extend(
                f"{path.parent.name}/{path.name}: {f.kind} at offset {f.offset} (length {f.length})"
                for f in scan_text(text)
            )
    return list(dict.fromkeys(problems))


# --- Sanitising ---
#
# For real captured data only: the recorder never re-feeds recordings. (Sanitising its own output
# is stable apart from the numbering of placeholders; the hand-built recordings are synthetic
# already and would have their ids, titles and names renumbered.)
#
# An allow-list: a string leaf survives only under a structural key *and* when its value has the
# shape that key's values have (an enum word, a timestamp). Everything else becomes a synthetic
# placeholder, so a key nobody listed cannot leak. Lists keep their length; numbers, booleans and
# null are kept. The scanner stays as the second line of defence.

_TIMESTAMP = re.compile(
    r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,9})?)?(?:Z|[+-]\d{2}:?\d{2})?)?"
)
_ODATA_CONTEXT = re.compile(r"https://graph\.microsoft\.com/v1\.0/\$metadata#(.{1,60})")
_ODATA_FALLBACK = "https://graph.microsoft.com/v1.0/$metadata#Collection(event)"
_ODATA_FRAGMENTS = frozenset(
    {"Collection(event)", "Collection(calendar)", "users/$entity", "users", "me/calendars"}
)
_SYNTHETIC_ID = re.compile(r"synthetic-id-\d{1,6}")
_KNOWN_SCOPES = frozenset(
    {
        "Calendars.Read", "User.Read", "offline_access", "openid", "email", "profile",
        "https://graph.microsoft.com/.default",
        "https://www.googleapis.com/auth/calendar.readonly",
        "https://www.googleapis.com/auth/userinfo.email",
        "https://www.googleapis.com/auth/userinfo.profile",
    }
)  # fmt: skip

# Field names the vendors use. A dict key not here (a user-defined map key, an extension, a
# custom property) is replaced like a value is.
_STRUCTURAL_KEYS = frozenset(
    {
        "@odata.context", "@odata.deltaLink", "@odata.etag", "@odata.id", "@odata.nextLink",
        "@odata.type", "@removed", "accessRole", "access_token", "address", "attachments",
        "attendees", "body", "bodyPreview", "canEdit", "categories", "city", "client_secret",
        "code", "conferenceData", "conferenceId", "content", "contentType", "countryOrRegion",
        "created", "creator", "date", "dateTime", "description", "displayName", "domain", "email",
        "emailAddress", "end", "entryPointType", "entryPoints", "error", "error_codes",
        "error_description", "errors", "etag", "eventType", "expires_in", "ext_expires_in",
        "fileUrl", "given_name", "family_name", "grant_type", "hangoutLink", "iCalUID", "iCalUId",
        "id", "id_token", "importance", "isAllDay", "isCancelled", "isDefaultCalendar",
        "isOnlineMeeting", "isOrganizer", "items", "joinUrl", "kind", "label", "location",
        "mail", "meetingCode", "message", "mimeType", "name", "nextPageToken", "nextSyncToken",
        "onlineMeeting", "organizer", "originalStartTime", "page", "pageToken", "passcode",
        "password", "pin", "postalCode", "primary", "quickDial", "reason", "recurrence",
        "recurringEventId", "refresh_token", "response", "responseStatus", "scope", "self",
        "sensitivity", "seriesMasterId", "showAs", "start", "state", "status", "street",
        "subject", "summary", "summaryOverride", "syncToken", "time", "timeZone", "timestamp",
        "title", "token_type", "transparency", "type", "updated", "uri", "userPrincipalName",
        "value", "visibility",
    }
)  # fmt: skip

_RESPONSES = frozenset(
    {"accepted", "declined", "tentative", "needsAction", "tentativelyAccepted", "organizer",
     "none", "notResponded"}
)  # fmt: skip
# Closed value sets per key: a value outside its key's set is replaced.
_CLOSED: dict[str, frozenset[str]] = {
    "status": frozenset({"confirmed", "tentative", "cancelled"}),
    "kind": frozenset(
        {"calendar#event", "calendar#events", "calendar#calendarList", "calendar#calendarListEntry"}
    ),
    "accessrole": frozenset({"owner", "writer", "reader", "freeBusyReader"}),
    "contenttype": frozenset({"html", "text"}),
    "entrypointtype": frozenset({"video", "phone", "sip", "more"}),
    "responsestatus": _RESPONSES,
    "response": _RESPONSES,
    "type": frozenset(
        {"singleInstance", "occurrence", "exception", "seriesMaster", "hangoutsMeet",
         "eventHangout", "eventNamedHangout", "addOn"}
    ),
    "token_type": frozenset({"Bearer"}),
    "reason": frozenset(
        {"deleted", "fullSyncRequired", "rateLimitExceeded", "userRateLimitExceeded",
         "dailyLimitExceeded", "quotaExceeded", "sharingRateLimitExceeded", "forbidden",
         "notFound", "invalid", "required", "authError", "backendError", "internalError",
         "unauthorized", "badRequest", "conflict", "gone"}
    ),
    "domain": frozenset({"global", "usageLimits", "calendar"}),
    "code": frozenset(
        {"ErrorInvalidRequest", "ServiceNotAvailable", "TooManyRequests", "syncStateNotFound",
         "SyncStateNotFound", "ErrorSyncStateNotFound", "resyncRequired", "ErrorItemNotFound",
         "ErrorAccessDenied", "InvalidAuthenticationToken", "itemNotFound", "accessDenied",
         "generalException", "ErrorInternalServerError", "ApplicationThrottled",
         "MailboxNotEnabledForRESTAPI", "UnknownError", "BadRequest", "Forbidden", "NotFound",
         "Gone"}
    ),
    "error": frozenset(
        {"invalid_grant", "interaction_required", "invalid_client", "invalid_request",
         "unauthorized_client", "access_denied", "consent_required", "login_required",
         "invalid_scope", "temporarily_unavailable", "server_error", "unsupported_grant_type",
         "authorization_pending", "slow_down", "expired_token"}
    ),
    "showas": frozenset({"free", "tentative", "busy", "oof", "workingElsewhere", "unknown"}),
    "sensitivity": frozenset({"normal", "personal", "private", "confidential"}),
    "importance": frozenset({"low", "normal", "high"}),
    "transparency": frozenset({"opaque", "transparent"}),
    "visibility": frozenset({"default", "public", "private", "confidential"}),
    "eventtype": frozenset(
        {"default", "outOfOffice", "focusTime", "workingLocation", "birthday", "fromGmail"}
    ),
    "@odata.type": frozenset({"#microsoft.graph.event", "#microsoft.graph.calendar"}),
}  # fmt: skip
_TIMESTAMP_KEYS = frozenset({"datetime", "date", "time", "timestamp"})
_TOKEN_KEYS = {
    "access_token": "access",
    "refresh_token": "refresh",
    "client_secret": "secret",
    "nextsynctoken": "sync",
    "synctoken": "sync",
    "nextpagetoken": "page",
    "pagetoken": "page",
    "$skiptoken": "page",
    "$deltatoken": "token",
}
_TITLE_KEYS = frozenset({"subject", "summary", "summaryoverride"})
_TEXT_KEYS = frozenset({"description", "bodypreview", "content"})
_NAME_KEYS = frozenset({"displayname", "name", "given_name", "family_name"})
_ADDRESS_KEYS = frozenset({"email", "mail", "address", "userprincipalname"})
_ID_KEYS = frozenset(
    {"id", "icaluid", "recurringeventid", "seriesmasterid", "calendarid", "uid", "transactionid"}
)
_JOIN_KEYS = frozenset({"joinurl", "joinweburl", "hangoutlink"})
_LINK_KEYS = frozenset({"@odata.deltalink", "@odata.nextlink"})
_JOIN_HOSTS = {
    "teams.microsoft.com": "teams",
    "teams.live.com": "teams",
    "meet.google.com": "meet",
}
_API_HOSTS = frozenset(
    {
        "graph.microsoft.com",
        "login.microsoftonline.com",
        "www.googleapis.com",
        "oauth2.googleapis.com",
        "accounts.google.com",
    }
)
_QUERY_KEYS = frozenset({"startdatetime", "enddatetime", "maxresults", "$top", "singleevents"})
_TIMEZONES = frozenset(zoneinfo.available_timezones()) | {"UTC"}


def _timestamp_ok(value: str) -> bool:
    if not _TIMESTAMP.fullmatch(value):
        return False
    try:
        datetime.date.fromisoformat(value[:10])
    except ValueError:
        return False
    return True


def _letters(n: int, width: int) -> str:
    return "".join(chr(97 + (n // 26**i) % 26) for i in range(width))


class Sanitiser:
    """Replaces identities, titles, tokens, links, ids and every other free value with obvious
    synthetic ones (see the allow-list note above).

    Stable within one instance: the same real value always becomes the same synthetic one, and
    different values stay different, so ids that refer to each other still do. Nothing here
    logs or prints; the caller runs the scanner on the result as the safety net.
    """

    def __init__(self) -> None:
        self._seen: dict[tuple[str, str], int] = {}

    def _n(self, kind: str, value: str) -> int:
        key = (kind, value)
        if key not in self._seen:
            self._seen[key] = 1 + sum(1 for k, _ in self._seen if k == kind)
        return self._seen[key]

    def id_token(self) -> str:
        """The one synthetic Google ID token: unsigned, claims on `example.com`."""

        def part(value: Mapping[str, Any]) -> str:
            return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

        header = {"alg": "none", "typ": "JWT"}
        claims = {
            "iss": "https://accounts.google.com",
            "aud": "synthetic-client-id.example.invalid",
            "sub": "00000000000000000001",
            "email": "person@example.com",
            "email_verified": True,
            "name": "Example Person",
        }
        return f"{part(header)}.{part(claims)}.{_SYNTHETIC_SIGNATURE}"

    def sanitise(self, value: Any, key: str = "") -> Any:
        """A copy of `value` (parsed JSON) with every free string replaced."""
        if isinstance(value, dict):
            return {self._key(str(k)): self.sanitise(v, str(k)) for k, v in value.items()}
        if isinstance(value, list):
            return [self.sanitise(v, key) for v in value]
        if isinstance(value, str):
            return self._string(key, value)
        return value

    def _key(self, key: str) -> str:
        return key if key in _STRUCTURAL_KEYS else f"synthetic-key-{self._n('key', key)}"

    def _placeholder(self, value: str) -> str:
        return f"synthetic-text-{self._n('text', value)}"

    def _string(self, key: str, value: str) -> str:
        k = key.lower()
        if k == "id_token":
            return self.id_token()
        if k in _TOKEN_KEYS:
            return f"synthetic-{_TOKEN_KEYS[k]}-{self._n(k, value)}"
        if k in ("@odata.etag", "etag"):
            return f"synthetic-etag-{self._n('etag', value)}"
        if k in _TITLE_KEYS:
            return f"Synthetic meeting {self._n('title', value)}"
        if k in _TEXT_KEYS:
            return "Synthetic description"
        if k in _NAME_KEYS:
            return f"Example name {self._n('name', value)}"
        if k == "location":
            return "Synthetic location"
        if k in _JOIN_KEYS:
            return self._join(value)
        if k == "uri":
            if value.startswith("tel:"):
                return "tel:+10000000000"
            return self._join(value) if re.match(r"https?://", value) else self._placeholder(value)
        if k in _LINK_KEYS:
            return self._url(value) if re.match(r"https?://", value) else self._placeholder(value)
        if k == "@odata.context":
            found = _ODATA_CONTEXT.fullmatch(value)
            return value if found and found.group(1) in _ODATA_FRAGMENTS else _ODATA_FALLBACK
        if k in _ADDRESS_KEYS or (k in _ID_KEYS and "@" in value):
            return self._text(value) if _ADDRESS.fullmatch(value) else self._placeholder(value)
        if k in _ID_KEYS:
            if _SYNTHETIC_ID.fullmatch(value):
                return value
            return f"synthetic-id-{self._n('id', value)}"
        if k in ("error_description", "message"):
            code = re.match(r"AADSTS\d{1,8}", value)
            return f"{code.group()}: synthetic-vendor-text" if code else "synthetic-vendor-text"
        if k in _TIMESTAMP_KEYS:
            return value if _timestamp_ok(value) else "1970-01-01T00:00:00Z"
        if k == "timezone":
            return value if value in _TIMEZONES else "UTC"
        if k == "scope":
            tokens = value.split(" ")
            return value if all(t in _KNOWN_SCOPES for t in tokens) else self._placeholder(value)
        if k in _CLOSED:
            return value if value in _CLOSED[k] else self._placeholder(value)
        return self._placeholder(value)

    def _join(self, url: str) -> str:
        host = (urlsplit(url).hostname or "").lower()
        n = self._n("join", url)
        match _JOIN_HOSTS.get(host):
            case "teams":
                return (
                    f"https://teams.microsoft.com/l/meetup-join/"
                    f"19%3ameeting_ZXhhbXBsZQ%40thread.v2/{n}"
                )
            case "meet":
                code = _letters(n, 10)
                return f"https://meet.google.com/{code[:3]}-{code[3:7]}-{code[7:]}"
            case _:
                return f"https://join.example.invalid/synthetic-{n}"

    def _text(self, text: str) -> str:
        """Addresses, tokens and ids inside a string that is allowed to hold them."""
        text = _JWT.sub(lambda _: self.id_token(), text)
        text = _ADDRESS.sub(self._address, text)
        text = _GUID.sub(self._guid, text)
        return _RUN.sub(self._run, text)

    def _address(self, match: re.Match[str]) -> str:
        local, domain = match.group(1), match.group(2)
        if _address_allowed(local, domain):
            return match.group()
        full = match.group().lower()
        if domain.lower() == "google.com":
            return f"synthetic-ical-{self._n('ical', full)}@google.com"
        return f"user-{self._n('address', full)}@example.com"

    def _guid(self, match: re.Match[str]) -> str:
        if _run_allowed(match.group()):
            return match.group()
        return f"00000000-0000-4000-8000-{self._n('guid', match.group().lower()):012d}"

    def _run(self, match: re.Match[str]) -> str:
        if _run_allowed(match.group()):
            return match.group()
        return f"synthetic-opaque-{self._n('run', match.group())}"

    def _url(self, url: str) -> str:
        """A position link: vendor host kept, path words kept, ids and tokens replaced."""
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if host in _JOIN_HOSTS:
            return self._join(url)
        if host not in _API_HOSTS:
            return f"https://links.example.invalid/synthetic-{self._n('link', url)}"
        segments = parts.path.split("/")
        path: list[str] = []
        for i, segment in enumerate(segments):
            if segment in _PATH_WORDS:
                path.append(segment)
            elif i > 0 and segments[i - 1] == "calendars":
                path.append(f"AAMkAGExampleCalendar{self._n('calendar', segment)}=")
            else:
                path.append(f"synthetic-segment-{self._n('segment', segment)}")
        query = "&".join(
            self._query(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
        )
        return f"{parts.scheme}://{host}{'/'.join(path)}" + (f"?{query}" if query else "")

    def _query(self, key: str, value: str) -> str:
        kind = _TOKEN_KEYS.get(key.lower())
        if kind:
            new = f"synthetic-{kind}-{self._n(key.lower(), value)}"
        elif key.lower() in _QUERY_KEYS and (_timestamp_ok(value) or value.isdigit()):
            new = value
        else:
            new = f"synthetic-value-{self._n('query', value)}"
        key = key if key.lower() in _QUERY_KEYS or kind else "synthetic-key"
        return f"{key}={quote(new, safe='$-_.~:+,=')}"


# --- Writing ---


class RecordingRefused(Exception):
    """A recording was not written. The message never holds the data that caused it."""


_NAME = re.compile(r"[a-z0-9_]+")


def render(recording: Mapping[str, Any]) -> str:
    """The exact text a recording is written as (and scanned as)."""
    return json.dumps(dict(recording), indent=2, ensure_ascii=False) + "\n"


def write_recordings(
    root: Path, vendor: str, recordings: Mapping[str, Mapping[str, Any]]
) -> list[Path]:
    """Write `<root>/<vendor>/<name>.json` for each recording, in the hand-built format
    (`{"status", "headers", "body"}`), or write nothing.

    Refuses an unknown vendor, a name that is not `[a-z0-9_]+`, a path that would land outside
    `root`, and any recording the scanner flags (all are checked before the first write).
    """
    if vendor not in VENDORS:
        raise RecordingRefused("Unknown vendor.")
    folder = (root / vendor).resolve()
    texts: dict[Path, str] = {}
    problems: list[str] = []
    for name, recording in recordings.items():
        if not _NAME.fullmatch(name):
            raise RecordingRefused("A recording name may only hold a-z, 0-9 and _.")
        target = (folder / f"{name}.json").resolve()
        if target.parent != folder or not folder.is_relative_to(root.resolve()):
            raise RecordingRefused("A recording must stay inside the recordings folder.")
        text = render(recording)
        texts[target] = text
        problems.extend(f"{name}: {f.kind} at offset {f.offset}" for f in scan_text(text))
    if problems:
        raise RecordingRefused("The scan found real-looking data: " + "; ".join(problems))
    folder.mkdir(parents=True, exist_ok=True)
    for target, text in texts.items():
        target.write_text(text, encoding="utf-8")
    return list(texts)
