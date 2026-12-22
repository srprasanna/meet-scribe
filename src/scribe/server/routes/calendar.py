"""Calendar vendors, accounts, sign-ins, the choice of calendars, the setup guide, the agenda,
meetings, rules and the reminder lead time (D8).

A thin layer over `scribe.core.calendar_accounts`. Reading or writing a secret can wait for the
user to unlock the keyring, and listing calendars asks the vendor, so every route is a plain
function, which FastAPI runs in a thread. Every route is a `CodedRoute`: core errors are
answered with the codes of design D8.

No response holds a token, a client secret (the user's own is shown masked), a delta position or
vendor text, and no error repeats anything from a request. A built-in registration's client ID is
only in the vendor's sign-in address (sign-in and reconnect), its secret nowhere. The agenda says
whether a meeting has a link to join, never the link: the join route reads it from the store when it
is called and opens it, and answers nothing. Who set a mark stays in the core (a clear is not a
mark, and is not told).
Nothing here logs: the core logs ids and code names only.
"""

from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime, BaseModel, Field, SecretStr, StrictBool, StrictInt

from scribe.core.builtin_registrations import BuiltinRegistrations
from scribe.core.calendar_accounts import (
    AccountView,
    CalendarAccountService,
    MaskedRegistration,
    SignInSession,
    SignInStatus,
)
from scribe.core.calendar_links import SETUP_GUIDE_URL
from scribe.core.calendar_states import state_text
from scribe.core.calendar_sync import WINDOW_DAYS
from scribe.core.calendar_types import (
    AccountState,
    Platform,
    RuleAction,
    RuleRecord,
    RuleScope,
    WatchedCalendar,
)
from scribe.core.meetings import AgendaItem, MeetingService
from scribe.core.registry import ProviderKind, VendorDeclaration
from scribe.core.reminder_settings import ReminderSettings
from scribe.core.rules import RuleService
from scribe.server.errors import (
    CODED_OR_INVALID,
    ApiError,
    CodedRoute,
    InvalidRange,
    OpenFailed,
    require_calendar_accounts,
    require_meetings,
    require_reminder_settings,
    require_rules,
    require_services,
)
from scribe.server.routes.providers import FieldInfo, field_infos, hide_keys
from scribe.server.services import Services

_ERRORS: dict[int | str, dict[str, Any]] = {
    status: {"model": ApiError} for status in (404, 409, 503)
}
# A coded 422 (`missing_registration`, `invalid_registration`, `invalid_range`, ...) only where
# a value is checked by the core; a request that does not match its model answers in FastAPI's
# `HTTPValidationError` shape, so such a route says both (`CODED_OR_INVALID`).

router = APIRouter(prefix="/calendar", route_class=CodedRoute, responses=_ERRORS)
settings_router = APIRouter(prefix="/settings", route_class=CodedRoute, responses=_ERRORS)

Running = Annotated[Services, Depends(require_services)]
Accounts = Annotated[CalendarAccountService, Depends(require_calendar_accounts)]
Meetings = Annotated[MeetingService, Depends(require_meetings)]
Rules = Annotated[RuleService, Depends(require_rules)]
ReminderLead = Annotated[ReminderSettings, Depends(require_reminder_settings)]

MAX_AGENDA_DAYS = 31
"""Elapsed time: 744 hours, so a range across a clock change may cover 31 local days and more."""
_EARLIEST = datetime(1970, 1, 1, tzinfo=UTC)
_LATEST = datetime(9000, 1, 1, tzinfo=UTC)
_BAD_RANGE = "The agenda range must end after it starts and cover at most 31 days."
_JOIN_FAILED = "The meeting link did not open. Open the meeting from your calendar instead."

