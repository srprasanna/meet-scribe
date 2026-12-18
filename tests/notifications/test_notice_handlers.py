"""Handlers that belong to one notification (ruling R34): two notices with the same action id
each run their own, and a handler lives only as long as its notice."""

import logging
from collections.abc import Callable

import pytest

from scribe.core.ports import NotificationAction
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
