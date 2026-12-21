import logging
import threading
from datetime import UTC, datetime, timedelta

import pytest

from scribe.core.ports import WatcherUnavailable
from scribe.core.system_events import ClockGapDetector, SystemEvents
from tests.fakes.watchers import FakeNetworkWatcher, FakePowerWatcher

T0 = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def make(
    power: FakePowerWatcher | None = None, network: FakeNetworkWatcher | None = None
) -> tuple[SystemEvents, Clock, FakePowerWatcher, FakeNetworkWatcher, ClockGapDetector]:
    clock = Clock()
    power = power or FakePowerWatcher()
    network = network or FakeNetworkWatcher()
    # Tiny wait so the detector thread loops quickly in tests that start it.
    detector = ClockGapDetector(lambda: None, clock, tick_s=0.01, gap_s=60.0)
    events = SystemEvents(power, network, detector, debounce_s=30.0, clock=clock)
    return events, clock, power, network, detector


def test_debounce_window() -> None:
    events, clock, power, _, _ = make()
    calls: list[int] = []
    events.on_wake(lambda: calls.append(1))
    events.start()
    power.fire()
    clock.advance(10)
    power.fire()
    assert len(calls) == 1
    clock.advance(21)  # 31 s after the first
    power.fire()
    assert len(calls) == 2
    events.stop()


def test_boundary_exactly_debounce_fires() -> None:
    events, clock, power, _, _ = make()
    calls: list[int] = []
    events.on_wake(lambda: calls.append(1))
    events.start()
    power.fire()
    clock.advance(29.999)
    power.fire()
    assert len(calls) == 1
    clock.advance(0.001)  # exactly 30 s since the first
    power.fire()
    assert len(calls) == 2
    events.stop()


def test_power_and_detector_share_one_window() -> None:
    events, clock, power, _, detector = make()
    calls: list[int] = []
    events.on_wake(lambda: calls.append(1))
    events.start()
    power.fire()
    clock.advance(5)
    detector.on_wake()  # the detector reports through the same window
    assert len(calls) == 1
    events.stop()


def test_detector_wake_fires_through_system_events() -> None:
    events, clock, _, _, detector = make()
    calls: list[int] = []
    events.on_wake(lambda: calls.append(1))
    events.start()
    detector.stop()  # no thread noise; drive ticks by hand
    detector.tick()
    clock.advance(91)
    detector.tick()
    assert len(calls) == 1
    events.stop()


def test_network_and_wake_windows_independent() -> None:
    events, _, power, network, _ = make()
    wakes: list[int] = []
    nets: list[int] = []
    events.on_wake(lambda: wakes.append(1))
    events.on_network(lambda: nets.append(1))
    events.start()
    power.fire()
    network.fire()
    power.fire()
    network.fire()
    assert (len(wakes), len(nets)) == (1, 1)
    events.stop()


def test_multiple_callbacks_in_order_and_raising_does_not_stop_others(
    caplog: pytest.LogCaptureFixture,
) -> None:
    events, _, power, _, _ = make()
    order: list[str] = []

    def bad() -> None:
        raise RuntimeError("secret title")

    events.on_wake(lambda: order.append("a"))
    events.on_wake(bad)
    events.on_wake(lambda: order.append("c"))
    events.start()
    with caplog.at_level(logging.DEBUG):
        power.fire()
    assert order == ["a", "c"]
    assert "secret title" not in caplog.text
    assert "RuntimeError" in caplog.text
    events.stop()


def test_lock_not_held_during_callback() -> None:
    events, _, power, network, _ = make()
    seen: list[int] = []

    def reentrant() -> None:
        network.fire()  # would deadlock if a non-reentrant lock were held
        seen.append(1)

    events.on_wake(reentrant)
    events.on_network(lambda: seen.append(2))
    events.start()
    power.fire()
    assert seen == [2, 1]
    events.stop()


