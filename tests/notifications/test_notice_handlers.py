"""Handlers that belong to one notification (ruling R34): two notices with the same action id
each run their own, and a handler lives only as long as its notice."""

import gc
import logging
import threading
import weakref
from collections.abc import Callable

import pytest

from scribe.core.ports import Notification, NotificationAction, SendResult
from scribe.notifications.categories import BUILTIN_CATEGORIES
from scribe.notifications.service import NotificationService
from tests.fakes.notifier import FakeNotifier
from tests.fakes.settings import FakeSettings

RECORD = NotificationAction("record", "Record")
SKIP = NotificationAction("skip", "Skip")


def service(sender: FakeNotifier) -> NotificationService:
    return NotificationService(
        sender, FakeSettings(), BUILTIN_CATEGORIES, lambda _: None, lambda _: None
    )


def recorder(runs: list[str], name: str) -> Callable[[], None]:
    return lambda: runs.append(name)


def test_two_native_notifications_with_one_action_id_each_run_their_own() -> None:
    sender = FakeNotifier()
    svc = service(sender)
    runs: list[str] = []
    svc.notify("reminders", "A", "x", [RECORD], handlers={"record": recorder(runs, "a")})
    svc.notify("reminders", "B", "x", [RECORD], handlers={"record": recorder(runs, "b")})
    first, second = sender.sent
    sender.activate(first.id, "record")
    sender.activate(second.id, "record")
    assert runs == ["a", "b"]


def test_two_in_app_notices_with_one_action_id_each_run_their_own() -> None:
    svc = service(FakeNotifier(available=False))
    runs: list[str] = []
    svc.notify("reminders", "A", "x", [RECORD], handlers={"record": recorder(runs, "a")}, key="a")
    svc.notify("reminders", "B", "x", [RECORD], handlers={"record": recorder(runs, "b")}, key="b")
    first, second = svc.notices()
    svc.run_action(second.id, "record")
    svc.run_action(first.id, "record")
    assert runs == ["b", "a"]


def test_native_handler_runs_once() -> None:
    sender = FakeNotifier()
    svc = service(sender)
    runs: list[str] = []
    svc.notify("reminders", "A", "x", [RECORD], handlers={"record": recorder(runs, "a")})
    (sent,) = sender.sent
    sender.activate(sent.id, "record")
    sender.activate(sent.id, "record")
    assert runs == ["a"]


def test_in_app_handler_gone_after_it_ran() -> None:
    svc = service(FakeNotifier(available=False))
    runs: list[str] = []
    svc.notify("reminders", "A", "x", [RECORD], handlers={"record": recorder(runs, "a")})
    (notice,) = svc.notices()
    svc.run_action(notice.id, "record")
    with pytest.raises(KeyError):
        svc.run_action(notice.id, "record")
    assert runs == ["a"]


def test_in_app_handler_gone_after_dismiss() -> None:
    svc = service(FakeNotifier(available=False))
    runs: list[str] = []
    svc.notify("reminders", "A", "x", [RECORD], handlers={"record": recorder(runs, "a")})
    (notice,) = svc.notices()
    svc.dismiss(notice.id)
    with pytest.raises(KeyError):
        svc.run_action(notice.id, "record")
    assert runs == []


def test_replaced_by_key_drops_the_old_handler() -> None:
    svc = service(FakeNotifier(available=False))
    runs: list[str] = []
    svc.notify("reminders", "A", "x", [RECORD], handlers={"record": recorder(runs, "old")}, key="k")
    (old,) = svc.notices()
    svc.notify("reminders", "A", "x", [RECORD], handlers={"record": recorder(runs, "new")}, key="k")
    (new,) = svc.notices()
    with pytest.raises(KeyError):
        svc.run_action(old.id, "record")
    svc.run_action(new.id, "record")
    assert runs == ["new"]


def test_refused_native_falls_back_with_the_same_handlers() -> None:
    sender = FakeNotifier(result="refused")
    svc = service(sender)
    runs: list[str] = []
    assert (
        svc.notify(
            "reminders",
            "A",
            "x",
            [RECORD, SKIP],
            handlers={"record": recorder(runs, "rec"), "skip": recorder(runs, "skip")},
        )
        == "in_app"
    )
    (notice,) = svc.notices()
    svc.run_action(notice.id, "skip")
    assert runs == ["skip"]


