"""The app's data: whether it can be used and where it is."""

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from scribe.server.errors import ERROR_RESPONSES, require_services
from scribe.server.services import Services
from scribe.server.wording import data_problem
from scribe.storage.database import DataState

router = APIRouter(responses=ERROR_RESPONSES)


class DataInfo(BaseModel):
    state: DataState
    problem: str | None
    """Why the data cannot be used, in words for the user. None when `state` is "ok"."""
    folder: str | None
    """None when there is no data folder."""


@router.get("/data", operation_id="data")
def data(services: Annotated[Services, Depends(require_services)]) -> DataInfo:
    paths = services.paths
    return DataInfo(
        state=services.db.state,
        problem=data_problem(services),
        folder=str(paths.root) if paths else None,
    )
