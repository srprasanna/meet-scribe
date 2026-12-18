"""Linux wake and network watchers over D-Bus (calendar-sync: Wake on Linux, Network returns).

Both watchers take a small `DbusSignals` backend (a match rule plus a callback, start/stop), so
tests inject a fake and run on any OS. The real backend, `JeepneyBus`, is the only code that
touches `jeepney`; it connects to the system bus when `start` is called, never at import or
construction.

Callbacks run on the backend's D-Bus thread. A burst of signals is not coalesced here: the
30 s debounce in `SystemEvents` is downstream of every watcher.

Nothing here logs signal contents or D-Bus error text: only exception type names.
"""

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from scribe.core.ports import WatcherUnavailable

log = logging.getLogger(__name__)

START_TIMEOUT_S = 5.0
STOP_TIMEOUT_S = 5.0
POLL_S = 0.5

_LOGIN1 = "org.freedesktop.login1.Manager"
_LOGIN1_PATH = "/org/freedesktop/login1"
_NM = "org.freedesktop.NetworkManager"
_NM_PATH = "/org/freedesktop/NetworkManager"
_NETWORKD_SERVICE = "org.freedesktop.network1"
_NETWORKD = "org.freedesktop.network1.Manager"
_NETWORKD_PATH = "/org/freedesktop/network1"
_PROPERTIES = "org.freedesktop.DBus.Properties"

NM_STATE_CONNECTED_SITE = 60  # NM_STATE_CONNECTED_SITE; 70 is CONNECTED_GLOBAL
_ONLINE_STATES = frozenset({"routable", "online"})

SignalCallback = Callable[[tuple[Any, ...]], None]


@dataclass(frozen=True)
class SignalRule:
    """Which signals to receive: a D-Bus match rule for `type='signal'`."""

    interface: str
    member: str
    path: str | None = None
    sender: str | None = None
    arg0: str | None = None


class DbusSignals(Protocol):
    """A subscription to D-Bus signals on the system bus."""

    def subscribe(self, rule: SignalRule, callback: SignalCallback) -> None:
        """Register `callback(body)` for signals matching `rule`. Call before `start`."""
        ...

    def start(self) -> None:
        """Connect and subscribe, blocking (bounded) until the bus has accepted every rule.

        Raises `OSError` (or another exception) when the bus is unavailable; nothing is left
        running then. Callbacks then run on the backend's own thread.
        """
        ...

    def stop(self) -> None:
        """Stop and join the backend thread, close the connection and forget subscriptions.
        Idempotent."""
        ...


class _DbusWatcher:
    """Shared start/stop for a watcher over a `DbusSignals`."""

    _log_name: str
    _unavailable: str

    def __init__(self, bus: DbusSignals) -> None:
        self._bus = bus
        self._lock = threading.Lock()
        self._on_event: Callable[[], None] | None = None

    def _rules(self) -> list[tuple[SignalRule, Callable[[tuple[Any, ...]], bool]]]:
        """Each rule with a predicate telling whether a matching signal's body is an event."""
        raise NotImplementedError

    def start(self, on_event: Callable[[], None]) -> None:
        with self._lock:
            if self._on_event is not None:
                return
            self._on_event = on_event
            try:
                for rule, predicate in self._rules():
                    self._bus.subscribe(rule, self._handler(predicate))
                self._bus.start()
            except Exception as exc:
                self._on_event = None
                self._stop_bus()
                log.warning(
                    "The %s watcher could not start: %s", self._log_name, type(exc).__name__
                )
                raise WatcherUnavailable(self._unavailable) from None

    def stop(self) -> None:
        with self._lock:
            started, self._on_event = self._on_event is not None, None
        if started:
            self._stop_bus()

    def _stop_bus(self) -> None:
        try:
            self._bus.stop()
        except Exception as exc:
            log.warning("Stopping the %s watcher failed: %s", self._log_name, type(exc).__name__)

    def _handler(self, predicate: Callable[[tuple[Any, ...]], bool]) -> SignalCallback:
        def handle(body: tuple[Any, ...]) -> None:
            on_event = self._on_event
            if on_event is None:
                return
            try:
                if not predicate(body):
                    return
                on_event()
            except Exception as exc:  # the D-Bus thread must survive a failing callback
                log.warning("A %s callback failed: %s", self._log_name, type(exc).__name__)

        return handle


def _is_resume(body: tuple[Any, ...]) -> bool:
    """`PrepareForSleep(start: bool)`: false means the machine is waking."""
    return len(body) == 1 and body[0] is False


class LinuxPowerWatcher(_DbusWatcher):
    """Calls `on_event` on resume from sleep (`login1` `PrepareForSleep(false)`)."""

    _log_name = "wake"
    _unavailable = "Wake events could not be watched"

    def _rules(self) -> list[tuple[SignalRule, Callable[[tuple[Any, ...]], bool]]]:
        rule = SignalRule(_LOGIN1, "PrepareForSleep", path=_LOGIN1_PATH)
        return [(rule, _is_resume)]


def _nm_connected(body: tuple[Any, ...]) -> bool:
    """`StateChanged(state: u)`: 60 (connected to a site) or 70 (global) and up."""
    if len(body) != 1:
        return False
    state = body[0]
    return type(state) is int and state >= NM_STATE_CONNECTED_SITE


