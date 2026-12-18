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

    def boom() -> None:
        raise RuntimeError

    d = ClockGapDetector(boom, clock, tick_s=0.01, gap_s=0.0)
    d.start()
    clock.advance(100)
    done = threading.Event()
    done.wait(0.1)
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
