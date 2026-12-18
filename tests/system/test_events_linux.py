"""Linux wake and network watchers, with a fake D-Bus. Runs on any OS; no real bus."""

import logging
import threading
from collections.abc import Callable
from typing import Any

import pytest

from scribe.core.ports import WatcherUnavailable
from scribe.system.events import default_watchers
from scribe.system.events.linux import (
    JeepneyBus,
    LinuxNetworkWatcher,
    LinuxPowerWatcher,
    SignalRule,
)

Callback = Callable[[tuple[Any, ...]], None]


class FakeBus:
    """A `DbusSignals` that delivers `emit`ted signals synchronously."""

    def __init__(self, start_error: Exception | None = None) -> None:
        self.start_error = start_error
        self.subscriptions: list[tuple[SignalRule, Callback]] = []
        self.starts = 0
        self.stops = 0
        self.running = False

    def subscribe(self, rule: SignalRule, callback: Callback) -> None:
        self.subscriptions.append((rule, callback))

    def start(self) -> None:
        self.starts += 1
        if self.start_error is not None:
            raise self.start_error
        self.running = True

    def stop(self) -> None:
        self.stops += 1
        self.running = False
        self.subscriptions.clear()  # the contract: stop forgets subscriptions

    def emit(self, interface: str, member: str, body: tuple[Any, ...]) -> None:
        if not self.running:
            return
        for rule, callback in list(self.subscriptions):
            if rule.interface == interface and rule.member == member:
                callback(body)


LOGIN1 = "org.freedesktop.login1.Manager"
NM = "org.freedesktop.NetworkManager"
PROPS = "org.freedesktop.DBus.Properties"
NETWORKD = "org.freedesktop.network1.Manager"


def started_power() -> tuple[FakeBus, LinuxPowerWatcher, list[int]]:
    bus, hits = FakeBus(), []
    watcher = LinuxPowerWatcher(bus)
    watcher.start(lambda: hits.append(1))
    return bus, watcher, hits


def started_network() -> tuple[FakeBus, LinuxNetworkWatcher, list[int]]:
    bus, hits = FakeBus(), []
    watcher = LinuxNetworkWatcher(bus)
    watcher.start(lambda: hits.append(1))
    return bus, watcher, hits


# ---- power -------------------------------------------------------------------------------


def test_power_ignores_going_to_sleep() -> None:
    bus, _, hits = started_power()
    bus.emit(LOGIN1, "PrepareForSleep", (True,))
    assert hits == []


def test_power_fires_on_wake() -> None:
    bus, _, hits = started_power()
    bus.emit(LOGIN1, "PrepareForSleep", (False,))
    assert hits == [1]


@pytest.mark.parametrize("body", [(), ("false",), (None,), (1,)])
def test_power_ignores_malformed_bodies(body: tuple[Any, ...]) -> None:
    bus, _, hits = started_power()
    bus.emit(LOGIN1, "PrepareForSleep", body)
    assert hits == []


def test_power_listens_on_the_system_login_manager() -> None:
    bus, _, _ = started_power()
    ((rule, _),) = bus.subscriptions
    assert rule.interface == LOGIN1
    assert rule.member == "PrepareForSleep"
    assert rule.path == "/org/freedesktop/login1"


# ---- network: NetworkManager -------------------------------------------------------------


@pytest.mark.parametrize("state", [0, 10, 20, 30, 40, 50, 59])
def test_nm_below_connected_site_is_ignored(state: int) -> None:
    bus, _, hits = started_network()
    bus.emit(NM, "StateChanged", (state,))
    assert hits == []


@pytest.mark.parametrize("state", [60, 70])
def test_nm_connected_fires(state: int) -> None:
    bus, _, hits = started_network()
    bus.emit(NM, "StateChanged", (state,))
    assert hits == [1]


@pytest.mark.parametrize("body", [(), ("70",), (None,), (True,)])
def test_nm_malformed_bodies_are_ignored(body: tuple[Any, ...]) -> None:
    bus, _, hits = started_network()
    bus.emit(NM, "StateChanged", body)
    assert hits == []


# ---- network: systemd-networkd -----------------------------------------------------------


def props(
    state: object, *, interface: str = NETWORKD, key: str = "OperationalState"
) -> tuple[Any, ...]:
    return (interface, {key: state}, [])


def test_networkd_degraded_is_ignored() -> None:
    bus, _, hits = started_network()
    bus.emit(PROPS, "PropertiesChanged", props("degraded"))
    assert hits == []


@pytest.mark.parametrize("state", ["routable", "online"])
def test_networkd_routable_or_online_fires(state: str) -> None:
    bus, _, hits = started_network()
    bus.emit(PROPS, "PropertiesChanged", props(state))
    assert hits == [1]


def test_networkd_accepts_a_jeepney_variant() -> None:
    bus, _, hits = started_network()
    bus.emit(PROPS, "PropertiesChanged", props(("s", "routable")))
    assert hits == [1]


