"""Fake `PowerWatcher` and `NetworkWatcher`: events are fired by the test."""

from collections.abc import Callable


class _FakeWatcher:
    def __init__(self, start_error: Exception | None = None, stop_error: Exception | None = None):
        self.start_error = start_error
        self.stop_error = stop_error
        self.starts = 0
        self.stops = 0
        self._on_event: Callable[[], None] | None = None

    def start(self, on_event: Callable[[], None]) -> None:
        self.starts += 1
        if self.start_error is not None:
            raise self.start_error
        self._on_event = on_event

    def stop(self) -> None:
        self.stops += 1
        self._on_event = None
        if self.stop_error is not None:
            raise self.stop_error

    def fire(self) -> None:
        if self._on_event is not None:
            self._on_event()


class FakePowerWatcher(_FakeWatcher):
    pass


class FakeNetworkWatcher(_FakeWatcher):
    pass
