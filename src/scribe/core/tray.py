"""The tray menu, as data. The shell renders it; see design D4 and D7."""

import contextlib
import json
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Literal

TrayAction = Literal["open", "navigate", "quit", "retry"]


@dataclass(frozen=True)
class TrayItem:
    id: str
    label: str
    action: TrayAction
    page: str | None = None


class TrayMenu:
    """Sends the whole menu as one `TRAY {json}` line each time. Safe to call from any thread."""

    def __init__(self, emit: Callable[[str], None]) -> None:
        self._emit = emit
        self._update: str | None = None
        # Held while emitting too, so the last line sent always matches the latest state.
        self._lock = threading.Lock()

    def set_update(self, version: str | None) -> None:
        with self._lock:
            self._update = version
            self._send()

    def publish(self) -> None:
        with self._lock:
            self._send()

    def _send(self) -> None:
        items = [
            TrayItem("open", "Open", "open"),
            TrayItem("settings", "Settings", "navigate", "/settings"),
        ]
        if self._update is not None:
            label = f"Update available: {self._update}"
            items.append(TrayItem("update", label, "navigate", "/settings/updates"))
        items.append(TrayItem("quit", "Quit", "quit"))
        menu = {"items": [{k: v for k, v in asdict(i).items() if v is not None} for i in items]}
        # OSError means the shell has gone; the core is about to exit with it.
        with contextlib.suppress(OSError):
            self._emit("TRAY " + json.dumps(menu))