@pytest.mark.parametrize("state", ["off", "no-carrier", "carrier", "dormant", "enslaved", "", None])
def test_networkd_other_states_are_ignored(state: object) -> None:
    bus, _, hits = started_network()
    bus.emit(PROPS, "PropertiesChanged", props(state))
    assert hits == []


def test_networkd_other_properties_and_interfaces_are_ignored() -> None:
    bus, _, hits = started_network()
    bus.emit(PROPS, "PropertiesChanged", props("routable", key="AddressState"))
    bus.emit(PROPS, "PropertiesChanged", props("routable", interface="org.example.Other"))
    bus.emit(PROPS, "PropertiesChanged", ("only-one",))
    assert hits == []


def test_network_rules_match_both_sources() -> None:
    bus, _, _ = started_network()
    rules = {(r.interface, r.member): r for r, _ in bus.subscriptions}
    assert rules[(NM, "StateChanged")].path == "/org/freedesktop/NetworkManager"
    networkd = rules[(PROPS, "PropertiesChanged")]
    assert networkd.path == "/org/freedesktop/network1"
    assert networkd.sender == "org.freedesktop.network1"
    assert networkd.arg0 == NETWORKD


# ---- lifecycle and failure ---------------------------------------------------------------


@pytest.mark.parametrize("error", [OSError("no socket"), KeyError("DBUS_SYSTEM_BUS_ADDRESS")])
@pytest.mark.parametrize(
    ("make", "message"),
    [
        (LinuxPowerWatcher, "Wake events could not be watched"),
        (LinuxNetworkWatcher, "Network changes could not be watched"),
    ],
)
def test_no_system_bus_is_unavailable_with_a_fixed_message_and_no_thread(
    error: Exception,
    make: Callable[[FakeBus], LinuxPowerWatcher | LinuxNetworkWatcher],
    message: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    before = set(threading.enumerate())
    bus = FakeBus(start_error=error)
    watcher = make(bus)
    with caplog.at_level(logging.DEBUG), pytest.raises(WatcherUnavailable) as raised:
        watcher.start(lambda: None)
    assert str(raised.value) == message
    assert set(threading.enumerate()) <= before
    assert type(error).__name__ in caplog.text
    assert "no socket" not in caplog.text
    watcher.stop()  # safe after a failed start


def test_a_failed_start_can_be_retried() -> None:
    bus = FakeBus(start_error=OSError())
    hits: list[int] = []
    watcher = LinuxPowerWatcher(bus)
    with pytest.raises(WatcherUnavailable):
        watcher.start(lambda: hits.append(1))
    bus.start_error = None
    watcher.start(lambda: hits.append(1))
    bus.emit(LOGIN1, "PrepareForSleep", (False,))
    assert hits == [1]
    assert len(bus.subscriptions) == 1


def test_start_twice_subscribes_once() -> None:
    bus, watcher, hits = started_power()
    watcher.start(lambda: hits.append(2))
    assert bus.starts == 1
    bus.emit(LOGIN1, "PrepareForSleep", (False,))
    assert hits == [1]


def test_stop_is_idempotent_and_silences_events() -> None:
    bus, watcher, hits = started_network()
    watcher.stop()
    watcher.stop()
    assert bus.stops == 1
    bus.running = True  # even a late signal is dropped
    bus.emit(NM, "StateChanged", (70,))
    assert hits == []


def test_stop_without_start_is_safe() -> None:
    bus = FakeBus()
    LinuxPowerWatcher(bus).stop()
    assert bus.stops == 0


def test_restart_after_stop_works() -> None:
    bus, watcher, hits = started_power()
    watcher.stop()
    watcher.start(lambda: hits.append(2))
    bus.emit(LOGIN1, "PrepareForSleep", (False,))
    assert hits == [2]


def test_callback_failures_are_logged_by_type_only(caplog: pytest.LogCaptureFixture) -> None:
    bus = FakeBus()
    watcher = LinuxNetworkWatcher(bus)

    def boom() -> None:
        raise ValueError("Board meeting with alice@example.com")

    watcher.start(boom)
    with caplog.at_level(logging.DEBUG):
        bus.emit(NM, "StateChanged", (70,))
        bus.emit(PROPS, "PropertiesChanged", props("routable"))
    assert "ValueError" in caplog.text
    assert "alice@example.com" not in caplog.text
    assert "Board meeting" not in caplog.text
    assert all(r.exc_info is None for r in caplog.records)


def test_signal_contents_are_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    bus, _, _ = started_network()
    with caplog.at_level(logging.DEBUG):
        bus.emit(PROPS, "PropertiesChanged", props("routable", key="SECRET-KEY"))
        bus.emit(NM, "StateChanged", (70,))
    assert "SECRET-KEY" not in caplog.text


# ---- default_watchers --------------------------------------------------------------------


def test_default_watchers_on_linux_are_real_and_do_not_connect_until_started() -> None:
    power, network = default_watchers(platform="linux")
    assert isinstance(power, LinuxPowerWatcher)
    assert isinstance(network, LinuxNetworkWatcher)
    power.stop()
    network.stop()  # nothing was opened


# ---- the jeepney binding, over a fake connection -----------------------------------------


class FakeConnection:
    def __init__(self) -> None:
        self.sent: list[Any] = []
        self.inbox: list[Any] = []
        self.closed = threading.Event()
        self.reply_error = False
        self._cv = threading.Condition()

    def send_and_get_reply(self, message: Any, timeout: float | None = None) -> Any:
        from jeepney import MessageType, new_error, new_method_return

        self.sent.append(message)
        if self.reply_error:
            return new_error(message, "org.freedesktop.DBus.Error.AccessDenied")
        assert timeout is not None and timeout > 0  # bounded
        assert MessageType.method_return
        return new_method_return(message)

    def push(self, message: Any) -> None:
        with self._cv:
            self.inbox.append(message)
            self._cv.notify_all()

    def receive(self, timeout: float | None = None) -> Any:
        with self._cv:
            if not self.inbox and not self.closed.is_set():
                self._cv.wait(timeout)
            if self.inbox:
                return self.inbox.pop(0)
        raise TimeoutError

    def close(self) -> None:
        self.closed.set()


def signal(interface: str, member: str, path: str, signature: str, body: tuple[Any, ...]) -> Any:
    from jeepney import DBusAddress, new_signal

    return new_signal(
        DBusAddress(path, bus_name=":1.1", interface=interface), member, signature, body
    )


@pytest.fixture
def jeepney_installed() -> None:
    pytest.importorskip("jeepney")


@pytest.mark.usefixtures("jeepney_installed")
def test_jeepney_bus_subscribes_dispatches_and_stops_cleanly() -> None:
    conn = FakeConnection()
    bus = JeepneyBus(connect=lambda: conn, poll_s=0.01)
    bodies: list[tuple[Any, ...]] = []
    bus.subscribe(
        SignalRule(LOGIN1, "PrepareForSleep", path="/org/freedesktop/login1"), bodies.append
    )
    before = set(threading.enumerate())
    bus.start()
    assert len(conn.sent) == 1  # subscribed before start returned
    listener = (set(threading.enumerate()) - before).pop()
    other = signal(LOGIN1, "Other", "/org/freedesktop/login1", "b", (False,))
    wrong_path = signal(LOGIN1, "PrepareForSleep", "/elsewhere", "b", (False,))
    wanted = signal(LOGIN1, "PrepareForSleep", "/org/freedesktop/login1", "b", (False,))
    for message in (other, wrong_path, wanted):
        conn.push(message)
    deadline = threading.Event()
    for _ in range(200):
        if bodies:
            break
        deadline.wait(0.01)
    assert bodies == [(False,)]
    assert listener.name == "scribe-dbus-signals"
    bus.stop()
    bus.stop()  # idempotent
    assert not listener.is_alive()
    assert conn.closed.is_set()
    assert set(threading.enumerate()) <= before


@pytest.mark.usefixtures("jeepney_installed")
def test_jeepney_bus_failed_match_closes_and_leaves_no_thread() -> None:
    conn = FakeConnection()
    conn.reply_error = True
    bus = JeepneyBus(connect=lambda: conn)
    bus.subscribe(SignalRule(LOGIN1, "PrepareForSleep"), lambda body: None)
    before = set(threading.enumerate())
    with pytest.raises(OSError, match="AddMatch failed"):
        bus.start()
    assert conn.closed.is_set()
    assert set(threading.enumerate()) <= before


@pytest.mark.usefixtures("jeepney_installed")
def test_jeepney_bus_connect_failure_propagates_and_leaves_no_thread() -> None:
    def connect() -> Any:
        raise FileNotFoundError("/run/dbus/system_bus_socket")

    bus = JeepneyBus(connect=connect)
    before = set(threading.enumerate())
    with pytest.raises(FileNotFoundError):
        bus.start()
    assert set(threading.enumerate()) <= before


@pytest.mark.usefixtures("jeepney_installed")
def test_jeepney_bus_callback_failure_does_not_stop_the_loop(
    caplog: pytest.LogCaptureFixture,
) -> None:
    conn = FakeConnection()
    bus = JeepneyBus(connect=lambda: conn, poll_s=0.01)
    seen: list[int] = []

    def callback(body: tuple[Any, ...]) -> None:
        seen.append(1)
        raise RuntimeError("secret title")

    bus.subscribe(SignalRule(LOGIN1, "PrepareForSleep"), callback)
    with caplog.at_level(logging.DEBUG):
        bus.start()
        for _ in range(2):
            conn.push(signal(LOGIN1, "PrepareForSleep", "/x", "b", (False,)))
        done = threading.Event()
        for _ in range(200):
            if len(seen) == 2:
                break
            done.wait(0.01)
        bus.stop()
    assert seen == [1, 1]
    assert "RuntimeError" in caplog.text
    assert "secret title" not in caplog.text