def test_without_actions_support_falls_back_with_the_same_handlers() -> None:
    svc = service(FakeNotifier(actions=False))
    runs: list[str] = []
    svc.notify("reminders", "A", "x", [RECORD], handlers={"record": recorder(runs, "a")})
    (notice,) = svc.notices()
    svc.run_action(notice.id, "record")
    assert runs == ["a"]


def test_own_handler_comes_before_the_global_one() -> None:
    sender = FakeNotifier()
    svc = service(sender)
    runs: list[str] = []
    svc.register_action("record", recorder(runs, "global"))
    svc.notify("reminders", "A", "x", [RECORD], handlers={"record": recorder(runs, "own")})
    svc.notify("reminders", "B", "x", [RECORD])
    first, second = sender.sent
    sender.activate(first.id, "record")
    sender.activate(second.id, "record")
    assert runs == ["own", "global"]


def test_global_handler_still_works_in_app() -> None:
    svc = service(FakeNotifier(available=False))
    runs: list[str] = []
    svc.register_action("record", recorder(runs, "global"))
    svc.notify("updates", "A", "x", [RECORD])
    (notice,) = svc.notices()
    svc.run_action(notice.id, "record")
    assert runs == ["global"]


def test_handlers_must_be_for_the_actions_given() -> None:
    sender = FakeNotifier()
    svc = service(sender)
    with pytest.raises(ValueError):
        svc.notify("reminders", "A", "x", [RECORD], handlers={"skip": lambda: None})
    with pytest.raises(ValueError):
        svc.notify("reminders", "A", "x", (), handlers={"record": lambda: None})
    assert sender.sent == [] and svc.notices() == []


def test_handlers_for_some_actions_only_is_fine() -> None:
    svc = service(FakeNotifier(available=False))
    runs: list[str] = []
    svc.register_action("skip", recorder(runs, "global-skip"))
    svc.notify("reminders", "A", "x", [RECORD, SKIP], handlers={"record": recorder(runs, "own")})
    (notice,) = svc.notices()
    svc.run_action(notice.id, "skip")
    assert runs == ["global-skip"]


def test_failing_own_handler_on_native_click_is_logged_by_type_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sender = FakeNotifier()
    svc = service(sender)

    def boom() -> None:
        raise RuntimeError("SECRET-detail")

    svc.notify("reminders", "A", "x", [RECORD], handlers={"record": boom})
    with caplog.at_level(logging.DEBUG):
        sender.activate(sender.sent[0].id, "record")
    assert "SECRET-detail" not in "".join(r.getMessage() for r in caplog.records)
    assert "RuntimeError" in caplog.text


def test_notice_repr_does_not_show_handlers() -> None:
    svc = service(FakeNotifier(available=False))

    def very_private_handler() -> None:
        return None

    svc.notify("reminders", "A", "x", [RECORD], handlers={"record": very_private_handler})
    (notice,) = svc.notices()
    assert "very_private_handler" not in repr(notice)


def test_stale_native_click_after_restart_runs_nothing() -> None:
    """A click on a notification from before a restart reaches a fresh service: nothing runs."""
    old_sender, new_sender = FakeNotifier(), FakeNotifier()
    runs: list[str] = []
    service(old_sender).notify(
        "reminders", "A", "x", [RECORD], handlers={"record": recorder(runs, "a")}
    )
    fresh = service(new_sender)
    fresh.register_action("record", recorder(runs, "global"))
    new_sender.activate(old_sender.sent[0].id, "record")
    assert runs == []


# --- Fix round 2. ---


class Recording(FakeNotifier):
    """Remembers every notification it was given, sent or refused."""

    def __init__(self, result: SendResult = "sent") -> None:
        super().__init__(result=result)
        self.given: list[str] = []

    def send(self, notification: Notification) -> SendResult:
        self.given.append(notification.id)
        return super().send(notification)


