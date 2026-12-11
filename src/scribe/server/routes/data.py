"""The app's data: whether it can be used, where it is, and backing up, restoring and deleting it.

The last three can take minutes and wait for each other, so they are plain functions: FastAPI runs
those in threads, and other requests are still answered. Paths come in request bodies, which are
not logged.
"""

from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import AfterValidator, BaseModel, BeforeValidator

from scribe.server.errors import ERROR_RESPONSES, require_files, require_services
from scribe.server.services import Services, delete_all, restore
from scribe.server.wording import data_problem
from scribe.storage.backup import BackupResult, create_backup
from scribe.storage.database import DataState
from scribe.storage.files import FileStore
from scribe.storage.restore import RestoreRefused
from scribe.storage.wipe import DeleteResult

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


def _full_path(value: str) -> str:
    # A relative one would be taken from wherever the core happens to run.
    if "\0" in value or not Path(value).is_absolute():
        raise ValueError("must be an absolute path")
    return value


FullPath = Annotated[str, AfterValidator(_full_path)]


class BackupRequest(BaseModel):
    destination: FullPath


class RestoreRequest(BaseModel):
    source: FullPath


class RestoreResult(BaseModel):
    ok: bool
    error: str | None = None
    """Safe to show."""


def _only_true(value: object) -> object:
    # `Literal` alone also takes 1, which is not a confirmation.
    if value is not True:
        raise ValueError("must be true")
    return value


class DeleteRequest(BaseModel):
    confirm: Annotated[Literal[True], BeforeValidator(_only_true)]
    """The user has confirmed that everything is to be deleted."""


@router.post("/data/backup", operation_id="backUpData")
def back_up(
    request: BackupRequest,
    services: Annotated[Services, Depends(require_services)],
    files: Annotated[FileStore, Depends(require_files)],
) -> BackupResult:
    assert services.paths  # there are files only when there is a data folder
    return create_backup(services.db, files, services.paths.root, Path(request.destination))


@router.post("/data/restore", operation_id="restoreData")
def restore_backup(
    request: RestoreRequest, services: Annotated[Services, Depends(require_services)]
) -> RestoreResult:
    try:
        restore(services, Path(request.source))
    except RestoreRefused as refusal:
        return RestoreResult(ok=False, error=str(refusal))
    return RestoreResult(ok=True)


@router.post("/data/delete", operation_id="deleteData")
def delete_data(
    request: DeleteRequest, services: Annotated[Services, Depends(require_services)]
) -> DeleteResult:
    return delete_all(services)