# What the user is told about a sign-in that ended without an account. A failure that is an
# account state is told with that state's text (`state_text`). Fixed texts: never vendor text.
_SIGN_IN_TEXT: dict[str, str] = {
    "sign_in_cancelled": "Sign-in was cancelled. No account was added.",
    "sign_in_timeout": "Sign-in did not finish within 10 minutes. No account was added.",
    "sign_in_failed": (
        "Sign-in did not succeed. Check the app registration values, then try again."
    ),
    "registration_full": (
        "Meet Scribe's shared Google registration is full. "
        "Use your own app registration to connect."
    ),
    "different_account": (
        "You signed in to a different account. Nothing was changed: sign in as the account "
        "you are reconnecting."
    ),
    "store_locked": "The credential store is locked. Unlock it, then sign in again.",
    "store_unavailable": "No credential store is available, so the account was not added.",
    "store_failed": "The sign-in could not be stored. No account was added. Try again.",
    "data_unavailable": "Your data cannot be used at the moment. No account was added.",
}
_SIGN_IN_FALLBACK = "Sign-in did not succeed. No account was added."
_BUILTIN_SIGN_IN_FAILED = (
    "Could not sign in with Meet Scribe's registration. "
    "Try again, or use your own app registration."
)


class CalendarVendorInfo(BaseModel):
    id: str
    name: str
    capabilities: list[str]
    registration: list[FieldInfo]
    """The app registration values the user gives to sign in."""
    builtin_registration: bool
    """This build has a registration of its own for the vendor: the default when signing in."""
    builtin_warns_unverified: bool
    """Signing in with the built-in registration may show Google's unverified-app warning."""


class CalendarVendorList(BaseModel):
    vendors: list[CalendarVendorInfo]


class RegistrationInfo(BaseModel):
    client_id: str
    authority: str | None
    client_secret: str | None
    """Masked (`••••` and the last 4 characters, or all dots for a short one). None when none
    is stored or it cannot be read just now."""


class AccountInfo(BaseModel):
    id: str
    vendor_id: str
    address: str
    display_name: str
    state: AccountState
    state_text: str
    """The plain explanation and next step for `state`."""
    last_sync_at: AwareDatetime | None
    removing: bool
    """A removal began and did not finish: removing it again finishes the job."""
    calendars_unreachable: bool
    missing_calendars: list[str]
    """Watched calendars the vendor no longer has, dropped since calendars were last chosen."""
    registration_source: Literal["own", "builtin"]
    """Whose app registration the account signs in with."""
    registration: RegistrationInfo
    """The user's own registration values; empty for a built-in account."""


class AccountList(BaseModel):
    accounts: list[AccountInfo]


class SignInStart(BaseModel):
    vendor_id: str
    values: Annotated[dict[str, SecretStr], Field(default_factory=dict), hide_keys]
    """The app registration values by field id. A blank value is no value."""
    use_own_registration: StrictBool = False
    """Sign in with the values given instead of the built-in registration, which takes none."""


class SignInStarted(BaseModel):
    id: str
    url: str
    """The vendor's sign-in page, for the user to open by hand when `opened` is false."""
    opened: bool
    """Whether the system browser opened it."""


class SignInStatusInfo(BaseModel):
    state: Literal["waiting", "done", "failed", "cancelled"]
    code: str | None
    """For `failed` and `cancelled`: an error code (open set, as `ApiError.code`)."""
    detail: str | None
    """For `failed` and `cancelled`: what the user is told."""
    account_id: str | None
    """For `done`: the account signed in to."""


class CalendarInfo(BaseModel):
    id: str
    name: str
    primary: bool
    watched: bool


class CalendarList(BaseModel):
    calendars: list[CalendarInfo]


class CalendarChoice(BaseModel):
    watched: list[str]
    """The ids of the calendars to watch; every other one of the account is not watched."""


class AgendaItemInfo(BaseModel):
    id: str
    title: str
    """Plain text from the calendar: show it as text, never as markup."""
    start: AwareDatetime
    end: AwareDatetime
    platform: Platform
    join_available: bool
    """The meeting has a link the join route opens. The link itself is never sent."""
    account_addresses: list[str]
    """The accounts the meeting came through."""
    marked_for_recording: bool
    skipped: bool
    rule: RuleAction | None
    """The action of the rule that applies (a series rule before an organiser's), or None."""


class AgendaList(BaseModel):
    items: list[AgendaItemInfo]
    """Ordered by start, then id."""


class MeetingChoice(BaseModel):
    value: StrictBool


