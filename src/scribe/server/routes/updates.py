"""The user's choice about automatic update checks."""

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, StrictBool

from scribe.core.updates import UpdateSettings
from scribe.server.errors import ERROR_RESPONSES, require_services
from scribe.server.services import Services

router = APIRouter(responses=ERROR_RESPONSES)

Running = Annotated[Services, Depends(require_services)]


class UpdateSettingsInfo(BaseModel):
    auto_check: bool
    """Whether the app checks for updates by itself. On unless the user turned it off."""


class UpdateSettingsChange(BaseModel):
    auto_check: StrictBool


@router.get("/updates/settings", operation_id="updateSettings")
def update_settings(services: Running) -> UpdateSettingsInfo:
    return UpdateSettingsInfo(auto_check=UpdateSettings(services.db).auto_check)


@router.put("/updates/settings", operation_id="saveUpdateSettings", status_code=204)
def save_update_settings(change: UpdateSettingsChange, services: Running) -> None:
    # Held apart from delete all and restore, or the choice could land in the new data.
    with services.onboarding.changing():
        UpdateSettings(services.db).set_auto_check(change.auto_check)
