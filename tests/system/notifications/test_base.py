import logging
import threading
from collections.abc import Callable

import pytest

from scribe.core.ports import Notification, NotificationAction, SenderCapabilities
from scribe.system.notifications.base import NotifierRefused, NotifierUnavailable, PlatformNotifier


class Tiny(PlatformNotifier):
    def __init__(self, available: bool = True, actions: bool = True) -> None:
        super().__init__()
        self.available = available
        self.actions = actions
        self.error: Exception | None = None
        self.probe_error: Exception | None = None
        self.shown: list[Notification] = []

    def _probe(self) -> SenderCapabilities:
        if self.probe_error:
            raise self.probe_error
        return SenderCapabilities(self.available, self.actions)

    def _show(self, notification: Notification) -> None:
        if self.error:
            raise self.error
        self.shown.append(notification)

    def _close(self) -> None:
        pass

    def activate(self, nid: str, aid: str | None = None) -> None:
        self._activated(nid, aid)


N = Notification("n1", "Title", "Body")


def test_send_maps_errors() -> None:
    t = Tiny()
    assert t.send(N) == "sent"
    t.error = NotifierRefused()
    assert t.send(N) == "refused"
    t.error = NotifierUnavailable()
    assert t.send(N) == "unavailable"
    t.error = RuntimeError("boom")
    assert t.send(N) == "unavailable"


def test_probe_error_means_unavailable() -> None:
    t = Tiny()
    t.probe_error = RuntimeError("x")
    assert t.capabilities().available is False
    assert t.send(N) == "unavailable"


def test_actions_requested_but_unsupported_is_unavailable() -> None:
    t = Tiny(actions=False)
    with_action = Notification("n2", "T", "B", (NotificationAction("a", "A"),))
    assert t.send(with_action) == "unavailable"
    assert t.send(N) == "sent"
    assert Tiny(available=False).send(N) == "unavailable"


def test_activation_forwarded_once() -> None:
    t = Tiny()
    got: list[tuple[str, str | None]] = []
    t.set_activation_handler(lambda i, a: got.append((i, a)))
    t.activate("n1", "a")
    t.activate("n1", "a")
    t.activate("n1", None)
    assert got == [("n1", "a"), ("n1", None)]


def test_seen_memory_is_bounded() -> None:
    t = Tiny()
    got: list[str] = []
    t.set_activation_handler(lambda i, a: got.append(i))
    for i in range(300):
        t.activate(f"n{i}")
    assert len(t._seen) == 256
    t.activate("n0")  # evicted, so forwarded again
    assert got[-1] == "n0"


def test_activation_before_handler_set_is_ignored() -> None:
    t = Tiny()
    t.activate("n1", "a")
    got: list[tuple[str, str | None]] = []
    t.set_activation_handler(lambda i, a: got.append((i, a)))
    t.activate("n1", "a")
    assert got == [("n1", "a")]


def test_handler_error_is_contained(caplog: pytest.LogCaptureFixture) -> None:
    t = Tiny()

    def bad(i: str, a: str | None) -> None:
        raise RuntimeError("secret body text")

    t.set_activation_handler(bad)
    with caplog.at_level(logging.INFO):
        t.activate("n1", "a")
    assert "secret body text" not in caplog.text
    assert any(r.levelno == logging.WARNING for r in caplog.records)


def test_notification_over_three_actions_rejected() -> None:
    acts = tuple(NotificationAction(str(i), "x") for i in range(4))
    with pytest.raises(ValueError):
        Notification("n", "t", "b", acts)
    Notification("n", "t", "b", acts[:3])


def _run_threads(count: int, work: Callable[[int], None]) -> None:
    barrier = threading.Barrier(count)
    errors: list[BaseException] = []

    def target(n: int) -> None:
        try:
            barrier.wait()
            work(n)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=target, args=(n,)) for n in range(count)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert errors == []


def test_concurrent_activation_runs_handler_once() -> None:
    t = Tiny()
    calls: list[str] = []
    t.set_activation_handler(lambda i, a: calls.append(i))
    _run_threads(16, lambda n: t.activate("n1", "a"))
    assert calls == ["n1"]


def test_concurrent_distinct_activations_do_not_raise() -> None:
    t = Tiny()
    t.set_activation_handler(lambda i, a: None)

    def work(n: int) -> None:
        for i in range(500):
            t.activate(f"{n}-{i}")

    _run_threads(8, work)
    assert len(t._seen) == 256
