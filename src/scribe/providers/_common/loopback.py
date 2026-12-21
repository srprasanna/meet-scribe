"""One-shot loopback HTTP listener that receives an OAuth redirect.

Binds ``127.0.0.1`` on a random port and accepts exactly one valid result, then closes.

Request rules (a refused request never ends the wait):

* ``Host`` must be exactly ``127.0.0.1:<port>`` (DNS-rebinding guard), else 400; checked first.
* Only ``GET`` (else 405) on ``/`` (else 404).
* ``state`` must be present, appear once and match (``hmac.compare_digest``), else 400.
* A right-state request carrying neither ``code`` nor ``error`` is refused with 400.

Responses are fixed static HTML (also for malformed requests); nothing from the request is
echoed and no server banner is sent. This module logs
nothing: ``code`` and ``state`` are secrets.

``LoopbackResult.error`` holds the redirect's ``error`` code only when it is a plain code (ASCII
letters, digits, ``_``, ``.``, ``-``; at most 64), else None. ``error_subcode`` holds only a
leading ``AADSTS<digits>`` token of ``error_description`` (the code Microsoft's sign-in puts first,
for example ``AADSTS65001``), else None. ``error_description`` holds the first 500 characters of
the description, in memory only, else None. All three are vendor text for the vendor's
classification hook: callers must not log, store or display them.
"""

import contextlib
import hmac
import re
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Literal, override
from urllib.parse import parse_qs, urlsplit

Outcome = Literal["code", "denied", "timeout", "cancelled"]

_HOST = "127.0.0.1"
_ERROR_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_SUBCODE_RE = re.compile(r"[ \t]*(AADSTS[0-9]{1,10})(?![0-9])")
_DESCRIPTION_CHARS = 500

_OK_PAGE = (
    b"<!doctype html><html><head><meta charset='utf-8'><title>Signed in</title></head>"
    b"<body><p>Sign-in finished. You can close this tab and return to the app.</p></body></html>"
)
_DENIED_PAGE = (
    b"<!doctype html><html><head><meta charset='utf-8'><title>Sign-in not finished</title>"
    b"</head><body><p>Sign-in did not finish. You can close this tab and return to the app, "
    b"which says why.</p>"
    b"</body></html>"
)
_REFUSED_PAGE = (
    b"<!doctype html><html><head><meta charset='utf-8'><title>Refused</title></head>"
    b"<body><p>This request was not accepted.</p></body></html>"
)


@dataclass(frozen=True)
class LoopbackResult:
    code: str | None = field(repr=False)
    error: str | None = field(repr=False)
    outcome: Outcome
    error_subcode: str | None = field(default=None, repr=False)
    error_description: str | None = field(default=None, repr=False)


