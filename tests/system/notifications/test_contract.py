from collections.abc import Callable

import pytest

from scribe.core.ports import Notification, NotificationSender
from scribe.system.notifications import UnavailableSender, default_sender
from scribe.system.notifications.windows import WindowsNotifier
from tests.fakes.notifier import FakeNotifier
from tests.system.notifications.test_base import Tiny


class _FakeToaster:
    def show(self, notification: Notification, on_activated: Callable[[str | None], None]) -> None:
        return None


def _senders() -> list[Callable[[], NotificationSender]]:
    return [FakeNotifier, Tiny, lambda: WindowsNotifier("nsis", _FakeToaster)]


@pytest.fixture(params=_senders(), ids=["fake", "base", "windows"])
def sender(request: pytest.FixtureRequest) -> NotificationSender:
    return request.param()


def test_capabilities_shape(sender: NotificationSender) -> None:
    caps = sender.capabilities()
    assert isinstance(caps.available, bool)
    assert isinstance(caps.actions, bool)
    assert caps.reason is None or isinstance(caps.reason, str)


def test_send_returns_sent_when_available(sender: NotificationSender) -> None:
    assert sender.send(Notification("n1", "T", "B")) == "sent"
    sender.set_activation_handler(lambda i, a: None)
    sender.close()


def test_unavailable_sender_never_sends() -> None:
    s = UnavailableSender("no desktop")
    caps = s.capabilities()
    assert (caps.available, caps.actions, caps.reason) == (False, False, "no desktop")
    assert s.send(Notification("n1", "T", "B")) == "unavailable"
    assert default_sender("unknown").capabilities().available is False
