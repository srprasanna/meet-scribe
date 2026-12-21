"""Calendar domain types (design D5): what the core and the store exchange.

These are not table definitions: renaming a column must not change them. Every datetime is aware
and in UTC. Titles, addresses and join URLs are the user's data and are never logged.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, ConfigDict, model_validator


class Platform(StrEnum):
    TEAMS = "teams"
    MEET = "meet"
    ZOOM = "zoom"
    WEBEX = "webex"
    OTHER = "other"
    NONE = "none"


class AccountState(StrEnum):
    WORKING = "working"
    NEEDS_RECONNECT = "needsReconnect"
    ADMIN_APPROVAL_NEEDED = "adminApprovalNeeded"
    BLOCKED = "blocked"
    UNREACHABLE = "unreachable"


class RemindState(StrEnum):
    PENDING = "pending"
    SHOWN = "shown"
    SNOOZED = "snoozed"
    SKIPPED = "skipped"


class MarkedBy(StrEnum):
    """Who set the meeting's mark. `CLEARED` is on an unmarked meeting the user unmarked: no rule
    marks it again (a time change or a new user mark forgets it)."""

    USER = "user"
    RULE = "rule"
    CLEARED = "cleared"


class RuleScope(StrEnum):
    SERIES = "series"
    ORGANISER = "organiser"


class RuleAction(StrEnum):
    ALWAYS = "always"
    NEVER = "never"
    AUTO_RECORD = "auto_record"


@dataclass(frozen=True)
class CalendarInfo:
    """A calendar a vendor reports for an account."""

    id: str
    name: str
    is_primary: bool


@dataclass(frozen=True)
class SourceEvent:
    """One event as one account's calendar reports it, ready to be merged into a meeting.

    `dedupe_key` is the iCalUID, else the normalised join URL, else `account:event_id`; two events
    with the same key and start are one meeting. Times are aware.
    """

    account_id: str
    calendar_id: str
    event_id: str
    etag: str | None
    ical_uid: str | None
    series_key: str | None
    dedupe_key: str
    title: str
    start: datetime
    end: datetime
    organiser_name: str | None
    organiser_address: str | None
    platform: Platform
    join_url: str | None


@dataclass(frozen=True)
class ChangeSummary:
    """The meetings an `apply_events` call changed (added, updated, lost a source) or deleted."""

    changed: frozenset[str] = frozenset()
    deleted: frozenset[str] = frozenset()


@dataclass(frozen=True)
class NewPosition:
    """A calendar's sync position to save with the events read from the previous one.

    `position` is the vendor's opaque delta link or sync token (None: none to keep); `kind` is
    stored as empty when None. `through` is the window end a full read covered; None keeps the
    stored value (a delta read does not move it).
    """

    position: str | None = field(repr=False)
    kind: str | None = None
    through: datetime | None = None


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class AccountRecord(_Frozen):
    """A connected calendar account. Tokens and the client secret are in the vault, not here."""

    id: str
    vendor_id: str
    address: str
    display_name: str
    client_id: str
    authority: str | None
    registration_source: str
    state: AccountState
    state_changed_at: AwareDatetime
    last_sync_at: AwareDatetime | None
    removing: bool


class WatchedCalendar(_Frozen):
    """One calendar of an account. `position` is the vendor's opaque delta link or sync token."""

    account_id: str
    calendar_id: str
    name: str
    is_primary: bool
    watched: bool
    position: str | None
    position_kind: str | None
    synced_through: AwareDatetime | None


class SourceRef(_Frozen):
    """One account/calendar event that supplies a meeting."""

    account_id: str
    calendar_id: str
    event_id: str
    etag: str | None = None


class MeetingRecord(_Frozen):
    id: str
    ical_uid: str | None
    dedupe_key: str
    join_key: str
    start_utc: AwareDatetime
    end_utc: AwareDatetime
    title: str
    organiser_name: str
    organiser_address: str
    series_key: str | None
    platform: Platform
    join_url: str | None
    marked_for_recording: bool
    marked_by: MarkedBy
    skipped: bool
    remind_state: RemindState
    reminded_for_start_utc: AwareDatetime | None
    snooze_until: AwareDatetime | None
    updated_at: AwareDatetime
    sources: tuple[SourceRef, ...] = ()


class RuleRecord(_Frozen):
    id: str
    scope: RuleScope
    key: str
    action: RuleAction
    created_at: AwareDatetime


# --- What the calendar provider base class (design D2) and its vendors exchange. ---
# Fields that may hold a token, a secret or the user's data are left out of `repr`.


class VendorProblem(StrEnum):
    """A vendor's answer in neutral terms; vendors map their own codes to these."""

    ADMIN_CONSENT_REQUIRED = "admin_consent_required"
    BLOCKED_BY_POLICY = "blocked_by_policy"
    ACCESS_REVOKED = "access_revoked"
    POSITION_INVALID = "position_invalid"
    RATE_LIMITED = "rate_limited"
    UNREACHABLE = "unreachable"
    USER_CAP_REACHED = "user_cap_reached"
    """A shared app registration takes no more users."""
    OTHER = "other"


