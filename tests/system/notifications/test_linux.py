import queue
import subprocess
import sys
import threading
from collections.abc import Iterator
from typing import Any

import pytest

from scribe.core.ports import Notification, NotificationAction
from scribe.system.notifications.linux import APP_NAME, LinuxNotifier

# Shapes of the org.freedesktop.Notifications messages, as (member, body) tuples the way
# jeepney delivers them: `body` is the tuple of unmarshalled arguments.
CAPS_WITH_ACTIONS = (["actions", "body", "persistence"],)
CAPS_WITHOUT_ACTIONS = (["body"],)
NOTIFY_REPLY_42 = (42,)
ACTION_DEFAULT_42 = ("ActionInvoked", (42, "default"))
ACTION_OPEN_42 = ("ActionInvoked", (42, "open"))
ACTION_UNKNOWN_99 = ("ActionInvoked", (99, "default"))
CLOSED_42 = ("NotificationClosed", (42, 2))

NOOP = ("Noop", ())
_END = object()


class ScriptedSession:
    """A `DBusSession` that answers from a script and delivers queued signals."""

    def __init__(self, capabilities: tuple[Any, ...] | None, notify_ids: tuple[int, ...] = (42,)):
        self.capabilities = capabilities  # None: no server
        self.notify_ids = list(notify_ids)
        self.calls: list[tuple[str, str, tuple[Any, ...]]] = []
        self.closed = False
        self._signals: queue.Queue[Any] = queue.Queue()
        self._settled = threading.Event()

    def call(self, member: str, signature: str, body: tuple[Any, ...]) -> tuple[Any, ...]:
        self.calls.append((member, signature, body))
        if self.capabilities is None:
            raise OSError("no notification server")
        if member == "GetCapabilities":
            return self.capabilities
        if member == "Notify":
            return (self.notify_ids.pop(0),)
        raise AssertionError(member)

    def signals(self) -> Iterator[tuple[str, tuple[Any, ...]]]:
        while True:
            item = self._signals.get(timeout=5)
            if item is _END:
                return
            if isinstance(item, Exception):
                raise item
            if item == NOOP:
                # Everything pushed before the marker was handled: the listener asked for more.
                self._settled.set()
                continue
            yield item

    def settle(self) -> None:
        """Wait until the listener has handled every signal pushed so far."""
        self._settled.clear()
        self.push(NOOP)
        assert self._settled.wait(5)

    def push(self, item: Any) -> None:
        self._signals.put(item)

    def close(self) -> None:
        self.closed = True
        self._signals.put(_END)


def _notifier(*sessions: ScriptedSession):
    pending = list(sessions)
    built: list[ScriptedSession] = []

    def factory() -> ScriptedSession:
        s = pending.pop(0)
        built.append(s)
        return s

    return LinuxNotifier(factory), built  # type: ignore[arg-type]


def test_no_server_is_unavailable() -> None:
    n, _ = _notifier(ScriptedSession(None))
    caps = n.capabilities()
    assert (caps.available, caps.actions) == (False, False)
    assert caps.reason == "No notification service is running."
    assert n.send(Notification("n1", "T", "B")) == "unavailable"


def test_session_factory_failure_is_unavailable() -> None:
    def factory() -> ScriptedSession:
        raise OSError("DBUS_SESSION_BUS_ADDRESS not set")

    n = LinuxNotifier(factory)  # type: ignore[arg-type]
    caps = n.capabilities()
    assert (caps.available, caps.reason) == (False, "No notification service is running.")


def test_capabilities_without_actions_means_actions_false_and_send_with_actions_unavailable() -> (
    None
):
    n, _ = _notifier(ScriptedSession(CAPS_WITHOUT_ACTIONS))
    caps = n.capabilities()
    assert (caps.available, caps.actions) == (True, False)
    with_actions = Notification("n1", "T", "B", (NotificationAction("open", "Open"),))
    assert n.send(with_actions) == "unavailable"
    assert n.send(Notification("n2", "T", "B")) == "sent"
    n.close()


