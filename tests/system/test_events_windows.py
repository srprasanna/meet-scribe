"""Windows wake and network watchers, with fake backends. Runs on any OS."""

import contextlib
import gc
import logging
import queue
import sys
import threading
import weakref
from collections.abc import Callable
from pathlib import Path

import pytest

from scribe.core.ports import WatcherUnavailable
from scribe.system.events import UnavailableWatcher, default_watchers
from scribe.system.events.windows import (
    PBT_APMRESUMEAUTOMATIC,
    PBT_APMRESUMESUSPEND,
    WM_POWERBROADCAST,
    WindowsNetworkWatcher,
    WindowsPowerWatcher,
)

PBT_APMSUSPEND = 0x4
PBT_APMPOWERSTATUSCHANGE = 0xA
PBT_POWERSETTINGCHANGE = 0x8013
WM_TIMECHANGE = 0x1E


class FakePowerApi:
    """Pumps queued messages on the thread that runs `run`, like a real message loop."""

    def __init__(self, open_error: Exception | None = None) -> None:
        self.open_error = open_error
        self.queue: queue.Queue[tuple[int, int] | None] = queue.Queue()
        self.opened_on: threading.Thread | None = None
        self.run_on: threading.Thread | None = None
        self.closed_on: threading.Thread | None = None
        self.quits = 0
        self.closes = 0
        self._on_message: Callable[[int, int], None] | None = None

    def open(self, on_message: Callable[[int, int], None]) -> None:
        self.opened_on = threading.current_thread()
        if self.open_error is not None:
            raise self.open_error
        self._on_message = on_message

    def run(self) -> None:
        self.run_on = threading.current_thread()
        while True:
            item = self.queue.get()
            if item is None:
                return
            assert self._on_message is not None
            self._on_message(*item)

    def quit(self) -> None:
        self.quits += 1
        self.queue.put(None)

    def close(self) -> None:
        self.closes += 1
        self.closed_on = threading.current_thread()

    def post(self, msg: int, wparam: int) -> None:
        self.queue.put((msg, wparam))


def _power(api: FakePowerApi | None = None) -> tuple[WindowsPowerWatcher, FakePowerApi, list[str]]:
    api = api or FakePowerApi()
    calls: list[str] = []
    return WindowsPowerWatcher(api), api, calls


@pytest.mark.parametrize("event", [PBT_APMRESUMEAUTOMATIC, PBT_APMRESUMESUSPEND])
def test_resume_messages_fire_on_the_loop_thread(event: int) -> None:
    watcher, api, _ = _power()
    seen: list[threading.Thread] = []
    got = threading.Event()

    def on_event() -> None:
        seen.append(threading.current_thread())
        got.set()

    watcher.start(on_event)
    try:
        api.post(WM_POWERBROADCAST, event)
        assert got.wait(5)
        assert seen == [api.run_on]
        assert seen[0] is not threading.main_thread()
        assert seen[0].daemon
    finally:
        watcher.stop()


def test_constants_match_windows() -> None:
    assert (WM_POWERBROADCAST, PBT_APMRESUMEAUTOMATIC, PBT_APMRESUMESUSPEND) == (0x218, 0x12, 0x7)


def test_other_messages_do_not_fire() -> None:
    watcher, api, _ = _power()
    count = 0
    got = threading.Event()

    def on_event() -> None:
        nonlocal count
        count += 1
        got.set()

    watcher.start(on_event)
    try:
        for wparam in (PBT_APMSUSPEND, PBT_APMPOWERSTATUSCHANGE, PBT_POWERSETTINGCHANGE):
            api.post(WM_POWERBROADCAST, wparam)
        api.post(WM_TIMECHANGE, PBT_APMRESUMEAUTOMATIC)  # right wParam, wrong message
        api.post(WM_POWERBROADCAST, PBT_APMRESUMESUSPEND)  # sentinel: handled after the others
        assert got.wait(5)
        assert count == 1
    finally:
        watcher.stop()


