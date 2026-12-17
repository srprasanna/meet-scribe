"""When to check for updates, what a check found, and whether an install may go ahead."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, StrictBool

from scribe.core.datadir import InstallType
from scribe.core.updates import AvailableUpdate
from scribe.events.models import SettingsChanged
from scribe.server.errors import ERROR_RESPONSES, require_services
from scribe.server.services import Services

router = APIRouter(responses=ERROR_RESPONSES)

Running = Annotated[Services, Depends(require_services)]


class UpdateSettingsInfo(BaseModel):
    auto_check: bool
    """Whether the app checks for updates by itself. On unless the user turned it off."""


class UpdateSettingsChange(BaseModel):
    auto_check: StrictBool


class UpdateFound(BaseModel):
    version: str = Field(max_length=100)
    notes: str | None = Field(default=None, max_length=100_000)
    """Release notes from the feed. Untrusted: show as plain text."""


class UpdatesInfo(BaseModel):
    auto_check: bool
    check_due: bool
    """Whether an automatic check should run now. Never while the settings cannot be read."""
    last_success: datetime | None
    install_type: InstallType
    self_updating: bool
    install_allowed: bool
    """False while a recording is in progress, or if this install is not updated by the app."""
    blocked_reason: str | None
    available: UpdateFound | None


class CheckResult(BaseModel):
    ok: StrictBool
    available: UpdateFound | None = None
    """The update a successful check found; none if the app is up to date."""


@router.get("/updates", operation_id="updates")
def updates(services: Running) -> UpdatesInfo:
    view = services.updates.view()
    found = view.available
    return UpdatesInfo(
        auto_check=view.auto_check,
        check_due=view.check_due,
        last_success=view.last_success,
        install_type=view.install_type,
        self_updating=view.self_updating,
        install_allowed=view.install_allowed,
        blocked_reason=view.blocked_reason,
        available=UpdateFound(version=found.version, notes=found.notes) if found else None,
    )


@router.post("/updates/result", operation_id="saveCheckResult", status_code=204)
def save_check_result(result: CheckResult, services: Running) -> None:
    found = result.available
    # Held apart from delete all and restore, or a success could land in the new data.
    with services.onboarding.changing():
        services.updates.record_result(
            result.ok, AvailableUpdate(found.version, found.notes) if found else None
        )
    # `UpdateChanged` is published by the service's observer.


@router.get("/updates/settings", operation_id="updateSettings")
def update_settings(services: Running) -> UpdateSettingsInfo:
    return UpdateSettingsInfo(auto_check=services.updates.auto_check())


@router.put("/updates/settings", operation_id="saveUpdateSettings", status_code=204)
def save_update_settings(change: UpdateSettingsChange, services: Running) -> None:
    # Held apart from delete all and restore, or the choice could land in the new data.
    with services.onboarding.changing():
        services.updates.set_auto_check(change.auto_check)
    # Reads the choice back, so it follows what was stored, after the data lock is let go.
    services.updates_schedule_sync()
    services.events.publish(SettingsChanged(area="updates"))
