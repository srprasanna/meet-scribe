"""Sidecar entry point.

Protocol with the Tauri shell:
- Token: read from env SCRIBE_CORE_TOKEN (set by the shell). If absent (running by hand),
  a random token is generated and included in the READY line.
- Binds 127.0.0.1 on a free port, then prints ONE line to stdout:
  READY {"port": <int>[, "token": "<str>"]}
- When launched with SCRIBE_CORE_TOKEN set (by the shell or CI), exits when stdin closes, so the
  sidecar never outlives its parent. Without the token (run by hand) stdin is not watched.
  Deliberately not based on isatty(): Windows reports the NUL device as a TTY.
"""

import json
import os
import secrets
import socket
import sys
import threading

import uvicorn

from scribe.server.app import create_app
from scribe.server.services import build_services

TOKEN_ENV = "SCRIBE_CORE_TOKEN"


def _watch_stdin(server: uvicorn.Server) -> None:
    try:
        while sys.stdin.read(1024):
            pass
    finally:
        server.should_exit = True


def serve() -> int:
    env_token = os.environ.get(TOKEN_ENV)
    token = env_token or secrets.token_urlsafe(32)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(64)
    port = sock.getsockname()[1]

    app = create_app(token, build_services(os.environ))
    config = uvicorn.Config(app, log_level="warning", access_log=False)
    server = uvicorn.Server(config)

    ready: dict[str, object] = {"port": port}
    if env_token is None:
        ready["token"] = token
    print("READY " + json.dumps(ready), flush=True)

    if env_token is not None:
        threading.Thread(target=_watch_stdin, args=(server,), daemon=True).start()

    server.run(sockets=[sock])
    return 0
