"""Wake and network events, debounced, with a clock-gap fallback for wake.

Platform watchers (`PowerWatcher`, `NetworkWatcher`) may be unavailable or fail to start; the
`ClockGapDetector` notices a sleep by the wall clock jumping past its tick. Only event kinds and
exception type names are logged.
"""

import logging
import threading
from collections.abc import Callable
from datetime import datetime, timedelta

from scribe.core.ports import NetworkWatcher, PowerWatcher

log = logging.getLogger(__name__)


class ClockGapDetector:
    """Calls `on_wake` when the wall clock moved further than one tick plus `gap_s`.

    The wall clock is used on purpose: the monotonic clock may stand still during sleep.
    A clock moved backwards never fires. The reference time always advances to now.
    """

    def __init__(
        self,
        on_wake: Callable[[], None],
        clock: Callable[[], datetime],
        tick_s: float = 30.0,
        gap_s: float = 60.0,
    ) -> None:
        self.on_wake = on_wake
        self._clock = clock
        self._tick_s = tick_s
        self._gap_s = gap_s
        self._last: datetime | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lifecycle = threading.Lock()

    def tick(self) -> None:
        now = self._clock()
        last, self._last = self._last, now
        if last is None:
            return
        if now - last > timedelta(seconds=self._tick_s + self._gap_s):
            self.on_wake()

    def start(self) -> None:
        with self._lifecycle:
            if self._thread is not None:
                return
            self._stop = threading.Event()
            self._last = self._clock()
            self._thread = threading.Thread(
                target=self._run, args=(self._stop,), name="scribe-clock-gap", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        with self._lifecycle:
            thread, self._thread = self._thread, None
            self._stop.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join()

    def _run(self, stop: threading.Event) -> None:
        while not stop.wait(self._tick_s):
            try:
                self.tick()
            except Exception as exc:  # the loop must survive a failing callback
                log.warning("Clock-gap tick failed: %s", type(exc).__name__)


class _Debounced:
    """Callbacks for one event kind, fired at most once per window."""

    def __init__(self, kind: str, window: timedelta, clock: Callable[[], datetime]) -> None:
        self._kind = kind
        self._window = window
        self._clock = clock
        self._lock = threading.Lock()
        self._last: datetime | None = None
        self._callbacks: list[Callable[[], None]] = []

    def add(self, callback: Callable[[], None]) -> None:
        with self._lock:
            self._callbacks.append(callback)

    def fire(self) -> None:
        now = self._clock()
        with self._lock:
            # The window is [last, last + window): an event exactly `window` later fires.
            if self._last is not None and now - self._last < self._window:
                return
            self._last = now
            callbacks = list(self._callbacks)
        for callback in callbacks:  # the lock is not held while callbacks run
            try:
                callback()
            except Exception as exc:
                log.warning("A %s callback failed: %s", self._kind, type(exc).__name__)


class SystemEvents:
    """Debounced wake and network events from watchers and the clock-gap fallback."""

    def __init__(
        self,
        power: PowerWatcher,
        network: NetworkWatcher,
        detector: ClockGapDetector,
        debounce_s: float = 30.0,
        *,
        clock: Callable[[], datetime],
    ) -> None:
        window = timedelta(seconds=debounce_s)
        self._power = power
        self._network = network
        self._detector = detector
        self._wake = _Debounced("wake", window, clock)
        self._net = _Debounced("network", window, clock)
        self._lock = threading.Lock()
        self._running = False
        detector.on_wake = self._on_wake_event

    def on_wake(self, callback: Callable[[], None]) -> None:
        self._wake.add(callback)

    def on_network(self, callback: Callable[[], None]) -> None:
        self._net.add(callback)

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
        self._start_watcher("power", self._power, self._on_wake_event)
        self._start_watcher("network", self._network, self._on_network_event)
        self._detector.start()

    def stop(self) -> None:
        with self._lock:
            if not self._running:
                return
            self._running = False
        self._detector.stop()
        for kind, watcher in (("power", self._power), ("network", self._network)):
            try:
                watcher.stop()
            except Exception as exc:
                log.warning("Stopping the %s watcher failed: %s", kind, type(exc).__name__)

    @staticmethod
    def _start_watcher(
        kind: str, watcher: PowerWatcher | NetworkWatcher, handler: Callable[[], None]
    ) -> None:
        try:
            watcher.start(handler)
        except Exception as exc:
            log.warning("The %s watcher could not start: %s", kind, type(exc).__name__)

    def _on_wake_event(self) -> None:
        if self._running:
            self._wake.fire()

    def _on_network_event(self) -> None:
        if self._running:
            self._net.fire()
