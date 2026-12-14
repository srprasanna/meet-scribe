"""Lines the core sends the shell on stdout (design D10): one writer, so they never interleave."""

import contextlib
import json
import logging
import threading
from collections.abc import Callable

log = logging.getLogger(__name__)

MAX_PAGE_LENGTH = 200


class LineWriter:
    """Writes whole lines through `emit`, one at a time. Safe to call from any thread."""

    def __init__(self, emit: Callable[[str], None]) -> None:
        self._emit = emit
        self._lock = threading.Lock()

    def write(self, line: str) -> None:
        # OSError means the shell has gone; the core is about to exit with it.
        with self._lock, contextlib.suppress(OSError):
            self._emit(line)


def is_app_path(page: str) -> bool:
    """An app path: starts with `/`, not `//`, no scheme, short, no control characters."""
    if not page.startswith("/") or page.startswith("//") or len(page) > MAX_PAGE_LENGTH:
        return False
    # Starting with `/` already rules out a scheme (no `:` before the first `/`).
    return not any(ord(c) < 0x20 or ord(c) == 0x7F for c in page)


class ShellLink:
    """Asks the shell to bring the window forward with a `SHOW {json}` line."""

    def __init__(self, write: Callable[[str], None]) -> None:
        self._write = write

    def show(self, page: str | None = None) -> None:
        payload: dict[str, str] = {}
        if page is not None:
            if not is_app_path(page):
                log.warning("Not asking the shell to show a page that is not an app path")
                return
            payload["page"] = page
        self._write("SHOW " + json.dumps(payload))
