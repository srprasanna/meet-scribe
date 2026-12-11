"""Opening the log folder. Local only: nothing here reaches the network."""

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from scribe.server.errors import ERROR_RESPONSES, ServicesUnavailable, require_services
from scribe.server.services import Services

router = APIRouter(responses=ERROR_RESPONSES)

Running = Annotated[Services, Depends(require_services)]


class OpenLogsResult(BaseModel):
    opened: bool
    path: str
    """The log folder, to show when it could not be opened."""


@router.post("/diagnostics/open-logs", operation_id="openLogs")
def open_logs(services: Running) -> OpenLogsResult:
    if services.paths is None:
        raise ServicesUnavailable("There is no log folder because there is no data folder.")
    logs = services.paths.logs
    try:
        services.opener.open(logs)
    except OSError:
        return OpenLogsResult(opened=False, path=str(logs))
    return OpenLogsResult(opened=True, path=str(logs))
