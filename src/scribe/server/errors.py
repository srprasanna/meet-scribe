"""How failures reach the UI, and what routes need to run.

Every failure is an `ApiError`, except a request that does not match its model: that keeps
FastAPI's `HTTPValidationError` shape, without anything the request held.
"""

import logging
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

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
from scribe.jobs.runner import JobFinished, JobNotFound
from scribe.notifications.service import UnknownAction, UnknownCategory, UnknownNotice
from scribe.secrets.vault import SecretRejected
from scribe.server.services import Services
from scribe.server.wording import data_problem
from scribe.storage.files import FileStore
from scribe.storage.wipe import DeleteRefused

log = logging.getLogger(__name__)


class ApiError(BaseModel):
    code: str
    detail: str
    """Safe to show to the user."""
    missing: list[str] = []


ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    409: {"model": ApiError},
    503: {"model": ApiError},
}
"""For `APIRouter(responses=...)`, so that the UI's types include the error."""


class ServicesUnavailable(Exception):
    """A route cannot run. The message is safe to show."""


def require_services(request: Request) -> Services:
    services: Services | None = request.app.state.services
    if services is None:
        raise ServicesUnavailable("The app is not ready to do this.")
    return services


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


def _data_unavailable(request: Request, error: Exception) -> JSONResponse:
    # The error carries the technical reason, which is for the log and not for the user.
    log.warning("%s", error)
    services: Services | None = request.app.state.services
    problem = data_problem(services) if services else None
    return _response(
        409, "data-unavailable", problem or "Your data cannot be used at the moment. Try again."
    )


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


def add_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(MissingFields, _missing_fields)
    for kind in _TOLD:
        app.add_exception_handler(kind, _told)
    app.add_exception_handler(RequestValidationError, _invalid_request)
    app.add_exception_handler(DeleteRefused, _delete_refused)
    app.add_exception_handler(DataUnavailable, _data_unavailable)
    app.add_exception_handler(StoreError, _store_failed)
    app.add_exception_handler(ServicesUnavailable, _services_unavailable)