def test_four_actions_are_passed_to_the_server() -> None:
    session = ScriptedSession(CAPS_WITH_ACTIONS)
    n, _ = _notifier(session)
    actions = tuple(NotificationAction(f"a{i}", f"A{i}") for i in range(4))
    assert n.send(Notification("n1", "T", "B", actions)) == "sent"
    (notify,) = [c for c in session.calls if c[0] == "Notify"]
    assert notify[2][5] == ["default", "Open", "a0", "A0", "a1", "A1", "a2", "A2", "a3", "A3"]
    n.close()


def test_four_actions_without_server_support_report_actions_false() -> None:
    n, _ = _notifier(ScriptedSession(CAPS_WITHOUT_ACTIONS))
    assert n.capabilities().actions is False
    actions = tuple(NotificationAction(f"a{i}", f"A{i}") for i in range(4))
    assert n.send(Notification("n1", "T", "B", actions)) == "unavailable"
    n.close()


def test_notify_call_arguments() -> None:
    session = ScriptedSession(CAPS_WITH_ACTIONS)
    n, _ = _notifier(session)
    note = Notification(
        "n1", "Title", "Body", (NotificationAction("open", "Open"), NotificationAction("x", "X"))
    )
    assert n.send(note) == "sent"
    notify = [c for c in session.calls if c[0] == "Notify"]
    assert notify == [
        (
            "Notify",
            "susssasa{sv}i",
            (
                APP_NAME,
                0,
                "",
                "Title",
                "Body",
                ["default", "Open", "open", "Open", "x", "X"],
                {},
                -1,
            ),
        )
    ]
    n.close()


def test_action_invoked_routes_to_button() -> None:
    session = ScriptedSession(CAPS_WITH_ACTIONS)
    n, _ = _notifier(session)
    got: list[tuple[str, str | None]] = []
    n.set_activation_handler(lambda i, a: got.append((i, a)))
    n.send(Notification("n1", "T", "B", (NotificationAction("open", "Open"),)))
    session.push(ACTION_OPEN_42)
    session.settle()
    assert got == [("n1", "open")]
    n.close()


def test_default_action_is_body_click() -> None:
    session = ScriptedSession(CAPS_WITH_ACTIONS)
    n, _ = _notifier(session)
    got: list[tuple[str, str | None]] = []
    n.set_activation_handler(lambda i, a: got.append((i, a)))
    n.send(Notification("n1", "T", "B"))
    session.push(ACTION_DEFAULT_42)
    session.settle()
    assert got == [("n1", None)]
    n.close()


def test_activation_for_unknown_numeric_id_ignored() -> None:
    session = ScriptedSession(CAPS_WITH_ACTIONS)
    n, _ = _notifier(session)
    got: list[tuple[str, str | None]] = []
    n.set_activation_handler(lambda i, a: got.append((i, a)))
    n.send(Notification("n1", "T", "B"))
    session.push(ACTION_UNKNOWN_99)
    session.settle()
    assert got == []
    n.close()


def test_notification_closed_drops_the_mapping() -> None:
    session = ScriptedSession(CAPS_WITH_ACTIONS)
    n, _ = _notifier(session)
    got: list[tuple[str, str | None]] = []
    n.set_activation_handler(lambda i, a: got.append((i, a)))
    n.send(Notification("n1", "T", "B"))
    session.push(CLOSED_42)
    session.push(ACTION_DEFAULT_42)
    session.settle()
    assert got == []
    n.close()


def test_id_mapping_is_bounded() -> None:
    session = ScriptedSession(CAPS_WITH_ACTIONS, notify_ids=tuple(range(1, 400)))
    n, _ = _notifier(session)
    for i in range(300):
        n.send(Notification(f"n{i}", "T", "B"))
    assert len(n._ids) <= 256  # pyright: ignore[reportPrivateUsage]
    n.close()