class RuleInfo(BaseModel):
    id: str
    scope: RuleScope
    key: str
    """A series' key, or an organiser's address in lower case."""
    action: RuleAction
    created_at: AwareDatetime
    label: str | None
    """A readable name, worked out when the rule is listed or made and never stored: an organiser
    rule's address; a series rule's the title of the latest meeting of that series still stored,
    or None when none is. A title is the user's own text of any length: the UI must bound it and
    render it as text, never as markup. It is not sanitised: a series title may hold control or
    bidi characters."""


class RuleList(BaseModel):
    rules: list[RuleInfo]
    """Oldest first."""


class MeetingRuleCreate(BaseModel):
    """The rule's key is the meeting's own, resolved by the core: it is not sent."""

    scope: RuleScope
    action: RuleAction


class RuleCreate(BaseModel):
    scope: RuleScope
    key: str
    """1 to 512 characters, with no control or invisible character."""
    action: RuleAction


class ReminderSettingsInfo(BaseModel):
    lead_minutes: int
    """Whole minutes from 0 to 60 before a meeting that its reminder is shown; 2 by default."""


class ReminderSettingsChange(BaseModel):
    lead_minutes: StrictInt
    """A whole number of minutes from 0 to 60; anything else is refused."""


def calendar_vendors(services: Services) -> list[VendorDeclaration]:
    """The vendors whose accounts sign in, in the registry's order."""
    return [v for v in services.registry.vendors(ProviderKind.CALENDAR) if v.sign_in is not None]


def _vendor(vendor: VendorDeclaration, builtins: BuiltinRegistrations) -> CalendarVendorInfo:
    assert vendor.sign_in is not None
    return CalendarVendorInfo(
        id=vendor.id,
        name=vendor.name,
        capabilities=list(vendor.capabilities),
        registration=field_infos(vendor.sign_in.registration),
        builtin_registration=builtins.for_vendor(vendor.id) is not None,
        builtin_warns_unverified=builtins.warns_unverified(vendor.id),
    )


def _account(view: AccountView, masked: MaskedRegistration) -> AccountInfo:
    registration = RegistrationInfo(
        client_id=masked.client_id,
        authority=masked.authority,
        client_secret=masked.client_secret,
    )
    return AccountInfo(
        id=view.id,
        vendor_id=view.vendor_id,
        address=view.address,
        display_name=view.display_name,
        state=view.state,
        state_text=view.state_text,
        last_sync_at=view.last_sync_at,
        removing=view.removing,
        calendars_unreachable=view.calendars_unreachable,
        missing_calendars=list(view.missing_calendars),
        registration_source=view.registration_source,
        registration=registration,
    )


def _started(session: SignInSession) -> SignInStarted:
    return SignInStarted(id=session.id, url=session.url, opened=session.opened)


def _status(status: SignInStatus) -> SignInStatusInfo:
    detail: str | None = None
    if status.state in ("failed", "cancelled"):
        if status.failure is not None:
            detail = state_text(status.failure, status.source)
        elif status.code == "sign_in_failed" and status.source == "builtin":
            detail = _BUILTIN_SIGN_IN_FAILED
        else:
            detail = _SIGN_IN_TEXT.get(status.code or "", _SIGN_IN_FALLBACK)
    return SignInStatusInfo(
        state=status.state,
        code=status.code,
        detail=detail,
        account_id=status.account.id if status.account is not None else None,
    )


def _agenda_item(item: AgendaItem) -> AgendaItemInfo:
    meeting = item.meeting
    return AgendaItemInfo(
        id=meeting.id,
        title=meeting.title,
        start=meeting.start_utc,
        end=meeting.end_utc,
        platform=meeting.platform,
        join_available=bool(meeting.join_url and meeting.join_url.strip()),
        account_addresses=list(item.account_addresses),
        marked_for_recording=meeting.marked_for_recording,
        skipped=meeting.skipped,
        rule=item.rule,
    )


def _rule(rule: RuleRecord, label: str | None) -> RuleInfo:
    return RuleInfo(
        id=rule.id,
        scope=rule.scope,
        key=rule.key,
        action=rule.action,
        created_at=rule.created_at,
        label=label,
    )


