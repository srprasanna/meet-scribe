"""First-run setup: the steps, where the user is in them, and what they have skipped.

A later change adds a step in `scribe.core.onboarding` and in `ui/src/onboarding/steps.tsx`.
Every answer is the whole view, so the UI never has to work out the new state itself.
"""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from scribe.core.onboarding import OnboardingView, StepOutcome
from scribe.server.errors import ERROR_RESPONSES, ApiError, require_services
from scribe.server.services import Services

router = APIRouter(responses=ERROR_RESPONSES)

Running = Annotated[Services, Depends(require_services)]

_NOT_FOUND: dict[int | str, dict[str, Any]] = {404: {"model": ApiError}}


class StepRecord(BaseModel):
    status: Literal["done", "skipped"]


@router.get("/onboarding", operation_id="onboarding")
def onboarding(services: Running) -> OnboardingView:
    return services.onboarding.view()


@router.post("/onboarding/steps/{step_id}", operation_id="recordStep", responses=_NOT_FOUND)
def record_step(step_id: str, record: StepRecord, services: Running) -> OnboardingView:
    status: StepOutcome = record.status
    services.onboarding.record(step_id, status)
    return services.onboarding.view()


@router.post("/onboarding/leave", operation_id="leaveSetup")
def leave_setup(services: Running) -> OnboardingView:
    services.onboarding.leave()
    return services.onboarding.view()
