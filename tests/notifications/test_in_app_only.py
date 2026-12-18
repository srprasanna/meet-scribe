"""In-app-only notices (ruling R35): they never reach the sender."""

import pytest

from scribe.core.ports import Notification, NotificationAction, SenderCapabilities, SendResult
from scribe.notifications.categories import BUILTIN_CATEGORIES
from scribe.notifications.service import NotificationService, UnknownCategory
from tests.fakes.notifier import FakeNotifier
from tests.fakes.settings import FakeSettings

COPY = NotificationAction("copy", "Copy")
URL = "https://example.com/secret-join"


def service(sender: FakeNotifier, settings: FakeSettings | None = None) -> NotificationService:
    return NotificationService(
        sender, settings or FakeSettings(), BUILTIN_CATEGORIES, lambda _: None, lambda _: None
    )


def test_in_app_only_never_calls_the_sender() -> None:
    sender = FakeNotifier()
    svc = service(sender)
    outcome = svc.notify("reminders", "The link did not open", URL, in_app_only=True, key="k")
    assert outcome == "in_app"
    assert sender.sent == []
    (notice,) = svc.notices()
    assert notice.body == URL
    assert notice.key == "k"


def test_in_app_only_keeps_page_actions_and_handlers() -> None:
    svc = service(FakeNotifier())
    runs: list[str] = []
    svc.notify(
        "reminders", "t", "b", [COPY], page="/agenda", in_app_only=True,
        handlers={"copy": lambda: runs.append("x")},
    )  # fmt: skip
    (notice,) = svc.notices()
    assert notice.page == "/agenda"
    svc.run_action(notice.id, "copy")
    assert runs == ["x"]


def test_in_app_only_is_shown_even_when_the_category_is_off() -> None:
    """It answers the user's own click, so the category does not gate it."""
    sender = FakeNotifier()
    svc = service(sender)
    svc.set_enabled("reminders", False)
    assert svc.notify("reminders", "t", URL, in_app_only=True) == "in_app"
    assert [n.body for n in svc.notices()] == [URL]
    assert sender.sent == []


def test_in_app_only_still_refuses_an_unknown_category() -> None:
    with pytest.raises(UnknownCategory):
        service(FakeNotifier()).notify("nope", "t", "b", in_app_only=True)


def test_in_app_only_never_asks_the_sender_anything() -> None:
    class Hostile(FakeNotifier):
        def capabilities(self) -> SenderCapabilities:
            raise AssertionError("capabilities asked")

        def send(self, notification: Notification) -> SendResult:
            raise AssertionError("send called")

    svc = service(Hostile())
    assert svc.notify("reminders", "t", URL, in_app_only=True) == "in_app"


def test_in_app_only_replaces_by_key_and_redacts() -> None:
    svc = NotificationService(
        FakeNotifier(),
        FakeSettings(),
        BUILTIN_CATEGORIES,
        lambda _: None,
        lambda _: None,
        redact=lambda text: text.replace("secret", "***"),
    )
    svc.notify("reminders", "t", "secret 1", in_app_only=True, key="k")
    svc.notify("reminders", "t", "secret 2", in_app_only=True, key="k")
    (notice,) = svc.notices()
    assert notice.body == "*** 2"
