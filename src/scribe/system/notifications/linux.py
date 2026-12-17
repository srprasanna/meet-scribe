"""Linux desktop notifications over org.freedesktop.Notifications (design D8)."""

import logging
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterator
from typing import Any, Protocol

from scribe.core.ports import Notification, SenderCapabilities
from scribe.system.notifications.base import NotifierUnavailable, PlatformNotifier

log = logging.getLogger(__name__)

APP_NAME = "Meet Scribe"
_NO_SERVICE = "No notification service is running."
_IDS_LIMIT = 256
_BUS_NAME = "org.freedesktop.Notifications"
_PATH = "/org/freedesktop/Notifications"
_SIGNALS = ("ActionInvoked", "NotificationClosed")
_CALL_TIMEOUT = 5.0
_POLL = 1.0


class DBusSession(Protocol):
    def call(self, member: str, signature: str, body: tuple[Any, ...]) -> tuple[Any, ...]:
        """Call a method of the notification server and return the reply body.

        Raises `OSError` when there is no server or the call fails.
        """
        ...

    def signals(self) -> Iterator[tuple[str, tuple[Any, ...]]]:
        """Block, yielding `("ActionInvoked", (id, key))` or `("NotificationClosed", (id, reason))`.

        Ends (or raises `OSError`) when the session is over.
        """
        ...

    def close(self) -> None: ...


class _JeepneySession:
    """The only code that touches `jeepney`.

    Two blocking connections: one for calls, one that only listens, so a call never waits
    behind the signal loop.
    """

    def __init__(self) -> None:
        from jeepney.io.blocking import (  # pyright: ignore[reportMissingImports]
            open_dbus_connection,
        )

        self._open = open_dbus_connection
        self._closed = threading.Event()
        self._calls = self._open("SESSION")
        # One blocking connection: concurrent calls would take each other's replies.
        self._call_lock = threading.Lock()
        self._listen: Any = None

    def call(self, member: str, signature: str, body: tuple[Any, ...]) -> tuple[Any, ...]:
        from jeepney import (  # pyright: ignore[reportMissingImports]
            DBusAddress,
            HeaderFields,
            MessageType,
            new_method_call,
        )

        address = DBusAddress(_PATH, bus_name=_BUS_NAME, interface=_BUS_NAME)
        with self._call_lock:
            reply = self._calls.send_and_get_reply(
                new_method_call(address, member, signature, body), timeout=_CALL_TIMEOUT
            )
        if reply.header.message_type == MessageType.error:
            name = reply.header.fields.get(HeaderFields.error_name, "error")
            raise OSError(f"{member} failed: {name}")
        return tuple(reply.body)

    def signals(self) -> Iterator[tuple[str, tuple[Any, ...]]]:
        from jeepney import (  # pyright: ignore[reportMissingImports]
            HeaderFields,
            MatchRule,
            MessageType,
            message_bus,
        )

        listen = self._open("SESSION")
        self._listen = listen
        try:
            for member in _SIGNALS:
                rule = MatchRule(type="signal", interface=_BUS_NAME, member=member, path=_PATH)
                listen.send_and_get_reply(message_bus.AddMatch(rule), timeout=_CALL_TIMEOUT)
            while not self._closed.is_set():
                try:
                    msg = listen.receive(timeout=_POLL)
                except TimeoutError:
                    continue
                member = msg.header.fields.get(HeaderFields.member)
                if msg.header.message_type == MessageType.signal and member in _SIGNALS:
                    yield member, tuple(msg.body)
        except ValueError as exc:  # a closed selector
            raise OSError("D-Bus connection closed") from exc
        finally:
            listen.close()

    def close(self) -> None:
        self._closed.set()
        self._calls.close()


def _default_session() -> DBusSession:
    try:
        return _JeepneySession()
    except KeyError as exc:  # DBUS_SESSION_BUS_ADDRESS is not set
        raise OSError("No D-Bus session bus") from exc


class LinuxNotifier(PlatformNotifier):
    def __init__(self, bus_factory: Callable[[], DBusSession] | None = None) -> None:
        super().__init__()
        self._factory = bus_factory or _default_session
        self._session: DBusSession | None = None
        self._listener: threading.Thread | None = None
        # Numeric server ids to our notification ids, oldest dropped first.
        self._ids: OrderedDict[int, str] = OrderedDict()
        self._lock = threading.Lock()

    def _get_session(self) -> DBusSession:
        with self._lock:
            if self._session is None:
                self._session = self._factory()
                self._ids.clear()
            return self._session

    def _drop(self, session: DBusSession) -> None:
        """Forget a session that failed or ended and close it. Idempotent."""
        with self._lock:
            if self._session is session:
                self._session = None
                self._ids.clear()
        try:
            session.close()
        except Exception:
            log.debug("Closing the D-Bus session failed", exc_info=True)

    def _probe(self) -> SenderCapabilities:
        try:
            session = self._get_session()
            try:
                (capabilities,) = session.call("GetCapabilities", "", ())
            except OSError:
                self._drop(session)
                raise
        except OSError:
            log.debug("Notification service not reachable", exc_info=True)
            return SenderCapabilities(available=False, actions=False, reason=_NO_SERVICE)
        return SenderCapabilities(available=True, actions="actions" in capabilities)

    def _show(self, notification: Notification) -> None:
        try:
            session = self._get_session()
        except OSError as exc:
            raise NotifierUnavailable(_NO_SERVICE) from exc
        self._ensure_listener(session)
        # "default" first: a click on the body is reported as the `default` action.
        actions: list[str] = ["default", "Open"]
        for action in notification.actions:
            actions += [action.id, action.label]
        try:
            (number,) = session.call(
                "Notify",
                "susssasa{sv}i",
                (APP_NAME, 0, "", notification.title, notification.body, actions, {}, -1),
            )
        except OSError as exc:
            self._drop(session)
            raise NotifierUnavailable(_NO_SERVICE) from exc
        with self._lock:
            if self._session is session:
                self._ids[number] = notification.id
                while len(self._ids) > _IDS_LIMIT:
                    self._ids.popitem(last=False)

    def _ensure_listener(self, session: DBusSession) -> None:
        with self._lock:
            if self._listener is not None and self._listener.is_alive():
                return
            self._listener = threading.Thread(
                target=self._listen, args=(session,), name="notification-signals", daemon=True
            )
            self._listener.start()

    def _listen(self, session: DBusSession) -> None:
        try:
            for member, body in session.signals():
                self._signal(member, body)
        except OSError:
            log.debug("Notification signal stream failed", exc_info=True)
        except Exception:
            log.debug("Notification signal handling failed", exc_info=True)
        # The session ended (server restarted or we closed it): the next probe starts afresh.
        self._drop(session)

    def _signal(self, member: str, body: tuple[Any, ...]) -> None:
        number = body[0]
        if member == "NotificationClosed":
            with self._lock:
                self._ids.pop(number, None)
            return
        if member != "ActionInvoked":
            return
        with self._lock:
            notification_id = self._ids.get(number)
        if notification_id is None:
            return
        key = body[1]
        self._activated(notification_id, None if key == "default" else key)

    def _close(self) -> None:
        with self._lock:
            session, self._session = self._session, None
            self._ids.clear()
        if session is not None:
            session.close()