class LoopbackListener:
    """``expected_state`` may instead be given later, once, with ``expect_state()``.

    Lifecycle: ``start()`` once; ``close()`` before ``start()`` is a no-op but makes a later
    ``start()`` raise. The ``timeout_s`` deadline counts from ``start()`` and is enforced by a
    daemon timer, whether or not ``wait()`` is running. ``close()`` ends a blocked ``wait()``
    with ``cancelled`` unless an outcome was already recorded (the first outcome wins)."""

    def __init__(self, expected_state: str | None = None, timeout_s: float = 600.0) -> None:
        self._state = expected_state
        self._timeout_s = timeout_s
        self._lock = threading.Lock()
        self._close_lock = threading.Lock()
        self._done = threading.Event()
        self._result: LoopbackResult | None = None
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._timer: threading.Timer | None = None
        self._deadline = 0.0
        self._closed = False

    def expect_state(self, state: str) -> None:
        """Set the ``state`` to accept, once, when it was not given to the constructor.

        For a caller that needs the redirect address (from ``start()``) before it has a state:
        until this is called, every request is refused as one with a wrong state.
        """
        if not state:
            raise ValueError("the state must not be empty")
        with self._lock:
            if self._state is not None:
                raise RuntimeError("the state is already set")
            self._state = state

    @property
    def address(self) -> tuple[str, int]:
        if self._server is None:
            raise RuntimeError("listener not started")
        host, port = self._server.server_address[:2]
        return str(host), int(port)

    def start(self) -> str:
        with self._lock:
            if self._closed:
                raise RuntimeError("listener is closed")
            if self._server is not None:
                raise RuntimeError("listener already started")
            self._server = self._make_server()
            self._deadline = time.monotonic() + self._timeout_s
            self._thread = threading.Thread(
                target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
            )
            self._thread.start()
            self._timer = threading.Timer(self._timeout_s, self._expire)
            self._timer.daemon = True
            self._timer.start()
        return f"http://{_HOST}:{self.address[1]}/"

    def _make_server(self) -> ThreadingHTTPServer:
        listener = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "loopback"
            sys_version = ""
            timeout = 5

            def _reply(self, status: int, body: bytes) -> None:
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)

            @override
            def send_error(
                self, code: int, message: str | None = None, explain: str | None = None
            ) -> None:
                self.close_connection = True
                with contextlib.suppress(OSError):
                    self._reply(code, _REFUSED_PAGE)

            def _handle(self) -> None:
                try:
                    self._dispatch()
                except OSError:
                    self.close_connection = True

            def _dispatch(self) -> None:
                if self.headers.get("Host") != f"{_HOST}:{listener.address[1]}":
                    self._reply(400, _REFUSED_PAGE)
                    return
                if self.command != "GET":
                    self._reply(405, _REFUSED_PAGE)
                    return
                parts = urlsplit(self.path)
                if parts.path != "/":
                    self._reply(404, _REFUSED_PAGE)
                    return
                query = parse_qs(parts.query, keep_blank_values=True)
                states = query.get("state", [])
                expected = listener._state
                if (
                    expected is None
                    or len(states) != 1
                    or not hmac.compare_digest(states[0].encode("utf-8"), expected.encode("utf-8"))
                ):
                    self._reply(400, _REFUSED_PAGE)
                    return
                codes = query.get("code", [])
                errors = query.get("error", [])
                if errors:
                    description = query.get("error_description", [""])[0]
                    result = LoopbackResult(
                        None,
                        _plain_error(errors[0]),
                        "denied",
                        _subcode(description),
                        description[:_DESCRIPTION_CHARS] or None,
                    )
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
                # Deliver the result before writing: a dropped connection must not lose it.
                listener._done.set()
                self._reply(200, page)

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
            allow_reuse_address = False

        return Server((_HOST, 0), Handler)

    def _claim(self, result: LoopbackResult) -> bool:
        """Record the first outcome only; refused after it or after the deadline."""
        with self._lock:
            if self._result is not None:
                return False
            if time.monotonic() >= self._deadline and self._server is not None:
                self._result = LoopbackResult(None, None, "timeout")
                self._done.set()
                return False
            self._result = result
            return True

    def _expire(self) -> None:
        self._claim(LoopbackResult(None, None, "timeout"))
        self._done.set()
        self.close()

    def wait(self) -> LoopbackResult:
        """Block until a valid result, ``cancel()``, ``close()`` or the timeout; closes the port."""
        if self._server is None:
            raise RuntimeError("listener not started")
        self._done.wait()
        self.close()
        with self._lock:
            assert self._result is not None
            return self._result

    def cancel(self) -> None:
        """Safe from any thread: ends ``wait()`` with ``cancelled`` unless already ended."""
        self._claim(LoopbackResult(None, None, "cancelled"))
        self._done.set()

    def close(self) -> None:
        """Stop listening and free the port; ends a blocked ``wait()`` as ``cancelled``.

        Idempotent. Every call returns only after the port is closed.
        """
        with self._close_lock:
            with self._lock:
                self._closed = True
                server, thread, timer = self._server, self._thread, self._timer
            if server is None:
                return
            if self._result is None:
                self._claim(LoopbackResult(None, None, "cancelled"))
            self._done.set()
            if timer is not None:
                timer.cancel()
            if thread is not None and thread.is_alive():
                server.shutdown()
                thread.join(timeout=5)
            server.server_close()


def _plain_error(error: str) -> str | None:
    """The redirect's ``error`` if it is a plain code, else None."""
    return error if _ERROR_RE.fullmatch(error) else None


def _subcode(description: str) -> str | None:
    """The leading ``AADSTS<digits>`` token of ``error_description``, else None."""
    match = _SUBCODE_RE.match(description)
    return match.group(1) if match else None