def _rules(service: RuleService, found: list[RuleRecord]) -> list[RuleInfo]:
    labels = service.labels(found)
    return [_rule(rule, labels.get(rule.id)) for rule in found]


def _instant(moment: datetime) -> datetime:
    """The moment in UTC. Raises `InvalidRange` for one outside 1970..9000 (or one that cannot
    be converted, as year 1 at +14:00), which no meeting is near."""
    try:
        utc = moment.astimezone(UTC)
    except OverflowError:
        raise InvalidRange(_BAD_RANGE) from None
    if not _EARLIEST <= utc < _LATEST:
        raise InvalidRange(_BAD_RANGE)
    return utc


def _local_midnight(day: date) -> datetime:
    return datetime.combine(day, time.min).astimezone()


def _default_window(now: datetime) -> tuple[datetime, datetime]:
    """The start of today in the user's time zone, and 14 days (WINDOW_DAYS) later."""
    today = now.astimezone().date()
    return _local_midnight(today), _local_midnight(today + timedelta(days=WINDOW_DAYS))


def _calendar(calendar: WatchedCalendar) -> CalendarInfo:
    return CalendarInfo(
        id=calendar.calendar_id,
        name=calendar.name,
        primary=calendar.is_primary,
        watched=calendar.watched,
    )


@router.get("/vendors", operation_id="calendarVendors")
def list_vendors(services: Running) -> CalendarVendorList:
    return CalendarVendorList(
        vendors=[_vendor(v, services.builtins) for v in calendar_vendors(services)]
    )


@router.get("/accounts", operation_id="calendarAccounts")
def list_accounts(service: Accounts) -> AccountList:
    views = service.accounts()
    masked = service.masked_registrations()
    # An account added between the two reads is listed the next time.
    return AccountList(
        accounts=[_account(view, masked[view.id]) for view in views if view.id in masked]
    )


@router.post("/sign-ins", operation_id="startCalendarSignIn", responses=CODED_OR_INVALID)
def start_sign_in(body: SignInStart, service: Accounts) -> SignInStarted:
    values = {key: value.get_secret_value() for key, value in body.values.items()}
    session = service.begin_sign_in(
        body.vendor_id, values, use_own_registration=body.use_own_registration
    )
    return _started(session)


@router.get("/sign-ins/{sign_in_id}", operation_id="calendarSignInStatus")
def sign_in_status(sign_in_id: str, service: Accounts) -> SignInStatusInfo:
    return _status(service.sign_in_status(sign_in_id))


@router.delete("/sign-ins/{sign_in_id}", operation_id="cancelCalendarSignIn", status_code=204)
def cancel_sign_in(sign_in_id: str, service: Accounts) -> None:
    service.cancel_sign_in(sign_in_id)


@router.post(
    "/accounts/{account_id}/reconnect",
    operation_id="reconnectCalendarAccount",
    responses=CODED_OR_INVALID,
)
def reconnect(account_id: str, service: Accounts) -> SignInStarted:
    return _started(service.reconnect(account_id))


@router.delete("/accounts/{account_id}", operation_id="removeCalendarAccount", status_code=204)
def remove_account(account_id: str, service: Accounts) -> None:
    service.remove(account_id)


@router.get("/accounts/{account_id}/calendars", operation_id="accountCalendars")
def list_calendars(account_id: str, service: Accounts) -> CalendarList:
    return CalendarList(calendars=[_calendar(c) for c in service.calendars(account_id)])


@router.put("/accounts/{account_id}/calendars", operation_id="watchCalendars", status_code=204)
def watch_calendars(account_id: str, choice: CalendarChoice, service: Accounts) -> None:
    service.watch(account_id, choice.watched)


@router.post("/setup-guide/open", operation_id="openSetupGuide", status_code=204)
def open_setup_guide(services: Running) -> None:
    """Opens the calendar setup guide, and only it, in the system browser. Takes no address:
    anything sent with the request is ignored."""
    try:
        services.url_opener.open(SETUP_GUIDE_URL)
    except OSError, ValueError:
        raise OpenFailed from None


