"""How failures reach the UI, and what routes need to run.

Every failure is an `ApiError`, except a request that does not match its model: that keeps
FastAPI's `HTTPValidationError` shape, without anything the request held.

The routes that came before the calendar answer with the codes in `_TOLD` and the handlers
below (`unknown-vendor`, `store-locked`, ...). The calendar routes, and those that follow them,
are `CodedRoute`s and answer with the codes of design D8 instead (`unknown_vendor`,
`store_locked`, ...): see `_CODED`. Either way `code` is an open set of names.
"""

import logging
from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field

from scribe.core.calendar_accounts import (
    CalendarAccountService,
    SignInUnavailable,
    UnknownAccount,
    UnknownSignIn,
)
from scribe.core.meetings import MeetingNotFound, MeetingService, NoJoinUrl
from scribe.core.onboarding import UnknownStep
from scribe.core.ports import (
    DataBeingReplaced,
    DataUnavailable,
    StoreError,
    StoreLocked,
    StoreUnavailable,
)
from scribe.core.providers import (
    MissingFields,
    NotConfigured,
    UnknownVendor,
)
from scribe.core.registry import BuiltinRegistrationUnavailable, InvalidRegistration
from scribe.core.reminder_settings import InvalidLeadTime, ReminderSettings
from scribe.core.rules import NO_KEY, InvalidRule, NoRuleKey, RuleNotFound, RuleService
from scribe.jobs.runner import JobFinished, JobNotFound
from scribe.notifications.service import UnknownAction, UnknownCategory, UnknownNotice
from scribe.secrets.vault import SecretRejected
from scribe.server.services import Services
from scribe.server.wording import data_problem
from scribe.storage.files import FileStore
from scribe.storage.wipe import DeleteRefused

log = logging.getLogger(__name__)


class ApiError(BaseModel):
    code: str = Field(
        description=(
            "What went wrong, for the UI to branch on. An open set: codes are added over time, "
            "and a client treats a code it does not know as a generic failure and shows `detail`."
        )
    )
    detail: str
    """Safe to show to the user."""
    missing: list[str] = []


class HTTPValidationError(BaseModel):
    """Stands for FastAPI's own 422 body (`_invalid_request`: `detail` is a list of
    `{type, loc, msg}`). Only its name matters: in the OpenAPI document FastAPI's definition of
    `HTTPValidationError` replaces this model, so its fields are not what the schema shows."""

    detail: list[Any]


CODED_OR_INVALID: dict[int | str, dict[str, Any]] = {422: {"model": ApiError | HTTPValidationError}}
"""For a route that answers a coded 422 (`invalid_range`, `missing_registration`, ...) and, for
a request that does not match its model, the `HTTPValidationError` shape: the schema says
`ApiError | HTTPValidationError`."""

ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    409: {"model": ApiError},
    503: {"model": ApiError},
}
"""For `APIRouter(responses=...)`, so that the UI's types include the error."""


class OpenFailed(Exception):
    """The system browser could not open an address. The message is fixed and never holds it:
    for the setup guide the UI shows the (public) address to copy instead."""

    def __init__(
        self,
        message: str = "The browser could not be opened. Copy the address and open it by hand.",
    ) -> None:
        super().__init__(message)


class InvalidRange(ValueError):
    """The agenda's range is not a forward range of at most 31 days. The message is fixed."""


class ServicesUnavailable(Exception):
    """A route cannot run. The message is safe to show."""


def require_services(request: Request) -> Services:
    services: Services | None = request.app.state.services
    if services is None:
        raise ServicesUnavailable("The app is not ready to do this.")
    return services


def require_calendar_accounts(
    services: Annotated[Services, Depends(require_services)],
) -> CalendarAccountService:
    """The calendar account service; `services_unavailable` until the app is wired with one."""
    if services.calendar_accounts is None:
        raise ServicesUnavailable("Calendar accounts are not available yet.")
    return services.calendar_accounts


def _require[T](service: T | None, what: str) -> T:
    if service is None:
        raise ServicesUnavailable(f"{what} are not available yet.")
    return service


def require_meetings(
    services: Annotated[Services, Depends(require_services)],
) -> MeetingService:
    """The agenda and meeting service; `services_unavailable` until the app is wired with one."""
    return _require(services.meetings, "Meetings")


def require_rules(services: Annotated[Services, Depends(require_services)]) -> RuleService:
    """The rule service; `services_unavailable` until the app is wired with one."""
    return _require(services.rules, "Rules")


def require_reminder_settings(
    services: Annotated[Services, Depends(require_services)],
) -> ReminderSettings:
    """The reminder settings; `services_unavailable` until the app is wired with them."""
    return _require(services.reminder_settings, "Reminder settings")


def require_files(services: Annotated[Services, Depends(require_services)]) -> FileStore:
    if services.files is None:
        raise ServicesUnavailable("Files cannot be used because there is no data folder.")
    return services.files


def _response(
    status: int, code: str, detail: str, missing: list[str] | None = None
) -> JSONResponse:
    error = ApiError(code=code, detail=detail, missing=missing or [])
    return JSONResponse(error.model_dump(), status_code=status)