def test_in_app_own_handler_comes_before_the_global_one() -> None:
    svc = service(FakeNotifier(available=False))
    runs: list[str] = []
    svc.register_action("record", recorder(runs, "global"))
    svc.notify("reminders", "A", "x", [RECORD], handlers={"record": recorder(runs, "own")})
    (notice,) = svc.notices()
    svc.run_action(notice.id, "record")
    assert runs == ["own"]


def test_native_click_on_an_action_not_offered_runs_no_global_handler() -> None:
    sender = FakeNotifier()
    svc = service(sender)
    runs: list[str] = []
    svc.register_action("snooze", recorder(runs, "global-snooze"))
    svc.notify("reminders", "A", "x", [RECORD, SKIP], handlers={"record": recorder(runs, "own")})
    sender.activate(sender.sent[0].id, "snooze")
    assert runs == []


def test_refused_native_entry_is_cleaned_up() -> None:
    sender = Recording(result="refused")
    svc = service(sender)
    runs: list[str] = []
    svc.notify("reminders", "A", "x", [RECORD], handlers={"record": recorder(runs, "own")})
    (given,) = sender.given
    sender.activate(given, "record")  # a late click on the refused native id
    assert runs == []
    (notice,) = svc.notices()
    svc.run_action(notice.id, "record")
    assert runs == ["own"]


def test_bad_handlers_raise_even_with_the_category_off() -> None:
    sender = FakeNotifier()
    svc = service(sender)
    svc.set_enabled("reminders", False)
    with pytest.raises(ValueError):
        svc.notify("reminders", "A", "x", [RECORD], handlers={"skip": lambda: None})
    assert svc.notify("reminders", "A", "x", [RECORD], handlers={"record": lambda: None}) == (
        "suppressed"
    )


def run_with_timeout(target: Callable[[], None]) -> None:
    worker = threading.Thread(target=target, daemon=True)
    worker.start()
    worker.join(5.0)
    assert not worker.is_alive(), "deadlock"


def test_native_handler_may_use_the_service() -> None:
    sender = FakeNotifier()
    svc = service(sender)
    done: list[int] = []

    def reentrant() -> None:
        svc.notify("reminders", "B", "y")
        for notice in svc.notices():
            svc.dismiss(notice.id)
        done.append(1)

    svc.notify("reminders", "A", "x", [RECORD], handlers={"record": reentrant})
    first = sender.sent[0].id
    run_with_timeout(lambda: sender.activate(first, "record"))
    assert done == [1]


def test_in_app_handler_may_use_the_service() -> None:
    svc = service(FakeNotifier(available=False))
    done: list[int] = []

    def reentrant() -> None:
        svc.notify("reminders", "B", "y", key="b")
        svc.notices()
        svc.dismiss("nope")
        done.append(1)

    svc.notify("reminders", "A", "x", [RECORD], handlers={"record": reentrant}, key="a")
    notice = svc.notices()[0]
    run_with_timeout(lambda: svc.run_action(notice.id, "record"))
    assert done == [1]
    assert [n.title for n in svc.notices()] == ["B"]


def _handler() -> Callable[[], None]:
    def handler() -> None:
        return None

    return handler


def test_evicted_in_app_notices_drop_their_handlers() -> None:
    svc = service(FakeNotifier(available=False))
    first = _handler()
    ref = weakref.ref(first)
    svc.notify("reminders", "A", "x", [RECORD], handlers={"record": first})
    oldest = svc.notices()[0].id
    del first
    for i in range(50):
        svc.notify("reminders", f"N{i}", "x", [RECORD], handlers={"record": _handler()})
    gc.collect()
    assert ref() is None
    with pytest.raises(KeyError):
        svc.run_action(oldest, "record")


def test_evicted_native_entries_drop_their_handlers() -> None:
    sender = FakeNotifier()
    svc = service(sender)
    runs: list[str] = []
    first = recorder(runs, "first")
    ref = weakref.ref(first)
    svc.notify("reminders", "A", "x", [RECORD], handlers={"record": first})
    oldest = sender.sent[0].id
    del first
    for i in range(100):
        svc.notify("reminders", f"N{i}", "x", [RECORD], handlers={"record": _handler()})
    gc.collect()
    assert ref() is None
    sender.activate(oldest, "record")
    assert runs == []