@router.get("/agenda", operation_id="calendarAgenda", responses=CODED_OR_INVALID)
def agenda(
    meetings: Meetings,
    services: Running,
    start: Annotated[AwareDatetime | None, Query(alias="from")] = None,
    end: Annotated[AwareDatetime | None, Query(alias="to")] = None,
) -> AgendaList:
    """The meetings overlapping [from, to), each time with its offset. Without them the window
    is today (from the start of the user's day) and the 14 days after it. A window that is
    empty or longer than 31 days is `invalid_range`."""
    first, last = _default_window(services.clock())
    if start is not None:
        first = _instant(start)
        last = _instant(end) if end is not None else first + timedelta(days=WINDOW_DAYS)
    elif end is not None:
        last = _instant(end)
    if last <= first or last - first > timedelta(days=MAX_AGENDA_DAYS):
        raise InvalidRange(_BAD_RANGE)
    return AgendaList(items=[_agenda_item(item) for item in meetings.agenda(first, last)])


@router.put("/meetings/{meeting_id}/mark", operation_id="markMeeting", status_code=204)
def mark_meeting(meeting_id: str, choice: MeetingChoice, meetings: Meetings) -> None:
    """Marks the meeting for recording, or clears the mark. Nothing is recorded. Clearing a
    meeting that is not marked changes nothing."""
    meetings.mark(meeting_id, choice.value)


@router.put("/meetings/{meeting_id}/skip", operation_id="skipMeeting", status_code=204)
def skip_meeting(meeting_id: str, choice: MeetingChoice, meetings: Meetings) -> None:
    meetings.skip(meeting_id, choice.value)


@router.post("/meetings/{meeting_id}/join", operation_id="joinMeeting", status_code=204)
def join_meeting(meeting_id: str, meetings: Meetings, services: Running) -> None:
    """Opens the meeting's link in the system browser. It takes no address, and does not mark
    the meeting. Answers `no_join_url` for a meeting without a link."""
    url = meetings.join_url(meeting_id)
    try:
        services.url_opener.open(url)
    except OSError, ValueError:
        raise OpenFailed(_JOIN_FAILED) from None


@router.get("/rules", operation_id="calendarRules")
def list_rules(rules: Rules) -> RuleList:
    return RuleList(rules=_rules(rules, rules.list()))


@router.post(
    "/rules", operation_id="createCalendarRule", status_code=201, responses=CODED_OR_INVALID
)
def create_rule(body: RuleCreate, rules: Rules) -> RuleInfo:
    """The one way a rule is made, including auto-record. A rule for a scope and key that has
    one replaces it."""
    return _rules(rules, [rules.create(body.scope, body.key, body.action)])[0]


@router.post(
    "/meetings/{meeting_id}/rules",
    operation_id="createMeetingRule",
    status_code=201,
    responses=CODED_OR_INVALID,
)
def create_meeting_rule(meeting_id: str, body: MeetingRuleCreate, rules: Rules) -> RuleInfo:
    """Makes a rule for the meeting's series or organiser; the core takes the key from the
    meeting, so none is sent. A rule for that scope and key that has one replaces it. A meeting
    with no series key or no organiser address is `no_rule_key`, a meeting that is gone
    `unknown_meeting`."""
    return _rules(rules, [rules.create_for_meeting(meeting_id, body.scope, body.action)])[0]


@router.delete("/rules/{rule_id}", operation_id="deleteCalendarRule", status_code=204)
def delete_rule(rule_id: str, rules: Rules) -> None:
    rules.delete(rule_id)


@settings_router.get("/reminders", operation_id="reminderSettings")
def get_reminder_settings(settings: ReminderLead) -> ReminderSettingsInfo:
    return ReminderSettingsInfo(lead_minutes=settings.lead_minutes())


@settings_router.put("/reminders", operation_id="saveReminderSettings", responses=CODED_OR_INVALID)
def save_reminder_settings(
    change: ReminderSettingsChange, settings: ReminderLead
) -> ReminderSettingsInfo:
    settings.set_lead_minutes(change.lead_minutes)
    return ReminderSettingsInfo(lead_minutes=settings.lead_minutes())