def _invalid_request(request: Request, error: Exception) -> JSONResponse:
    # `input`, `ctx` and some of pydantic's messages repeat what was sent, which may be a secret.
    assert isinstance(error, RequestValidationError)
    detail = [
        {
            "type": item["type"],
            "loc": item["loc"],
            "msg": "Field required" if item["type"] == "missing" else "Invalid value",
        }
        for item in error.errors()
    ]
    return JSONResponse({"detail": detail}, status_code=422)


def _data_detail(request: Request, error: Exception) -> str:
    """What the user is told about unusable data. The error carries the technical reason,
    which is for the log and not for the user."""
    log.warning("%s", error)
    services: Services | None = request.app.state.services
    problem = data_problem(services) if services else None
    return problem or "Your data cannot be used at the moment. Try again."


def _data_unavailable(request: Request, error: Exception) -> JSONResponse:
    return _response(409, "data-unavailable", _data_detail(request, error))


def _store_failed(request: Request, error: Exception) -> JSONResponse:
    if isinstance(error, StoreLocked):
        code = "store-locked"
    elif isinstance(error, StoreUnavailable):
        code = "store-unavailable"
    else:
        code = "store-failed"
    return _response(503, code, str(error))


def _services_unavailable(request: Request, error: Exception) -> JSONResponse:
    return _response(503, "services-unavailable", str(error))


def _delete_refused(request: Request, error: Exception) -> JSONResponse:
    return _response(409, "delete-refused", str(error))


def _missing_fields(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, MissingFields)
    return _response(422, "missing-fields", str(error), error.fields)


# Errors whose own message is what the user is told.
_TOLD: dict[type[Exception], tuple[int, str]] = {
    UnknownVendor: (404, "unknown-vendor"),
    UnknownStep: (404, "unknown-step"),
    NotConfigured: (409, "not-configured"),
    DataBeingReplaced: (409, "data-busy"),
    JobNotFound: (404, "unknown-job"),
    UnknownCategory: (404, "unknown-category"),
    UnknownNotice: (404, "unknown-notice"),
    UnknownAction: (404, "unknown-action"),
    JobFinished: (409, "job-finished"),
    SecretRejected: (422, "secret-rejected"),
}


def _told(request: Request, error: Exception) -> JSONResponse:
    # By `isinstance`: a subclass reaches this handler too.
    status, code = next(told for kind, told in _TOLD.items() if isinstance(error, kind))
    return _response(status, code, str(error))


# The core errors of `CodedRoute`s: (kind, status, code, fixed detail). Checked in order, by
# `isinstance`; a detail of None means the error's own message, which these kinds keep safe to
# show (never a value, a secret or vendor text).
_CODED: tuple[tuple[type[Exception], int, str, str | None], ...] = (
    (UnknownVendor, 404, "unknown_vendor", None),
    (UnknownAccount, 404, "unknown_account", None),
    (UnknownSignIn, 404, "unknown_sign_in", None),
    (MeetingNotFound, 404, "unknown_meeting", "This meeting is no longer in the agenda."),
    (NoJoinUrl, 404, "no_join_url", "This meeting has no link to join."),
    (RuleNotFound, 404, "unknown_rule", "This rule no longer exists."),
    (InvalidRule, 422, "invalid_rule", None),
    (NoRuleKey, 422, "no_rule_key", NO_KEY),
    (InvalidLeadTime, 422, "invalid_lead_time", None),
    (InvalidRange, 422, "invalid_range", None),
    (InvalidRegistration, 422, "invalid_registration", None),
    (BuiltinRegistrationUnavailable, 409, "builtin_registration_unavailable", None),
    (DataBeingReplaced, 409, "data_busy", None),
    (StoreLocked, 503, "store_locked", None),
    (StoreUnavailable, 503, "store_unavailable", None),
    (StoreError, 503, "store_failed", None),
    (ServicesUnavailable, 503, "services_unavailable", None),
    (OpenFailed, 503, "open_failed", None),
    (SignInUnavailable, 503, "sign_in_unavailable", None),
)
_CODED_FALLBACK = "This could not be done. Try again."


def coded_response(request: Request, error: Exception) -> JSONResponse | None:
    """The D8-coded answer to a core error, or None for an error that is not one of them."""
    if isinstance(error, MissingFields):
        return _response(422, "missing_registration", str(error), error.fields)
    if isinstance(error, DataUnavailable):
        return _response(409, "data_unavailable", _data_detail(request, error))
    for kind, status, code, detail in _CODED:
        if isinstance(error, kind):
            return _response(status, code, detail or str(error) or _CODED_FALLBACK)
    return None


class CodedRoute(APIRoute):
    """A route whose core errors are answered with the codes of design D8 (`coded_response`).
    Any other error reaches the app's handlers, as for any route.
    """

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def coded(request: Request) -> Response:
            try:
                return await handler(request)
            except Exception as error:
                response = coded_response(request, error)
                if response is None:
                    raise
                return response

        return coded


def add_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(MissingFields, _missing_fields)
    for kind in _TOLD:
        app.add_exception_handler(kind, _told)
    app.add_exception_handler(RequestValidationError, _invalid_request)
    app.add_exception_handler(DeleteRefused, _delete_refused)
    app.add_exception_handler(DataUnavailable, _data_unavailable)
    app.add_exception_handler(StoreError, _store_failed)
    app.add_exception_handler(ServicesUnavailable, _services_unavailable)
