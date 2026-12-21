"""The hardware tests' waiting helper, against fake watchers. Runs everywhere."""

from collections.abc import Callable

import pytest

from scribe.core.ports import WatcherUnavailable
from tests.system.event_wait import WatcherSkipped, wait_for_event


class FakeWatcher:
    def __init__(self, fire: bool = False, error: Exception | None = None) -> None:
        self.fire = fire
        self.error = error
        self.stopped = 0

    def start(self, on_event: Callable[[], None]) -> None:
        if self.error:
            raise self.error
        if self.fire:
            on_event()

    def stop(self) -> None:
        self.stopped += 1


def test_returns_true_on_event_and_stops() -> None:
    watcher, said = FakeWatcher(fire=True), []
    assert wait_for_event(watcher, "Do it", 1, said.append) is True
    assert said[0] == "Do it"
    assert watcher.stopped == 1


def test_returns_false_on_timeout_and_stops() -> None:
    watcher = FakeWatcher()
    assert wait_for_event(watcher, "Do it", 0.01, lambda _: None) is False
    assert watcher.stopped == 1


def test_unavailable_becomes_skip_with_reason_and_stops() -> None:
    watcher = FakeWatcher(error=WatcherUnavailable("No bus"))
    with pytest.raises(WatcherSkipped, match="No bus"):
        wait_for_event(watcher, "Do it", 1, lambda _: None)
    assert watcher.stopped == 1