def test_a_failing_callback_is_logged_by_type_and_does_not_kill_the_loop(
    caplog: pytest.LogCaptureFixture,
) -> None:
    watcher, api, _ = _power()
    calls = 0
    second = threading.Event()

    def on_event() -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("secret-os-detail")
        second.set()

    watcher.start(on_event)
    try:
        with caplog.at_level(logging.DEBUG):
            api.post(WM_POWERBROADCAST, PBT_APMRESUMEAUTOMATIC)
            api.post(WM_POWERBROADCAST, PBT_APMRESUMEAUTOMATIC)
            assert second.wait(5)
    finally:
        watcher.stop()
    assert "RuntimeError" in caplog.text
    assert "secret-os-detail" not in caplog.text


def test_window_is_created_and_destroyed_on_the_loop_thread() -> None:
    watcher, api, _ = _power()
    watcher.start(lambda: None)
    watcher.stop()
    assert api.opened_on is api.run_on is api.closed_on
    assert api.opened_on is not None and api.opened_on is not threading.current_thread()
    assert api.closes == 1 and api.quits == 1
    assert not api.opened_on.is_alive()


def test_stop_is_idempotent_and_safe_before_start() -> None:
    watcher, api, _ = _power()
    watcher.stop()
    assert api.quits == 0 and api.closes == 0
    watcher.start(lambda: None)
    watcher.stop()
    watcher.stop()
    assert api.quits == 1 and api.closes == 1


def test_backend_that_raises_on_open_makes_start_raise_unavailable(
    caplog: pytest.LogCaptureFixture,
) -> None:
    api = FakePowerApi(open_error=OSError("WinError 1400 secret text"))
    watcher = WindowsPowerWatcher(api)
    with caplog.at_level(logging.DEBUG), pytest.raises(WatcherUnavailable) as caught:
        watcher.start(lambda: None)
    assert "secret text" not in str(caught.value) and "1400" not in str(caught.value)
    assert "secret text" not in caplog.text and "1400" not in caplog.text
    assert "OSError" in caplog.text
    assert api.opened_on is not None and not api.opened_on.is_alive()  # no leaked thread
    watcher.stop()  # still safe
    assert api.quits == 0


def test_start_twice_does_not_start_a_second_loop() -> None:
    watcher, api, _ = _power()
    watcher.start(lambda: None)
    try:
        first = api.run_on
        watcher.start(lambda: None)
        assert api.run_on is first
    finally:
        watcher.stop()
    assert api.closes == 1


# ---- network ---------------------------------------------------------------------------


class FakeNetworkApi:
    def __init__(self, register_error: Exception | None = None) -> None:
        self.register_error = register_error
        self.registrations: list[object] = []
        self.unregistered: list[object] = []
        self.on_change: Callable[[], None] | None = None

    def register(self, on_change: Callable[[], None]) -> object:
        if self.register_error is not None:
            raise self.register_error
        self.on_change = on_change
        handle = _Handle()
        self.registrations.append(handle)
        return handle

    def unregister(self, registration: object) -> None:
        self.unregistered.append(registration)

    def notify(self) -> None:
        assert self.on_change is not None
        self.on_change()


class _Handle:
    pass


class FakeTimer:
    def __init__(self, delay: float, fn: Callable[[], None]) -> None:
        self.delay = delay
        self.fn = fn
        self.started = False
        self.cancelled = False

    def start(self) -> None:
        self.started = True

    def cancel(self) -> None:
        self.cancelled = True

    def fire(self) -> None:
        if not self.cancelled:
            self.fn()


