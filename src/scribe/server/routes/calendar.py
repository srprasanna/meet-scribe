"""Calendar vendors, accounts, sign-ins, the choice of calendars, and the setup guide (D8).

A thin layer over `scribe.core.calendar_accounts`. Reading or writing a secret can wait for the
user to unlock the keyring, and listing calendars asks the vendor, so every route is a plain
function, which FastAPI runs in a thread. Every route is a `CodedRoute`: core errors are
answered with the codes of design D8.

No response holds a token, a client secret (it is shown masked), a delta position or vendor
text, and no error repeats anything from a request. Nothing here logs: the core logs ids and
code names only.
"""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from pydantic import AwareDatetime, BaseModel, Field, SecretStr

from scribe.core.calendar_accounts import (
    AccountView,
    CalendarAccountService,
    MaskedRegistration,
    SignInSession,
    SignInStatus,
)
from scribe.core.calendar_links import SETUP_GUIDE_URL
from scribe.core.calendar_states import STATE_TEXT
from scribe.core.calendar_types import AccountState, WatchedCalendar
from scribe.core.registry import ProviderKind, VendorDeclaration
from scribe.server.errors import (
    ApiError,
    CodedRoute,
    OpenFailed,
    require_calendar_accounts,
    require_services,
)
from scribe.server.routes.providers import FieldInfo, field_infos, hide_keys
from scribe.server.services import Services

_ERRORS: dict[int | str, dict[str, Any]] = {
    status: {"model": ApiError} for status in (404, 409, 503)
}
# A coded 422 (`missing_registration`, `invalid_registration`) only where a registration is
# checked; elsewhere 422 keeps FastAPI's `HTTPValidationError`. On `startCalendarSignIn` a body
# that does not match its model still answers in that shape, which the schema cannot also say.
_REGISTRATION_ERRORS: dict[int | str, dict[str, Any]] = {422: {"model": ApiError}}

router = APIRouter(prefix="/calendar", route_class=CodedRoute, responses=_ERRORS)

Running = Annotated[Services, Depends(require_services)]
Accounts = Annotated[CalendarAccountService, Depends(require_calendar_accounts)]

# What the user is told about a sign-in that ended without an account. A failure that is an
# account state is told with that state's text (`STATE_TEXT`). Fixed texts: never vendor text.
_SIGN_IN_TEXT: dict[str, str] = {
    "sign_in_cancelled": "Sign-in was cancelled. No account was added.",
    "sign_in_timeout": "Sign-in did not finish within 10 minutes. No account was added.",
    "sign_in_failed": (
        "Sign-in did not succeed. Check the app registration values, then try again."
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


class CalendarVendorInfo(BaseModel):
    id: str
    name: str
    capabilities: list[str]
    registration: list[FieldInfo]
    """The app registration values the user gives to sign in."""
    builtin_registration: bool
    """The app has a registration of its own: the user's values are then optional."""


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
    registration: RegistrationInfo


class AccountList(BaseModel):
    accounts: list[AccountInfo]


class SignInStart(BaseModel):
    vendor_id: str
    values: Annotated[dict[str, SecretStr], Field(default_factory=dict), hide_keys]
    """The app registration values by field id. A blank value is no value."""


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


def calendar_vendors(services: Services) -> list[VendorDeclaration]:
    """The vendors whose accounts sign in, in the registry's order."""
    return [v for v in services.registry.vendors(ProviderKind.CALENDAR) if v.sign_in is not None]


def _vendor(vendor: VendorDeclaration) -> CalendarVendorInfo:
    assert vendor.sign_in is not None
    return CalendarVendorInfo(
        id=vendor.id,
        name=vendor.name,
        capabilities=list(vendor.capabilities),
        registration=field_infos(vendor.sign_in.registration),
        builtin_registration=vendor.sign_in.default_registration is not None,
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
        registration=registration,
    )


def _started(session: SignInSession) -> SignInStarted:
    return SignInStarted(id=session.id, url=session.url, opened=session.opened)


def _status(status: SignInStatus) -> SignInStatusInfo:
    detail: str | None = None
    if status.state in ("failed", "cancelled"):
        if status.failure is not None:
            detail = STATE_TEXT[status.failure]
        else:
            detail = _SIGN_IN_TEXT.get(status.code or "", _SIGN_IN_FALLBACK)
    return SignInStatusInfo(
        state=status.state,
        code=status.code,
        detail=detail,
        account_id=status.account.id if status.account is not None else None,
    )


def _calendar(calendar: WatchedCalendar) -> CalendarInfo:
    return CalendarInfo(
        id=calendar.calendar_id,
        name=calendar.name,
        primary=calendar.is_primary,
        watched=calendar.watched,
    )


@router.get("/vendors", operation_id="calendarVendors")
def list_vendors(services: Running) -> CalendarVendorList:
    return CalendarVendorList(vendors=[_vendor(v) for v in calendar_vendors(services)])


@router.get("/accounts", operation_id="calendarAccounts")
def list_accounts(service: Accounts) -> AccountList:
    views = service.accounts()
    masked = service.masked_registrations()
    # An account added between the two reads is listed the next time.
    return AccountList(
        accounts=[_account(view, masked[view.id]) for view in views if view.id in masked]
    )


@router.post("/sign-ins", operation_id="startCalendarSignIn", responses=_REGISTRATION_ERRORS)
def start_sign_in(body: SignInStart, service: Accounts) -> SignInStarted:
    values = {key: value.get_secret_value() for key, value in body.values.items()}
    return _started(service.begin_sign_in(body.vendor_id, values))


@router.get("/sign-ins/{sign_in_id}", operation_id="calendarSignInStatus")
def sign_in_status(sign_in_id: str, service: Accounts) -> SignInStatusInfo:
    return _status(service.sign_in_status(sign_in_id))


@router.delete("/sign-ins/{sign_in_id}", operation_id="cancelCalendarSignIn", status_code=204)
def cancel_sign_in(sign_in_id: str, service: Accounts) -> None:
    service.cancel_sign_in(sign_in_id)


@router.post(
    "/accounts/{account_id}/reconnect",
    operation_id="reconnectCalendarAccount",
    responses=_REGISTRATION_ERRORS,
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