class ProviderProblem(Exception):
    """Raised inside a calendar provider; never carries the vendor's own text."""

    def __init__(self, problem: VendorProblem, retry_after: float | None = None) -> None:
        super().__init__(problem.value)
        self.problem = problem
        self.retry_after = retry_after


class Window(_Frozen):
    """The span of time a calendar read covers."""

    start: AwareDatetime
    end: AwareDatetime

    @model_validator(mode="after")
    def _ordered(self) -> Window:
        if self.end < self.start:
            raise ValueError("A window cannot end before it starts.")
        return self


@dataclass(frozen=True)
class SignInRequest:
    """The address to open in the browser, and what the caller keeps to finish the sign-in."""

    url: str = field(repr=False)
    verifier: str = field(repr=False)
    state: str = field(repr=False)


@dataclass(frozen=True)
class AuthorizationCodeGrant:
    code: str = field(repr=False)
    verifier: str = field(repr=False)
    redirect_uri: str


@dataclass(frozen=True)
class RefreshGrant:
    refresh_token: str = field(repr=False)


type Grant = AuthorizationCodeGrant | RefreshGrant


@dataclass(frozen=True)
class TokenResponse:
    access_token: str = field(repr=False)
    refresh_token: str | None = field(repr=False)
    expires_at: datetime
    id_token: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class StoredTokens:
    """An account's tokens as the vault holds them."""

    access_token: str | None = field(repr=False)
    refresh_token: str = field(repr=False)
    expires_at: datetime | None


@dataclass(frozen=True)
class AccountIdentity:
    address: str = field(repr=False)
    display_name: str = field(repr=False)


@dataclass(frozen=True)
class RawCalendar:
    """A calendar as a vendor hook reports it."""

    id: str
    name: str = field(repr=False)
    is_primary: bool = False


@dataclass(frozen=True)
class RawChanges:
    """One page of a calendar read, as a vendor hook returns it.

    `items` are the vendor's raw events (given one by one to `_to_event`); `removed_ids` are
    event ids the vendor reports deleted. `next_page` is an opaque cursor for the next page,
    passed back to the hook as its `position`; `position` is the vendor's new delta position,
    set on the last page.
    """

    items: Sequence[object] = ()
    removed_ids: Sequence[str] = ()
    next_page: str | None = field(default=None, repr=False)
    position: str | None = field(default=None, repr=False)


class EventStatus(StrEnum):
    CONFIRMED = "confirmed"
    TENTATIVE = "tentative"
    CANCELLED = "cancelled"


class ResponseStatus(StrEnum):
    """The user's own answer to an invitation; `UNKNOWN` when the vendor does not say."""

    ACCEPTED = "accepted"
    TENTATIVE = "tentative"
    DECLINED = "declined"
    NOT_ANSWERED = "not_answered"
    ORGANISER = "organiser"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class CalendarEvent:
    """One event as a vendor's `_to_event` hook reads it. Times must be aware.

    `join_url` is the vendor's structured online-meeting link, if it has one; `location` and
    `description` are free text searched for a link when it has not.
    """

    event_id: str
    start: datetime
    end: datetime
    title: str = field(default="", repr=False)
    ical_uid: str | None = None
    series_key: str | None = None
    etag: str | None = None
    all_day: bool = False
    status: EventStatus = EventStatus.CONFIRMED
    response: ResponseStatus = ResponseStatus.UNKNOWN
    organiser_name: str | None = field(default=None, repr=False)
    organiser_address: str | None = field(default=None, repr=False)
    join_url: str | None = field(default=None, repr=False)
    location: str | None = field(default=None, repr=False)
    description: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class SyncResult:
    """What one calendar read found.

    `full` means the read covered the whole window: the caller replaces the calendar's events.
    Otherwise `events` are upserts and `removed_event_ids` deletions. `position` is the next
    delta position, or None when there is none to keep.
    """

    events: list[SourceEvent]
    removed_event_ids: list[str]
    position: str | None = field(repr=False)
    full: bool


__all__ = [
    "AccountIdentity",
    "AccountRecord",
    "AccountState",
    "AuthorizationCodeGrant",
    "CalendarEvent",
    "CalendarInfo",
    "ChangeSummary",
    "EventStatus",
    "Grant",
    "MarkedBy",
    "MeetingRecord",
    "NewPosition",
    "Platform",
    "ProviderProblem",
    "RawCalendar",
    "RawChanges",
    "RefreshGrant",
    "RemindState",
    "ResponseStatus",
    "RuleAction",
    "RuleRecord",
    "RuleScope",
    "SignInRequest",
    "SourceEvent",
    "SourceRef",
    "StoredTokens",
    "SyncResult",
    "TokenResponse",
    "VendorProblem",
    "WatchedCalendar",
    "Window",
]