def _networkd_online(body: tuple[Any, ...]) -> bool:
    """`PropertiesChanged(interface, changed, invalidated)` with `OperationalState` now
    `routable` or `online` (`degraded` and the rest are not a return of the network)."""
    if len(body) < 2 or body[0] != _NETWORKD or not isinstance(body[1], dict):
        return False
    state: Any = body[1].get("OperationalState")
    if isinstance(state, tuple) and len(state) == 2:  # a jeepney variant: (signature, value)
        state = state[1]
    return isinstance(state, str) and state in _ONLINE_STATES


class LinuxNetworkWatcher(_DbusWatcher):
    """Calls `on_event` when the network is (re)connected: NetworkManager `StateChanged` to
    60 or more, or systemd-networkd's `OperationalState` becoming `routable` or `online`."""

    _log_name = "network"
    _unavailable = "Network changes could not be watched"

    def _rules(self) -> list[tuple[SignalRule, Callable[[tuple[Any, ...]], bool]]]:
        return [
            (SignalRule(_NM, "StateChanged", path=_NM_PATH), _nm_connected),
            (
                SignalRule(
                    _PROPERTIES,
                    "PropertiesChanged",
                    path=_NETWORKD_PATH,
                    sender=_NETWORKD_SERVICE,
                    arg0=_NETWORKD,
                ),
                _networkd_online,
            ),
        ]


def _open_system_bus() -> Any:
    from jeepney.io.blocking import (  # pyright: ignore[reportMissingImports]
        open_dbus_connection,
    )

    return open_dbus_connection("SYSTEM")


class JeepneyBus:
    """`DbusSignals` over a blocking `jeepney` connection to the system bus.

    One connection and one listener thread per start. `connect` is injectable for tests.
    """

    def __init__(
        self,
        connect: Callable[[], Any] | None = None,
        *,
        start_timeout_s: float = START_TIMEOUT_S,
        poll_s: float = POLL_S,
    ) -> None:
        self._connect = connect or _open_system_bus
        self._start_timeout_s = start_timeout_s
        self._poll_s = poll_s
        self._lock = threading.Lock()
        self._subscriptions: list[tuple[SignalRule, SignalCallback]] = []
        self._thread: threading.Thread | None = None
        self._stopping = threading.Event()

    def subscribe(self, rule: SignalRule, callback: SignalCallback) -> None:
        with self._lock:
            self._subscriptions.append((rule, callback))

    def start(self) -> None:
        from jeepney import (  # pyright: ignore[reportMissingImports]
            MatchRule,
            MessageType,
            message_bus,
        )

        with self._lock:
            if self._thread is not None:
                return
            subscriptions = list(self._subscriptions)
            connection = self._connect()
            try:
                for rule, _ in subscriptions:
                    match = MatchRule(
                        type="signal",
                        sender=rule.sender,
                        interface=rule.interface,
                        member=rule.member,
                        path=rule.path,
                    )
                    if rule.arg0 is not None:
                        match.add_arg_condition(0, rule.arg0)
                    reply = connection.send_and_get_reply(
                        message_bus.AddMatch(match), timeout=self._start_timeout_s
                    )
                    if reply.header.message_type == MessageType.error:
                        raise OSError("AddMatch failed")
            except BaseException:
                connection.close()
                raise
            stopping = self._stopping = threading.Event()
            self._thread = threading.Thread(
                target=self._run,
                args=(connection, subscriptions, stopping),
                name="scribe-dbus-signals",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            thread, self._thread = self._thread, None
            self._subscriptions.clear()
            self._stopping.set()
        # A callback may call `stop` on this very thread: it ends by itself then.
        if thread is not None and thread is not threading.current_thread():
            thread.join(STOP_TIMEOUT_S)

    def _run(
        self,
        connection: Any,
        subscriptions: list[tuple[SignalRule, SignalCallback]],
        stopping: threading.Event,
    ) -> None:
        try:
            while not stopping.is_set():
                try:
                    message = connection.receive(timeout=self._poll_s)
                except TimeoutError:
                    continue
                try:
                    self._dispatch(message, subscriptions)
                except Exception as exc:  # a malformed message must not end the listener
                    log.warning("A D-Bus message could not be handled: %s", type(exc).__name__)
        except Exception as exc:
            if not stopping.is_set():
                log.warning("The D-Bus signal listener stopped: %s", type(exc).__name__)
        finally:
            try:
                connection.close()
            except Exception as exc:
                log.debug("Closing the D-Bus connection failed: %s", type(exc).__name__)

    @staticmethod
    def _dispatch(message: Any, subscriptions: list[tuple[SignalRule, SignalCallback]]) -> None:
        from jeepney import HeaderFields, MessageType  # pyright: ignore[reportMissingImports]

        if message.header.message_type != MessageType.signal:
            return
        fields = message.header.fields
        interface = fields.get(HeaderFields.interface)
        member = fields.get(HeaderFields.member)
        path = fields.get(HeaderFields.path)
        body = tuple(message.body)
        for rule, callback in subscriptions:
            if rule.interface != interface or rule.member != member:
                continue
            if rule.path is not None and rule.path != path:
                continue
            if rule.arg0 is not None and (not body or body[0] != rule.arg0):
                continue
            try:
                callback(body)
            except Exception as exc:  # one failing callback must not end the loop
                log.warning("A D-Bus signal callback failed: %s", type(exc).__name__)
