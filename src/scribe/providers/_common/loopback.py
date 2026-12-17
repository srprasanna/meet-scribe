"""One-shot loopback HTTP listener that receives an OAuth redirect.

Binds ``127.0.0.1`` on a random port and accepts exactly one valid result, then closes.

Request rules (a refused request never ends the wait):

* ``Host`` must be ``127.0.0.1:<port>`` (DNS-rebinding guard), else 400.
* Only ``GET`` (else 405) on ``/`` (else 404).
* ``state`` must be present, appear once and match (``hmac.compare_digest``), else 400.
* A right-state request carrying neither ``code`` nor ``error`` is refused with 400.

Responses are fixed static HTML; no request parameter is ever echoed. This module logs
nothing: ``code`` and ``state`` are secrets.

``LoopbackResult.error`` holds the vendor's ``error`` text (truncated). It is vendor text:
callers must not log or display it; branch on ``outcome`` only.
"""

import hmac
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Literal, override
from urllib.parse import parse_qs, urlsplit

Outcome = Literal["code", "denied", "timeout", "cancelled"]

_HOST = "127.0.0.1"
_MAX_ERROR_LEN = 200

_OK_PAGE = (
    b"<!doctype html><html><head><meta charset='utf-8'><title>Signed in</title></head>"
    b"<body><p>Sign-in finished. You can close this tab and return to the app.</p></body></html>"
)
_DENIED_PAGE = (
    b"<!doctype html><html><head><meta charset='utf-8'><title>Sign-in cancelled</title></head>"
    b"<body><p>Sign-in was cancelled. You can close this tab and return to the app.</p>"
    b"</body></html>"
)
_REFUSED_PAGE = (
    b"<!doctype html><html><head><meta charset='utf-8'><title>Refused</title></head>"
    b"<body><p>This request was not accepted.</p></body></html>"
)


@dataclass(frozen=True)
class LoopbackResult:
    code: str | None
    error: str | None
    outcome: Outcome


class LoopbackListener:
    def __init__(self, expected_state: str, timeout_s: float = 600.0) -> None:
        self._state = expected_state
        self._timeout_s = timeout_s
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._result: LoopbackResult | None = None
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._deadline = 0.0
        self._closed = False

    @property
    def address(self) -> tuple[str, int]:
        if self._server is None:
            raise RuntimeError("listener not started")
        host, port = self._server.server_address[:2]
        return str(host), int(port)

    def start(self) -> str:
        if self._server is not None:
            raise RuntimeError("listener already started")
        listener = self

        class Handler(BaseHTTPRequestHandler):
            def _reply(self, status: int, body: bytes) -> None:
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)

            def _handle(self) -> None:
                if self.command != "GET":
                    self._reply(405, _REFUSED_PAGE)
                    return
                if self.headers.get("Host") != f"{_HOST}:{listener.address[1]}":
                    self._reply(400, _REFUSED_PAGE)
                    return
                parts = urlsplit(self.path)
                if parts.path != "/":
                    self._reply(404, _REFUSED_PAGE)
                    return
                query = parse_qs(parts.query, keep_blank_values=True)
                states = query.get("state", [])
                if len(states) != 1 or not hmac.compare_digest(
                    states[0].encode("utf-8"), listener._state.encode("utf-8")
                ):
                    self._reply(400, _REFUSED_PAGE)
                    return
                codes = query.get("code", [])
                errors = query.get("error", [])
                result: LoopbackResult
                if errors:
                    result = LoopbackResult(None, errors[0][:_MAX_ERROR_LEN], "denied")
                    page = _DENIED_PAGE
                elif len(codes) == 1 and codes[0]:
                    result = LoopbackResult(codes[0], None, "code")
                    page = _OK_PAGE
                else:
                    self._reply(400, _REFUSED_PAGE)
                    return
                if not listener._claim(result):
                    self._reply(400, _REFUSED_PAGE)
                    return
                self._reply(200, page)
                listener._done.set()

            do_GET = _handle
            do_POST = _handle
            do_PUT = _handle
            do_DELETE = _handle
            do_PATCH = _handle
            do_HEAD = _handle
            do_OPTIONS = _handle

            @override
            def log_message(self, format: str, *args: object) -> None:
                return

        class Server(ThreadingHTTPServer):
            daemon_threads = True

        self._server = Server((_HOST, 0), Handler)
        self._deadline = time.monotonic() + self._timeout_s
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        self._thread.start()
        return f"http://{_HOST}:{self.address[1]}/"

    def _claim(self, result: LoopbackResult) -> bool:
        """Record the first outcome only; later ones are refused."""
        with self._lock:
            if self._result is not None:
                return False
            self._result = result
            return True

    def wait(self) -> LoopbackResult:
        """Block until a valid result, ``cancel()`` or the timeout; then close the port."""
        if self._server is None:
            raise RuntimeError("listener not started")
        self._done.wait(max(0.0, self._deadline - time.monotonic()))
        self._claim(LoopbackResult(None, None, "timeout"))
        self.close()
        with self._lock:
            assert self._result is not None
            return self._result

    def cancel(self) -> None:
        """Safe from any thread: ends ``wait()`` with ``cancelled`` unless it already ended."""
        self._claim(LoopbackResult(None, None, "cancelled"))
        self._done.set()

    def close(self) -> None:
        """Stop listening and free the port. Idempotent."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            server, thread = self._server, self._thread
        if server is None:
            return
        server.shutdown()
        server.server_close()
        if thread is not None:
            thread.join(timeout=5)
