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
        if tick_s <= 0 or gap_s < 0:
            raise ValueError("tick_s must be positive and gap_s must not be negative")
        self.on_wake = on_wake
        self._owned = False
        self._clock = clock
        self._tick_s = tick_s
        self._gap_s = gap_s
        self._last: datetime | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lifecycle = threading.Lock()

    def bind(self, on_wake: Callable[[], None]) -> Callable[[], None]:
        """Take over `on_wake` (single owner). Returns the previous callback for `unbind`."""
        with self._lifecycle:
            if self._owned:
                raise RuntimeError("This clock-gap detector already belongs to a SystemEvents")
            self._owned = True
            previous, self.on_wake = self.on_wake, on_wake
            return previous

    def unbind(self, previous: Callable[[], None]) -> None:
        with self._lifecycle:
            self.on_wake = previous
            self._owned = False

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
            try:
                self._thread.start()
            except BaseException:
                self._thread = None
                raise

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
        try:
            now = self._clock()
        except Exception as exc:  # never raise onto a watcher's foreign thread
            log.warning("The clock failed for a %s event: %s", self._kind, type(exc).__name__)
            return
        with self._lock:
            # The window is [last, last + window): an event exactly `window` later fires.
            # A negative delta (the wall clock moved back) counts as elapsed.
            if self._last is not None and timedelta(0) <= now - self._last < self._window:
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
        self._start_lock = threading.RLock()
        self._running = False
        self._generation = 0
        self._active: list[tuple[str, PowerWatcher | NetworkWatcher]] = []
        self._previous: Callable[[], None] | None = None

    def on_wake(self, callback: Callable[[], None]) -> None:
        self._wake.add(callback)

    def on_network(self, callback: Callable[[], None]) -> None:
        self._net.add(callback)

    def start(self) -> None:
        """Start the watchers and the detector. A detector serves one `SystemEvents` at a time
        (a second `start` on a shared detector raises `RuntimeError`)."""
        # `_start_lock` serialises starts only; callbacks and `stop` never take it. `_lock`
        # guards state and is never held while calling out or joining a thread.
        with self._start_lock:
            with self._lock:
                if self._running:
                    return
                previous = self._detector.bind(self._on_wake_event)
                self._previous = previous
                self._running = True
                self._generation += 1
                generation = self._generation
            try:
                for kind, watcher, handler in (
                    ("power", self._power, self._on_wake_event),
                    ("network", self._network, self._on_network_event),
                ):
                    if self._start_watcher(kind, watcher, handler):
                        with self._lock:
                            current = self._generation == generation
                            if current:
                                self._active.append((kind, watcher))
                        if not current:  # stop began while this watcher was starting
                            self._stop_watcher(kind, watcher)
                with self._lock:
                    current = self._generation == generation
                if current:
                    self._detector.start()
                    with self._lock:
                        current = self._generation == generation
                    if not current:
                        self._detector.stop()
            except BaseException:
                self._teardown(generation)
                raise

    def stop(self) -> None:
        self._teardown(None)

    def _teardown(self, only_generation: int | None) -> None:
        with self._lock:
            if not self._running or (
                only_generation is not None and self._generation != only_generation
            ):
                return
            self._running = False
            self._generation += 1
            previous, self._previous = self._previous, None
            active, self._active = self._active, []
        # Joins and watcher stops happen outside the lock: they may wait for a thread that is
        # itself calling `stop`.
        # Each step runs even if an earlier one raises; only the type name is logged.
        try:
            self._detector.stop()
        except Exception as exc:
            log.warning("Stopping the clock-gap detector failed: %s", type(exc).__name__)
        finally:
            try:
                if previous is not None:
                    self._detector.unbind(previous)
            finally:
                for kind, watcher in active:
                    self._stop_watcher(kind, watcher)

    @staticmethod
    def _stop_watcher(kind: str, watcher: PowerWatcher | NetworkWatcher) -> None:
        try:
            watcher.stop()
        except Exception as exc:
            log.warning("Stopping the %s watcher failed: %s", kind, type(exc).__name__)

    @staticmethod
    def _start_watcher(
        kind: str, watcher: PowerWatcher | NetworkWatcher, handler: Callable[[], None]
    ) -> bool:
        try:
            watcher.start(handler)
        except Exception as exc:
            log.warning("The %s watcher could not start: %s", kind, type(exc).__name__)
            return False
        return True

    def _on_wake_event(self) -> None:
        if self._running:
            self._wake.fire()

    def _on_network_event(self) -> None:
        if self._running:
            self._net.fire()