def test_server_restart_midsession_recovers_on_next_send() -> None:
    first = ScriptedSession(CAPS_WITH_ACTIONS)
    second = ScriptedSession(CAPS_WITH_ACTIONS, notify_ids=(7,))
    n, built = _notifier(first, second)
    got: list[tuple[str, str | None]] = []
    n.set_activation_handler(lambda i, a: got.append((i, a)))
    assert n.send(Notification("n1", "T", "B")) == "sent"
    first.push(OSError("connection reset"))
    listener = n._listener  # pyright: ignore[reportPrivateUsage]
    assert listener is not None
    listener.join(5)
    assert not listener.is_alive()
    assert first.closed
    # Old numeric ids belong to the dead server and must not route.
    assert n.capabilities().available is True
    assert built == [first, second]
    assert n.send(Notification("n2", "T", "B")) == "sent"
    second.push(("ActionInvoked", (7, "default")))
    second.settle()
    assert got == [("n2", None)]
    n.close()


def test_session_end_also_stops_the_listener() -> None:
    first = ScriptedSession(CAPS_WITH_ACTIONS)
    second = ScriptedSession(CAPS_WITH_ACTIONS)
    n, built = _notifier(first, second)
    n.send(Notification("n1", "T", "B"))
    first.push(_END)
    listener = n._listener  # pyright: ignore[reportPrivateUsage]
    assert listener is not None
    listener.join(5)
    n.capabilities()
    assert built == [first, second]
    n.close()


def test_close_closes_the_session() -> None:
    session = ScriptedSession(CAPS_WITH_ACTIONS)
    n, _ = _notifier(session)
    n.send(Notification("n1", "T", "B"))
    n.close()
    assert session.closed


def test_linux_notifier_passes_contract_suite() -> None:
    from tests.system.notifications import test_contract

    n, _ = _notifier(ScriptedSession(CAPS_WITH_ACTIONS))
    test_contract.test_capabilities_shape(n)
    test_contract.test_send_returns_sent_when_available(n)


def test_module_imports_without_jeepney() -> None:
    code = (
        "import sys; sys.modules['jeepney'] = None; "
        "import scribe.system.notifications.linux as m; "
        "assert m.LinuxNotifier().capabilities().available is False"
    )
    subprocess.run([sys.executable, "-c", code], check=True, env=_env())


def _env() -> dict[str, str]:
    import os

    env = dict(os.environ)
    env.pop("DBUS_SESSION_BUS_ADDRESS", None)
    return env


@pytest.mark.hardware
def test_real_session_shows_a_notification() -> None:
    """Manual: needs a Linux desktop session with a notification server."""
    n = LinuxNotifier()
    assert n.send(Notification("hw1", "Meet Scribe", "Hardware test")) in {"sent", "unavailable"}
    n.close()


def test_default_sender_selects_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    from scribe.system.notifications import default_sender

    monkeypatch.setattr(sys, "platform", "linux")
    assert isinstance(default_sender("unknown"), LinuxNotifier)


def test_the_call_connection_serves_one_call_at_a_time(monkeypatch: pytest.MonkeyPatch) -> None:
    import time
    import types

    from scribe.system.notifications.linux import _JeepneySession  # pyright: ignore[reportPrivateUsage]

    class Header:
        message_type = "reply"
        fields = types.MappingProxyType({})

    class Reply:
        header = Header()
        body = (1,)

    class Connection:
        def __init__(self) -> None:
            self.inside = 0
            self.most = 0

        def send_and_get_reply(self, message: object, timeout: float) -> Reply:
            self.inside += 1
            self.most = max(self.most, self.inside)
            time.sleep(0.02)
            self.inside -= 1
            return Reply()

    fake: Any = types.ModuleType("jeepney")
    fake.DBusAddress = lambda *a, **k: None
    fake.HeaderFields = types.SimpleNamespace(error_name="error_name")
    fake.MessageType = types.SimpleNamespace(error="error")
    fake.new_method_call = lambda *a, **k: None
    connection = Connection()
    blocking: Any = types.ModuleType("jeepney.io.blocking")
    blocking.open_dbus_connection = lambda bus: connection
    monkeypatch.setitem(sys.modules, "jeepney", fake)
    monkeypatch.setitem(sys.modules, "jeepney.io", types.ModuleType("jeepney.io"))
    monkeypatch.setitem(sys.modules, "jeepney.io.blocking", blocking)

    session = _JeepneySession()
    threads = [threading.Thread(target=session.call, args=("Notify", "", ())) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert connection.most == 1
