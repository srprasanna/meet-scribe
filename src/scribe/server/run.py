"""Sidecar entry point.

Protocol with the Tauri shell:
- Token: read from env SCRIBE_CORE_TOKEN (set by the shell). If absent or empty (running by hand),
  a random token is generated and included in the READY line.
- Data: env SCRIBE_DATA_DIR is the per-user data folder and SCRIBE_INSTALL_TYPE is one of
  nsis, msi, appimage, deb or unknown (both set by the shell). Without a usable data folder
  the core still serves.
- Binds 127.0.0.1 on a free port, then prints the READY line, the first line on stdout:
  READY {"port": <int>[, "token": "<str>"]}
- After READY, prints the whole tray menu on one line, and again whenever it changes:
  TRAY {"items": [{"id": "<str>", "label": "<str>",
                   "action": "open"|"navigate"|"quit"|"retry"[, "page": "<str>"]}]}
  The shell ignores lines it cannot parse.
- Whenever the core wants the window forward it prints SHOW {"page": "<str>"} (`page` optional:
  an app path starting with `/`; the shell ignores malformed lines and any other page).
- stdout carries only these lines. Logs go to logs/core.log in the data folder.
- When launched with SCRIBE_CORE_TOKEN set (by the shell or CI), exits when stdin closes, so the
  sidecar never outlives its parent. Without the token (run by hand) stdin is not watched.
  Deliberately not based on isatty(): Windows reports the NUL device as a TTY.
"""

import json
import logging
import os
import secrets
import socket
import sys
import threading
from collections.abc import Callable

import uvicorn

from scribe.logs.redact import REDACTOR
from scribe.logs.setup import LoggingHandle, setup_logging
from scribe.server.app import allowed_origins_for, create_app
from scribe.server.services import Services, build_services
from scribe.storage.restore import private_folders

log = logging.getLogger(__name__)

TOKEN_ENV = "SCRIBE_CORE_TOKEN"


class _Server(uvicorn.Server):
    """Ends the event streams before waiting for connections to close.

    A stream stays open until the core ends it, so without this a graceful shutdown (stdin
    closed, a signal) would wait on every open window.
    """

    def __init__(self, config: uvicorn.Config, services: Services) -> None:
        super().__init__(config)
        self._services = services

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        self._services.events.close()
        await super().shutdown(sockets)


def _watch_stdin(server: uvicorn.Server) -> None:
    try:
        while sys.stdin.read(1024):
            pass
    finally:
        server.should_exit = True


def serve() -> int:
    services = build_services(os.environ)
    if services.paths:
        paths = services.paths
        REDACTOR.set_private_root(paths.files, *private_folders(paths.root))
    logs = setup_logging(services.paths.logs if services.paths else None)
    services.logging = logs
    try:
        if services.data_problem:
            log.warning("%s", services.data_problem)
        elif services.db.problem:
            # Opened before logging was set up, so it is reported here.
            log.warning("%s", services.db.problem)
        return _run(services)
    except Exception:
        log.critical("The core stopped unexpectedly", exc_info=True)
        raise
    finally:
        _shut_down(services, logs)


def _shut_down(services: Services, logs: LoggingHandle) -> None:
    """Every step runs, whatever an earlier one raised: the database must still be closed."""
    steps: list[tuple[str, Callable[[], None]]] = [
        # Ends any stream still open, before the server's state is gone.
        ("events", services.events.close),
        # Watchers, the reminder thread and sign-ins: before what they send through stops.
        ("calendar", services.stop_calendar),
        ("notifications", services.sender.close if services.sender else lambda: None),
        ("startup", services.stop_startup),  # the runner must not start after it stopped
        ("jobs", services.jobs.stop),  # before the database it uses is closed
        ("calendar client", services.close_calendar_http),  # no sync uses it any more
        ("database", services.db.close),
    ]
    for name, step in steps:
        try:
            step()
        except Exception:
            log.debug("Closing %s failed", name, exc_info=True)
    logs.close()


def _run(services: Services) -> int:
    # An empty value is no token: it would be one that nobody could be told.
    env_token = os.environ.get(TOKEN_ENV) or None
    token = env_token or secrets.token_urlsafe(32)
    REDACTOR.add_secret(token)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(64)
    port = sock.getsockname()[1]

    app = create_app(token, services, allowed_origins_for(services.install_type))
    # log_config=None: uvicorn's errors go to the handlers set up above.
    config = uvicorn.Config(app, log_config=None, log_level="warning", access_log=False)
    server = _Server(config, services)

    ready: dict[str, object] = {"port": port}
    if env_token is None:
        ready["token"] = token
    log.info("Core starting, install type %s", services.install_type)
    print("READY " + json.dumps(ready), flush=True)
    services.tray.publish()

    if env_token is not None:
        threading.Thread(target=_watch_stdin, args=(server,), daemon=True).start()

    start_background(services)
    server.run(sockets=[sock])
    return 0


def start_background(services: Services) -> None:
    """Everything that runs beside the HTTP server; returns at once. The recurring jobs are
    declared; the reminder thread starts, and the wake and network watchers on their own
    thread; then, on one more thread, calendar removals cut short last time are finished and
    only then the job runner starts, so that the first sync never sees them."""
    services.schedule_jobs()
    services.start_calendar()
    services.start_jobs()
