"""Opening the log folder and exporting a diagnostics bundle.

Plain functions, run by FastAPI in threads. Local only: nothing here reaches the network. Paths
come in request bodies, which are not logged, and are not logged here.
"""

import logging
import platform
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, StringConstraints

import scribe
from scribe.diagnostics.export import MAX_INFO_VALUE, export_bundle
from scribe.server.errors import ERROR_RESPONSES, ServicesUnavailable, require_services
from scribe.server.routes.data import FullPath
from scribe.server.services import Services
from scribe.system.architecture import (
    UNKNOWN,
    app_architecture,
    computer_architecture,
    display_name,
)

log = logging.getLogger(__name__)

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


class SystemInfo(BaseModel):
    app_architecture: str
    computer_architecture: str | None
    """None when the operating system does not report it."""


@router.get("/diagnostics/system", operation_id="getSystemInfo")
def system_info() -> SystemInfo:
    computer = computer_architecture()
    return SystemInfo(
        app_architecture=display_name(app_architecture()),
        computer_architecture=None if computer is None else display_name(computer),
    )


class ExportRequest(BaseModel):
    destination: FullPath
    core_status: Annotated[str, StringConstraints(max_length=MAX_INFO_VALUE)]
    """What the UI last heard of the core. Untrusted: it goes into the bundle's info only."""


class ExportResult(BaseModel):
    ok: bool
    error: str | None = None
    """Safe to show."""


@router.post("/diagnostics/export", operation_id="exportDiagnostics")
def export(request: ExportRequest, services: Running) -> ExportResult:
    if services.paths is None:
        raise ServicesUnavailable("There are no logs to export because there is no data folder.")
    system = system_info()
    info = {
        "app_version": scribe.__version__,
        "os": f"{platform.system()} {platform.release()} {platform.version()}",
        "app_architecture": system.app_architecture,
        "computer_architecture": system.computer_architecture or UNKNOWN,
        "install_type": services.install_type,
        "core_status": request.core_status,
    }
    try:
        export_bundle(
            services.paths.logs,
            Path(request.destination),
            info,
            services.redactor,
            Path.home(),
            data_dir=services.paths.root,
        )
    except OSError as error:
        # Never the path, which the error holds.
        log.warning("The diagnostics bundle could not be saved: %s", type(error).__name__)
        return ExportResult(
            ok=False,
            error="The bundle could not be saved there. Choose another place and try again.",
        )
    return ExportResult(ok=True)