class Timers:
    def __init__(self) -> None:
        self.made: list[FakeTimer] = []

    def __call__(self, delay: float, fn: Callable[[], None]) -> FakeTimer:
        timer = FakeTimer(delay, fn)
        self.made.append(timer)
        return timer

    @property
    def live(self) -> list[FakeTimer]:
        return [t for t in self.made if t.started and not t.cancelled]


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def _net(
    api: FakeNetworkApi | None = None, clock: Clock | None = None
) -> tuple[WindowsNetworkWatcher, FakeNetworkApi, Timers, list[int]]:
    api = api or FakeNetworkApi()
    timers = Timers()
    events: list[int] = []
    watcher = WindowsNetworkWatcher(api, timer_factory=timers, clock=clock or Clock())
    return watcher, api, timers, events


def test_a_continuous_stream_fires_after_at_most_max_wait() -> None:
    clock = Clock()
    watcher, api, timers, events = _net(clock=clock)
    watcher.start(lambda: events.append(1))
    elapsed = 0.0
    while True:
        api.notify()
        timer = timers.made[-1]
        if elapsed + timer.delay >= 10.0:
            break
        clock.now += 1.0
        elapsed += 1.0
        assert elapsed < 20
    assert elapsed + timer.delay == 10.0  # capped exactly at max_wait
    timer.fire()
    assert events == [1]
    api.notify()  # the next burst starts a fresh window
    assert timers.made[-1].delay == 2.0


def test_a_superseded_timer_firing_late_produces_no_event() -> None:
    watcher, api, timers, events = _net()
    watcher.start(lambda: events.append(1))
    api.notify()
    old = timers.made[-1]
    api.notify()  # re-arms; `old` was cancelled but may already be running
    old.fn()
    assert events == []
    timers.made[-1].fire()
    assert events == [1]


def test_start_timeout_quits_the_loop_and_a_late_open_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("scribe.system.events.windows.START_TIMEOUT_S", 0.05)
    release = threading.Event()

    class SlowApi(FakePowerApi):
        def open(self, on_message: Callable[[int, int], None]) -> None:
            self.opened_on = threading.current_thread()
            release.wait(5)
            super().open(on_message)

    api = SlowApi()
    watcher = WindowsPowerWatcher(api)
    with pytest.raises(WatcherUnavailable):
        watcher.start(lambda: None)
    assert api.quits == 1
    release.set()
    assert api.opened_on is not None
    api.opened_on.join(5)
    assert api.closes == 1 and not api.opened_on.is_alive()


def test_stop_during_a_slow_start_returns_promptly_and_quits_the_late_loop() -> None:
    release = threading.Event()

    class SlowApi(FakePowerApi):
        def open(self, on_message: Callable[[int, int], None]) -> None:
            self.opened_on = threading.current_thread()
            release.wait(10)
            super().open(on_message)

    api = SlowApi()
    watcher = WindowsPowerWatcher(api)
    starter = threading.Thread(target=lambda: _swallow(watcher))
    starter.start()
    while api.opened_on is None:
        threading.Event().wait(0.005)
    stopper = threading.Thread(target=watcher.stop)
    stopper.start()
    stopper.join(1)
    assert not stopper.is_alive()  # `stop` did not wait for the slow `open`
    release.set()
    starter.join(5)
    api.opened_on.join(5)
    assert api.quits >= 1 and api.closes == 1


def _swallow(watcher: WindowsPowerWatcher) -> None:
    with contextlib.suppress(WatcherUnavailable):
        watcher.start(lambda: None)


def test_binding_uses_the_real_iphlpapi_export_name() -> None:
    """The real module cannot load here: guard the one name that was once misspelled."""
    source = Path(__file__).parents[2].joinpath("src/scribe/system/events/windows.py")
    text = source.read_text(encoding="utf-8")
    assert "CancelMibChangeNotify2" in text
    assert "CancelMipChangeNotify" not in text