@pytest.mark.parametrize("error", [WatcherUnavailable("nope secret"), ValueError("secret")])
def test_watcher_start_failure_is_logged_and_fallback_still_fires(
    error: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    events, clock, _, _, detector = make(power=FakePowerWatcher(start_error=error))
    calls: list[int] = []
    events.on_wake(lambda: calls.append(1))
    with caplog.at_level(logging.INFO):
        events.start()
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "secret" not in caplog.text and "nope" not in caplog.text
    assert type(error).__name__ in caplog.text
    detector.stop()
    detector.tick()
    clock.advance(91)
    detector.tick()
    assert calls == [1]
    events.stop()


def test_network_start_failure_does_not_block_power() -> None:
    events, _, power, _, _ = make(network=FakeNetworkWatcher(start_error=RuntimeError("x")))
    calls: list[int] = []
    events.on_wake(lambda: calls.append(1))
    events.start()
    power.fire()
    assert calls == [1]
    events.stop()


def _detector(clock: Clock, fired: list[int]) -> ClockGapDetector:
    return ClockGapDetector(lambda: fired.append(1), clock, tick_s=30.0, gap_s=60.0)


def test_gap_threshold_edges() -> None:
    clock, fired = Clock(), []
    d = _detector(clock, fired)
    d.tick()
    clock.advance(90)  # exactly tick_s + gap_s
    d.tick()
    assert fired == []
    clock.advance(90.001)
    d.tick()
    assert fired == [1]


def test_normal_tick_does_not_fire_and_reference_advances() -> None:
    clock, fired = Clock(), []
    d = _detector(clock, fired)
    d.tick()
    for _ in range(5):
        clock.advance(31)
        d.tick()
    assert fired == []


def test_backwards_jump_no_wake_and_no_spurious_next_tick() -> None:
    clock, fired = Clock(), []
    d = _detector(clock, fired)
    d.tick()
    clock.advance(-3600)
    d.tick()
    assert fired == []
    clock.advance(30)
    d.tick()
    assert fired == []


def test_detector_callback_error_does_not_escape_thread() -> None:
    clock = Clock()

    calls = threading.Event()

    def boom() -> None:
        calls.set()
        raise RuntimeError

    d = ClockGapDetector(boom, clock, tick_s=0.01, gap_s=0.0)
    d.start()
    clock.advance(100)
    assert calls.wait(2)
    d.stop()
    assert not _detector_threads()


def _detector_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == "scribe-clock-gap"]


def test_stop_joins_thread_and_is_idempotent() -> None:
    events, _, power, network, _ = make()
    events.start()
    assert len(_detector_threads()) == 1
    events.stop()
    assert _detector_threads() == []
    events.stop()
    assert power.stops == 1 and network.stops == 1


def test_start_twice_runs_one_thread() -> None:
    events, _, power, _, detector = make()
    events.start()
    events.start()
    detector.start()
    assert len(_detector_threads()) == 1
    assert power.starts == 1
    events.stop()
    assert _detector_threads() == []


def test_stop_ignores_watcher_stop_error(caplog: pytest.LogCaptureFixture) -> None:
    events, _, _, network, _ = make(power=FakePowerWatcher(stop_error=RuntimeError("secret")))
    events.start()
    with caplog.at_level(logging.INFO):
        events.stop()
    assert network.stops == 1
    assert "secret" not in caplog.text
    assert _detector_threads() == []


def test_events_after_stop_are_ignored() -> None:
    events, _, power, _, _ = make()
    calls: list[int] = []
    events.on_wake(lambda: calls.append(1))
    events.start()
    events.stop()
    power.fire()
    assert calls == []


# --- fix round 1 ---


def test_backwards_jump_does_not_suppress_events() -> None:
    events, clock, power, _, _ = make()
    calls: list[int] = []
    events.on_wake(lambda: calls.append(1))
    events.start()
    power.fire()
    clock.advance(-3600)
    power.fire()
    assert len(calls) == 2
    clock.advance(10)
    power.fire()
    assert len(calls) == 2  # debounced again from the new reference
    events.stop()


