import importlib
import subprocess
import sys
from collections.abc import Callable

import pytest

from scribe.core.ports import Notification, NotificationAction
from scribe.system.notifications.base import NotifierRefused
from scribe.system.notifications.windows import APP_ID, WindowsNotifier


class FakeToaster:
    def __init__(self, refuse: bool = False) -> None:
        self.refuse = refuse
        self.shown: list[tuple[Notification, Callable[[str | None], None]]] = []

    def show(self, notification: Notification, on_activated: Callable[[str | None], None]) -> None:
        if self.refuse:
            raise NotifierRefused("off")
        self.shown.append((notification, on_activated))


def _notifier(install_type: str = "nsis", toaster: FakeToaster | None = None):
    toaster = toaster or FakeToaster()
    calls: list[int] = []

    def factory() -> FakeToaster:
        calls.append(1)
        return toaster

    return WindowsNotifier(install_type, factory), toaster, calls  # type: ignore[arg-type]


def test_app_id() -> None:
    assert APP_ID == "com.srprasanna.meetscribe"


def test_dev_build_unavailable_with_reason() -> None:
    n, _, calls = _notifier("unknown")
    caps = n.capabilities()
    assert (caps.available, caps.reason) == (False, "Notifications need the installed app.")
    assert n.send(Notification("n1", "T", "B")) == "unavailable"
    assert calls == []


@pytest.mark.parametrize("install_type", ["nsis", "msi"])
def test_installed_nsis_and_msi_available(install_type: str) -> None:
    n, toaster, calls = _notifier(install_type)
    caps = n.capabilities()
    assert (caps.available, caps.actions) == (True, True)
    assert n.send(Notification("n1", "T", "B")) == "sent"
    assert n.send(Notification("n2", "T", "B")) == "sent"
    assert len(toaster.shown) == 2
    assert calls == [1]


def test_button_and_body_activation_routed() -> None:
    n, toaster, _ = _notifier()
    got: list[tuple[str, str | None]] = []
    n.set_activation_handler(lambda i, a: got.append((i, a)))
    n.send(Notification("n1", "T", "B", (NotificationAction("open", "Open"),)))
    cb = toaster.shown[0][1]
    cb(None)
    cb("open")
    assert got == [("n1", None), ("n1", "open")]


def test_four_actions_are_handed_to_the_toaster() -> None:
    n, toaster, _ = _notifier()
    actions = tuple(NotificationAction(f"a{i}", f"A{i}") for i in range(4))
    assert n.send(Notification("n1", "T", "B", actions)) == "sent"
    assert [a.id for a in toaster.shown[0][0].actions] == ["a0", "a1", "a2", "a3"]


def test_refusal_maps_to_refused() -> None:
    n, _, _ = _notifier(toaster=FakeToaster(refuse=True))
    assert n.send(Notification("n1", "T", "B")) == "refused"


def test_module_imports_without_windows_toasts() -> None:
    code = (
        "import sys; sys.modules['windows_toasts'] = None; "
        "import scribe.system.notifications.windows as w; "
        "assert w.WindowsNotifier('unknown').capabilities().available is False"
    )
    subprocess.run([sys.executable, "-c", code], check=True)
    mod = importlib.import_module("scribe.system.notifications.windows")
    assert "windows_toasts" not in vars(mod)


@pytest.mark.hardware
def test_real_toaster_factory_shows_a_toast() -> None:
    """Manual: needs Windows and the AUMID registered by an installed build."""
    n = WindowsNotifier("nsis")
    assert n.send(Notification("hw1", "Meet Scribe", "Hardware test")) in {"sent", "refused"}
