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


def test_stop_is_idempotent_and_silences_events(caplog: pytest.LogCaptureFixture) -> None:
    bus, watcher, hits = started_network()
    late = [callback for _, callback in bus.subscriptions]  # kept past `stop`
    watcher.stop()
    watcher.stop()
    assert bus.stops == 1
    caplog.set_level(logging.DEBUG)
    for callback in late:  # a signal already in flight when stop ran
        callback((70,))
        callback(("org.freedesktop.network1.Manager", {"OperationalState": "routable"}, []))
    assert hits == []
    assert caplog.records == []  # dropped by the guard, not by a swallowed failure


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
        from jeepney import (  # pyright: ignore[reportMissingImports]
            MessageType,
            new_error,
            new_method_return,
        )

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
    from jeepney import DBusAddress, new_signal  # pyright: ignore[reportMissingImports]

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


# ---- more of the jeepney binding ---------------------------------------------------------


def wait_for(condition: Callable[[], bool]) -> bool:
    gate = threading.Event()
    for _ in range(300):
        if condition():
            return True
        gate.wait(0.01)
    return condition()


def new_listener(bus: JeepneyBus, before: set[threading.Thread]) -> threading.Thread:
    return (set(threading.enumerate()) - before).pop()


@pytest.mark.usefixtures("jeepney_installed")
def test_jeepney_bus_survives_quiet_polls() -> None:
    conn = FakeConnection()
    bus = JeepneyBus(connect=lambda: conn, poll_s=0.01)
    bodies: list[tuple[Any, ...]] = []
    bus.subscribe(SignalRule(LOGIN1, "PrepareForSleep"), bodies.append)
    before = set(threading.enumerate())
    bus.start()
    listener = new_listener(bus, before)
    threading.Event().wait(0.15)  # many empty polls: `receive` raises TimeoutError
    assert listener.is_alive()
    conn.push(signal(LOGIN1, "PrepareForSleep", "/x", "b", (False,)))
    assert wait_for(lambda: bodies == [(False,)])
    assert listener.is_alive()
    bus.stop()


@pytest.mark.usefixtures("jeepney_installed")
@pytest.mark.parametrize("failing", [False, True])
def test_jeepney_bus_never_logs_signal_contents(
    failing: bool, caplog: pytest.LogCaptureFixture
) -> None:
    conn = FakeConnection()
    bus = JeepneyBus(connect=lambda: conn, poll_s=0.01)
    seen: list[int] = []

    def callback(body: tuple[Any, ...]) -> None:
        seen.append(1)
        if failing:
            raise RuntimeError("SENTINEL-TITLE")

    bus.subscribe(SignalRule(LOGIN1, "PrepareForSleep"), callback)
    with caplog.at_level(logging.DEBUG):
        bus.start()
        conn.push(signal(LOGIN1, "PrepareForSleep", "/x", "s", ("SENTINEL-TITLE",)))
        assert wait_for(lambda: seen == [1])
        bus.stop()
    assert "SENTINEL-TITLE" not in caplog.text
    assert all(r.exc_info is None for r in caplog.records)


@pytest.mark.parametrize("make", [LinuxPowerWatcher, LinuxNetworkWatcher])
def test_start_failure_hides_the_vendor_error(
    make: Callable[[FakeBus], LinuxPowerWatcher | LinuxNetworkWatcher],
) -> None:
    watcher = make(FakeBus(start_error=OSError("SENTINEL")))
    with pytest.raises(WatcherUnavailable) as raised:
        watcher.start(lambda: None)
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__ is True


@pytest.mark.usefixtures("jeepney_installed")
def test_jeepney_bus_dispatch_filters() -> None:
    conn = FakeConnection()
    bus = JeepneyBus(connect=lambda: conn, poll_s=0.01)
    power: list[tuple[Any, ...]] = []
    networkd: list[tuple[Any, ...]] = []
    bus.subscribe(SignalRule(LOGIN1, "PrepareForSleep"), power.append)
    bus.subscribe(SignalRule(PROPS, "PropertiesChanged", path="/p", arg0=NETWORKD), networkd.append)
    bus.start()
    from jeepney import DBusAddress, new_error, new_method_call, new_method_return  # pyright: ignore[reportMissingImports]

    call = new_method_call(DBusAddress("/p", bus_name="a.b", interface=LOGIN1), "PrepareForSleep")
    wrong_interface = signal("org.example.Other", "PrepareForSleep", "/x", "b", (False,))
    wrong_arg0 = signal(PROPS, "PropertiesChanged", "/p", "s", ("org.example.Other",))
    empty_body = signal(PROPS, "PropertiesChanged", "/p", "", ())
    for message in (wrong_interface, wrong_arg0, empty_body):
        conn.push(message)
    conn.push(new_method_return(call))
    conn.push(new_error(call, "org.freedesktop.DBus.Error.Failed"))
    marker = signal(LOGIN1, "PrepareForSleep", "/x", "b", (False,))
    conn.push(marker)  # processed after all the above
    assert wait_for(lambda: power == [(False,)])
    bus.stop()
    assert networkd == []
    assert power == [(False,)]