def test_a_burst_of_notifications_fires_once_after_the_settle_delay() -> None:
    watcher, api, timers, events = _net()
    watcher.start(lambda: events.append(1))
    for _ in range(5):
        api.notify()
    assert events == []  # nothing before the burst settles
    assert len(timers.live) == 1 and timers.live[0].delay == 2.0
    timers.live[0].fire()
    assert events == [1]
    api.notify()  # a later burst is a new event
    timers.made[-1].fire()
    assert events == [1, 1]


def test_registration_does_not_ask_for_the_initial_notification() -> None:
    watcher, api, timers, events = _net()
    watcher.start(lambda: events.append(1))
    assert api.registrations and timers.made == []  # registering alone starts nothing
    assert events == []


def test_stop_unregisters_once_cancels_pending_and_is_idempotent() -> None:
    watcher, api, timers, events = _net()
    watcher.start(lambda: events.append(1))
    api.notify()
    pending = timers.made[-1]
    watcher.stop()
    watcher.stop()
    assert api.unregistered == api.registrations and len(api.unregistered) == 1
    assert pending.cancelled
    pending.fn()  # a timer that already fired concurrently is ignored
    assert events == []


def test_stop_before_start_is_safe() -> None:
    watcher, api, _, _ = _net()
    watcher.stop()
    assert api.unregistered == []


def test_notifications_after_stop_are_ignored() -> None:
    watcher, api, timers, events = _net()
    watcher.start(lambda: events.append(1))
    watcher.stop()
    api.notify()
    assert timers.made == [] and events == []


def test_backend_that_raises_on_register_makes_start_raise_unavailable(
    caplog: pytest.LogCaptureFixture,
) -> None:
    watcher, _, _, _ = _net(FakeNetworkApi(OSError("WinError 87 secret text")))
    with caplog.at_level(logging.DEBUG), pytest.raises(WatcherUnavailable) as caught:
        watcher.start(lambda: None)
    assert "secret text" not in str(caught.value) and "87" not in str(caught.value)
    assert "secret text" not in caplog.text and "87" not in caplog.text
    assert "OSError" in caplog.text
    watcher.stop()


def test_a_failing_callback_is_logged_by_type_only(caplog: pytest.LogCaptureFixture) -> None:
    watcher, api, timers, _ = _net()

    def boom() -> None:
        raise RuntimeError("secret-detail")

    watcher.start(boom)
    api.notify()
    with caplog.at_level(logging.DEBUG):
        timers.live[0].fire()
    assert "RuntimeError" in caplog.text and "secret-detail" not in caplog.text


def test_the_watcher_keeps_the_registration_alive_until_stop() -> None:
    """The real registration holds the ctypes callback; a collected one crashes the process."""
    watcher, api, _, _ = _net()
    watcher.start(lambda: None)
    ref = weakref.ref(api.registrations[0])  # type: ignore[arg-type]
    api.registrations.clear()
    gc.collect()
    assert ref() is not None
    watcher.stop()
    api.unregistered.clear()
    gc.collect()
    assert ref() is None


# ---- default_watchers ------------------------------------------------------------------


def test_default_watchers_choose_by_platform() -> None:
    power, network = default_watchers(platform="win32")
    assert type(power).__name__ == "WindowsPowerWatcher"
    assert type(network).__name__ == "WindowsNetworkWatcher"


@pytest.mark.parametrize("platform", ["linux", "darwin", "freebsd"])
def test_other_platforms_get_watchers_that_are_unavailable(platform: str) -> None:
    power, network = default_watchers(platform=platform)
    for watcher in (power, network):
        assert isinstance(watcher, UnavailableWatcher)
        with pytest.raises(WatcherUnavailable):
            watcher.start(lambda: None)
        watcher.stop()  # safe


@pytest.mark.skipif(sys.platform == "win32", reason="the real binding is Windows only")
def test_real_binding_is_refused_off_windows() -> None:
    with pytest.raises(WatcherUnavailable):
        WindowsPowerWatcher().start(lambda: None)
    with pytest.raises(WatcherUnavailable):
        WindowsNetworkWatcher().start(lambda: None)
