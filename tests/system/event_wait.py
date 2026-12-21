"""Waiting for one real watcher event, for the hardware tests and their unit test."""

import threading
from collections.abc import Callable
from typing import Protocol

from scribe.core.ports import WatcherUnavailable


class Watcher(Protocol):
    def start(self, on_event: Callable[[], None]) -> None: ...
    def stop(self) -> None: ...


class WatcherSkipped(Exception):
    """The watcher cannot run on this platform; carries the reason for the skip."""


def wait_for_event(
    watcher: Watcher,
    prompt: str,
    timeout_s: float,
    say: Callable[[str], None],
) -> bool:
    """Start `watcher`, tell the tester what to do, and wait for one event.

    Returns whether an event arrived within `timeout_s`. Event contents are never touched: the
    callback only sets a flag. The watcher is always stopped. Raises `WatcherSkipped` when the
    platform cannot watch (`WatcherUnavailable`).
    """
    seen = threading.Event()
    try:
        try:
            watcher.start(seen.set)
        except WatcherUnavailable as exc:
            raise WatcherSkipped(str(exc)) from None
        say(prompt)
        say(f"Waiting up to {timeout_s:.0f} s for the event...")
        return seen.wait(timeout_s)
    finally:
        watcher.stop()