@pytest.mark.parametrize("kwargs", [{"tick_s": 0}, {"tick_s": -1.0}, {"gap_s": -0.1}])
def test_detector_rejects_bad_intervals(kwargs: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        ClockGapDetector(lambda: None, Clock(), **kwargs)


def _run_with_timeout(fn: object) -> bool:
    t = threading.Thread(target=fn, daemon=True)  # type: ignore[arg-type]
    t.start()
    t.join(2)
    return not t.is_alive()


def test_callback_may_refire_same_kind_and_register_without_deadlock() -> None:
    events, _, power, _, _ = make()
    calls: list[str] = []

    def reentrant() -> None:
        power.fire()  # dropped by the window, must not deadlock
        events.on_wake(lambda: calls.append("late"))
        calls.append("first")

    events.on_wake(reentrant)
    events.start()
    assert _run_with_timeout(power.fire)
    assert calls == ["first"]
    events.stop()


def test_stale_reference_after_backwards_jump_never_fires() -> None:
    clock, fired = Clock(), []
    d = _detector(clock, fired)
    d.tick()
    clock.advance(-3600)
    d.tick()
    for _ in range(int((3600 + 90) / 30) + 5):
        clock.advance(30)
        d.tick()
    assert fired == []


def test_gap_after_backwards_jump_is_still_detected() -> None:
    clock, fired = Clock(), []
    d = _detector(clock, fired)
    d.tick()
    clock.advance(-3600)
    d.tick()
    clock.advance(100)  # a real sleep right after the correction
    d.tick()
    assert fired == [1]


def test_detector_thread_survives_raising_callback() -> None:
    clock = Clock()
    count = 0
    second = threading.Event()

    def cb() -> None:
        nonlocal count
        count += 1
        clock.advance(10)
        if count == 1:
            raise RuntimeError
        second.set()

    d = ClockGapDetector(cb, clock, tick_s=0.001, gap_s=0.0)
    d.start()
    clock.advance(10)
    assert second.wait(2)
    assert len(_detector_threads()) == 1
    d.stop()


def test_handler_called_after_stop_is_ignored() -> None:
    events, _, power, network, _ = make()
    calls: list[int] = []
    events.on_wake(lambda: calls.append(1))
    events.on_network(lambda: calls.append(2))
    events.start()
    wake_handler, net_handler = power._on_event, network._on_event
    assert wake_handler is not None and net_handler is not None
    events.stop()
    wake_handler()
    net_handler()
    assert calls == []


def test_detector_has_single_owner_and_callback_restored() -> None:
    clock = Clock()
    original = lambda: None  # noqa: E731
    detector = ClockGapDetector(original, clock, tick_s=0.01)
    one = SystemEvents(FakePowerWatcher(), FakeNetworkWatcher(), detector, clock=clock)
    two = SystemEvents(FakePowerWatcher(), FakeNetworkWatcher(), detector, clock=clock)
    assert detector.on_wake is original  # constructing wires nothing
    one.start()
    assert detector.on_wake is not original
    with pytest.raises(RuntimeError):
        two.start()
    one.stop()
    assert detector.on_wake is original
    two.start()
    two.stop()
    assert _detector_threads() == []


def test_raising_clock_drops_event_and_logs_type(caplog: pytest.LogCaptureFixture) -> None:
    class BadClock(Clock):
        broken = False

        def __call__(self) -> datetime:
            if self.broken:
                raise OSError("secret")
            return super().__call__()

    clock = BadClock()
    power = FakePowerWatcher()
    detector = ClockGapDetector(lambda: None, clock, tick_s=0.01)
    events = SystemEvents(power, FakeNetworkWatcher(), detector, clock=clock)
    calls: list[int] = []
    events.on_wake(lambda: calls.append(1))
    events.start()
    clock.broken = True
    with caplog.at_level(logging.INFO):
        power.fire()  # must not raise
    assert calls == []
    assert "OSError" in caplog.text and "secret" not in caplog.text
    events.stop()


def test_watcher_starting_late_is_stopped_when_stop_races() -> None:
    entered, release = threading.Event(), threading.Event()

    class SlowPower(FakePowerWatcher):
        def start(self, on_event):  # type: ignore[no-untyped-def]
            entered.set()
            release.wait(2)
            super().start(on_event)

    power = SlowPower()
    events, _, _, _, _ = make(power=power)
    starter = threading.Thread(target=events.start)
    starter.start()
    assert entered.wait(2)
    stopper = threading.Thread(target=events.stop)
    stopper.start()
    release.set()
    starter.join(2)
    stopper.join(2)
    assert power.stops == 1
    assert _detector_threads() == []


# --- fix round 2 ---


def test_stop_from_detector_thread_callback_while_main_is_stopping() -> None:
    clock = Clock()
    detector = ClockGapDetector(lambda: None, clock, tick_s=0.001, gap_s=0.0)
    events = SystemEvents(FakePowerWatcher(), FakeNetworkWatcher(), detector, clock=clock)
    in_callback = threading.Event()
    nested_returned = threading.Event()

    def callback() -> None:
        in_callback.set()
        deadline = threading.Event()
        for _ in range(2000):  # until the main thread's stop() has begun
            if not events._running:
                break
            deadline.wait(0.001)
        events.stop()
        nested_returned.set()

    events.on_wake(callback)
    events.start()
    clock.advance(10)
    assert in_callback.wait(2)
    assert _run_with_timeout(events.stop)
    assert nested_returned.wait(2)
    assert _detector_threads() == []


def test_stop_from_watcher_thread_while_main_stop_joins_it() -> None:
    go = threading.Event()
    holder: list[SystemEvents] = []

    class JoiningPower(FakePowerWatcher):
        def start(self, on_event):  # type: ignore[no-untyped-def]
            super().start(on_event)
            self.thread = threading.Thread(target=self._body, daemon=True)
            self.thread.start()

        def _body(self) -> None:
            go.wait(2)
            holder[0].stop()

        def stop(self) -> None:
            go.set()
            self.thread.join(5)
            super().stop()

    power = JoiningPower()
    events, _, _, _, _ = make(power=power)
    holder.append(events)
    events.start()
    assert _run_with_timeout(events.stop)
    assert not power.thread.is_alive()
    assert _detector_threads() == []


def test_detector_start_failure_rolls_back() -> None:
    clock = Clock()

    class FailingDetector(ClockGapDetector):
        fail = True

        def start(self) -> None:
            if self.fail:
                raise OSError("no threads")
            super().start()

    original = lambda: None  # noqa: E731
    detector = FailingDetector(original, clock, tick_s=0.01)
    power, network = FakePowerWatcher(), FakeNetworkWatcher()
    events = SystemEvents(power, network, detector, clock=clock)
    with pytest.raises(OSError):
        events.start()
    assert detector.on_wake is original
    assert (power.stops, network.stops) == (1, 1)
    detector.fail = False
    events.start()  # reusable
    assert len(_detector_threads()) == 1
    events.stop()
    assert _detector_threads() == []


# --- fix round 3 ---


def test_thread_start_failure_propagates_original_error_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = Clock()
    original = lambda: None  # noqa: E731
    detector = ClockGapDetector(original, clock, tick_s=0.01)
    power, network = FakePowerWatcher(), FakeNetworkWatcher()
    events = SystemEvents(power, network, detector, clock=clock)
    real_start = threading.Thread.start
    failing = True

    def start(self: threading.Thread) -> None:
        if failing and self.name == "scribe-clock-gap":
            raise RuntimeError("can't start new thread")
        real_start(self)

    monkeypatch.setattr(threading.Thread, "start", start)
    with pytest.raises(RuntimeError, match="can't start"):
        events.start()
    assert detector.on_wake is original
    assert (power.stops, network.stops) == (1, 1)
    failing = False
    other = SystemEvents(FakePowerWatcher(), FakeNetworkWatcher(), detector, clock=clock)
    other.start()  # the detector is released and usable
    assert len(_detector_threads()) == 1
    other.stop()
    assert _detector_threads() == []


def test_detector_stop_raising_still_unbinds_and_stops_watchers(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = Clock()

    class BadStop(ClockGapDetector):
        def stop(self) -> None:
            super().stop()
            raise RuntimeError("secret")

    original = lambda: None  # noqa: E731
    detector = BadStop(original, clock, tick_s=0.01)
    power, network = FakePowerWatcher(), FakeNetworkWatcher()
    events = SystemEvents(power, network, detector, clock=clock)
    events.start()
    with caplog.at_level(logging.INFO):
        events.stop()
    assert detector.on_wake is original
    assert (power.stops, network.stops) == (1, 1)
    assert "RuntimeError" in caplog.text and "secret" not in caplog.text


def test_stop_during_detector_start_leaves_detector_stopped() -> None:
    clock = Clock()
    entered, release = threading.Event(), threading.Event()

    class SlowDetector(ClockGapDetector):
        def start(self) -> None:
            entered.set()
            release.wait(2)
            super().start()

    original = lambda: None  # noqa: E731
    detector = SlowDetector(original, clock, tick_s=0.01)
    events = SystemEvents(FakePowerWatcher(), FakeNetworkWatcher(), detector, clock=clock)
    starter = threading.Thread(target=events.start)
    starter.start()
    assert entered.wait(2)
    events.stop()
    release.set()
    starter.join(2)
    assert not starter.is_alive()
    assert _detector_threads() == []
    assert detector.on_wake is original


def test_start_from_inside_watcher_start_returns_instead_of_deadlocking() -> None:
    holder: list[SystemEvents] = []

    class ReentrantPower(FakePowerWatcher):
        def start(self, on_event):  # type: ignore[no-untyped-def]
            holder[0].start()
            super().start(on_event)

    power = ReentrantPower()
    events, _, _, _, _ = make(power=power)
    holder.append(events)
    assert _run_with_timeout(events.start)
    events.stop()
    assert _detector_threads() == []
