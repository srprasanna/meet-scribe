"""Calendar domain types (design D5): what the core and the store exchange.

These are not table definitions: renaming a column must not change them. Every datetime is aware
and in UTC. Titles, addresses and join URLs are the user's data and are never logged.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, ConfigDict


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
    USER = "user"
    RULE = "rule"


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


__all__ = [
    "AccountRecord",
    "AccountState",
    "CalendarInfo",
    "ChangeSummary",
    "MarkedBy",
    "MeetingRecord",
    "Platform",
    "RemindState",
    "RuleAction",
    "RuleRecord",
    "RuleScope",
    "SourceEvent",
    "SourceRef",
    "WatchedCalendar",
]