@pytest.mark.usefixtures("jeepney_installed")
def test_jeepney_bus_sends_precise_match_rules() -> None:
    conn = FakeConnection()
    bus = JeepneyBus(connect=lambda: conn)
    bus.subscribe(SignalRule(LOGIN1, "PrepareForSleep", path="/org/freedesktop/login1"), print)
    bus.subscribe(
        SignalRule(
            PROPS,
            "PropertiesChanged",
            path="/org/freedesktop/network1",
            sender="org.freedesktop.network1",
            arg0=NETWORKD,
        ),
        print,
    )
    bus.start()
    bus.stop()
    rules = [str(m.body[0]) for m in conn.sent]
    assert len(rules) == 2
    for rule in rules:
        assert "type='signal'" in rule
    assert "member='PrepareForSleep'" in rules[0]
    assert "path='/org/freedesktop/login1'" in rules[0]
    assert "sender" not in rules[0]
    assert "arg0" not in rules[0]
    assert "sender='org.freedesktop.network1'" in rules[1]
    assert "path='/org/freedesktop/network1'" in rules[1]
    assert "interface='org.freedesktop.DBus.Properties'" in rules[1]
    assert "member='PropertiesChanged'" in rules[1]
    assert "arg0='org.freedesktop.network1.Manager'" in rules[1]


@pytest.mark.usefixtures("jeepney_installed")
def test_jeepney_bus_lifecycle() -> None:
    conns: list[FakeConnection] = []

    def connect() -> FakeConnection:
        conns.append(FakeConnection())
        return conns[-1]

    bus = JeepneyBus(connect=connect, poll_s=0.01)
    bodies: list[tuple[Any, ...]] = []
    rule = SignalRule(LOGIN1, "PrepareForSleep")
    bus.subscribe(rule, bodies.append)
    before = set(threading.enumerate())
    bus.start()
    bus.start()  # idempotent
    assert len(conns) == 1
    listener = new_listener(bus, before)
    assert listener.daemon is True
    bus.stop()
    assert not listener.is_alive()
    # stop forgot the subscription: a restart delivers nothing until it is subscribed again
    bus.start()
    conns[-1].push(signal(LOGIN1, "PrepareForSleep", "/x", "b", (False,)))
    threading.Event().wait(0.1)
    assert bodies == []
    bus.stop()
    bus.subscribe(rule, bodies.append)
    bus.start()
    assert len(conns) == 3
    conns[-1].push(signal(LOGIN1, "PrepareForSleep", "/x", "b", (False,)))
    assert wait_for(lambda: bodies == [(False,)])
    bus.stop()
    assert set(threading.enumerate()) <= before


@pytest.mark.usefixtures("jeepney_installed")
def test_jeepney_bus_callback_may_stop_the_bus() -> None:
    conn = FakeConnection()
    bus = JeepneyBus(connect=lambda: conn, poll_s=0.01)
    outcome: list[str] = []

    def callback(body: tuple[Any, ...]) -> None:
        try:
            bus.stop()  # on the listener thread: must not join itself or deadlock
            outcome.append("stopped")
        except BaseException as exc:
            outcome.append(type(exc).__name__)

    bus.subscribe(SignalRule(LOGIN1, "PrepareForSleep"), callback)
    before = set(threading.enumerate())
    bus.start()
    listener = new_listener(bus, before)
    conn.push(signal(LOGIN1, "PrepareForSleep", "/x", "b", (False,)))
    assert wait_for(lambda: outcome == ["stopped"])
    listener.join(5)
    assert not listener.is_alive()
    assert conn.closed.is_set()


@pytest.mark.usefixtures("jeepney_installed")
def test_jeepney_bus_survives_a_malformed_message(caplog: pytest.LogCaptureFixture) -> None:
    from jeepney import DBusAddress, new_signal  # pyright: ignore[reportMissingImports]

    conn = FakeConnection()
    bus = JeepneyBus(connect=lambda: conn, poll_s=0.01)
    bodies: list[tuple[Any, ...]] = []
    bus.subscribe(SignalRule(LOGIN1, "PrepareForSleep"), bodies.append)
    before = set(threading.enumerate())
    with caplog.at_level(logging.DEBUG):
        bus.start()
        listener = new_listener(bus, before)
        broken = new_signal(DBusAddress("/x", bus_name=":1.1", interface=LOGIN1), "PrepareForSleep")
        broken.body = None  # type: ignore[assignment]
        conn.push(broken)
        conn.push(signal(LOGIN1, "PrepareForSleep", "/x", "b", (False,)))
        assert wait_for(lambda: bodies == [(False,)])
        assert listener.is_alive()
        bus.stop()
    assert "TypeError" in caplog.text


# ---- end to end --------------------------------------------------------------------------


def test_watcher_over_a_jeepney_bus_without_a_system_bus() -> None:
    def connect() -> Any:
        raise OSError("no socket")

    before = set(threading.enumerate())
    watcher = LinuxPowerWatcher(JeepneyBus(connect=connect))
    with pytest.raises(WatcherUnavailable):
        watcher.start(lambda: None)
    assert set(threading.enumerate()) <= before
    watcher.stop()
