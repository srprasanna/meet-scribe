"""NotificationService: categories, native sending, the in-app fallback and activations."""

import logging
from typing import Any

import pytest

from scribe.core.ports import DataUnavailable, NotificationAction
from scribe.events.models import NoticesChanged, SettingsChanged
from scribe.logs.redact import Redactor
from scribe.notifications.categories import BUILTIN_CATEGORIES, NotificationCategory
from scribe.notifications.service import NotificationService
from tests.fakes.notifier import FakeNotifier
from tests.fakes.settings import FakeSettings

OPEN = NotificationAction("open", "Open")


class Harness:
    def __init__(
        self,
        sender: FakeNotifier | None = None,
        settings: Any = None,
        redactor: Redactor | None = None,
    ) -> None:
        self.sender = sender or FakeNotifier()
        self.settings = settings if settings is not None else FakeSettings()
        self.events: list[Any] = []
        self.shown: list[str | None] = []
        redact = redactor or Redactor()
        self.service = NotificationService(
            self.sender,
            self.settings,
            BUILTIN_CATEGORIES,
            self.events.append,
            self.shown.append,
            redact=lambda text: redact.redact(text, logging.INFO),
        )


def test_native_when_available() -> None:
    h = Harness()
    assert h.service.notify("updates", "Update", "0.2 is ready") == "native"
    assert [n.title for n in h.sender.sent] == ["Update"]
    assert h.service.notices() == []
    assert h.events == []


def test_category_off_sends_nothing_and_no_notice() -> None:
    h = Harness()
    h.service.set_enabled("updates", False)
    assert h.service.notify("updates", "Update", "x") == "suppressed"
    assert h.sender.sent == [] and h.service.notices() == []


def test_unreadable_setting_treated_as_on() -> None:
    class Broken(FakeSettings):
        def get(self, key: str) -> Any | None:
            raise DataUnavailable("no data")

    h = Harness(settings=Broken())
    assert h.service.is_enabled("updates") is True
    assert h.service.notify("updates", "Update", "x") == "native"


def test_non_bool_setting_uses_default() -> None:
    h = Harness()
    h.settings.set("notifications.updates", "no")
    assert h.service.is_enabled("updates") is True


def test_unknown_category_raises_key_error() -> None:
    h = Harness()
    with pytest.raises(KeyError):
        h.service.notify("nope", "t", "b")
    with pytest.raises(KeyError):
        h.service.set_enabled("nope", True)


def test_fallback_when_os_refuses() -> None:
    h = Harness(FakeNotifier(result="refused"))
    assert h.service.notify("updates", "Update", "x") == "in_app"
    assert [n.title for n in h.service.notices()] == ["Update"]
    assert h.events == [NoticesChanged()]


def test_fallback_when_actions_unsupported() -> None:
    h = Harness(FakeNotifier(actions=False))
    assert h.service.notify("updates", "Update", "x", actions=[OPEN]) == "in_app"
    assert h.sender.sent == []
    assert h.service.notices()[0].actions == (OPEN,)


def test_fallback_when_unavailable() -> None:
    h = Harness(FakeNotifier(available=False))
    assert h.service.notify("updates", "Update", "x", page="updates") == "in_app"
    assert h.service.notices()[0].page == "updates"


def test_same_key_replaces_notice() -> None:
    h = Harness(FakeNotifier(available=False))
    h.service.notify("updates", "First", "x", key="update")
    h.service.notify("updates", "Second", "x", key="update")
    assert [n.title for n in h.service.notices()] == ["Second"]


def test_dismiss_removes_and_publishes() -> None:
    h = Harness(FakeNotifier(available=False))
    h.service.notify("updates", "Update", "x")
    notice = h.service.notices()[0]
    h.events.clear()
    h.service.dismiss(notice.id)
    assert h.service.notices() == []
    assert h.events == [NoticesChanged()]
    h.service.dismiss(notice.id)  # already gone: not an error


def test_body_click_shows_window_with_page() -> None:
    h = Harness()
    h.service.notify("updates", "Update", "x", page="updates")
    h.sender.activate(h.sender.sent[0].id)
    assert h.shown == ["updates"]


def test_action_runs_once_when_activated_twice() -> None:
    h = Harness()
    runs: list[int] = []
    h.service.register_action("open", lambda: runs.append(1))
    h.service.notify("updates", "Update", "x", actions=[OPEN])
    nid = h.sender.sent[0].id
    h.sender.activate(nid, "open")
    h.sender.activate(nid, "open")
    assert runs == [1]


def test_unknown_notification_id_activation_does_nothing() -> None:
    h = Harness()
    runs: list[int] = []
    h.service.register_action("open", lambda: runs.append(1))
    h.sender.activate("unknown", "open")
    h.sender.activate("unknown")
    assert runs == [] and h.shown == []


def test_action_on_notice_runs_handler_then_dismisses() -> None:
    h = Harness(FakeNotifier(available=False))
    order: list[str] = []
    h.service.register_action("open", lambda: order.append(f"ran:{len(h.service.notices())}"))
    h.service.notify("updates", "Update", "x", actions=[OPEN])
    notice = h.service.notices()[0]
    h.service.run_action(notice.id, "open")
    assert order == ["ran:1"] and h.service.notices() == []


def test_run_action_unknown_ids() -> None:
    h = Harness(FakeNotifier(available=False))
    h.service.register_action("open", lambda: None)
    h.service.notify("updates", "Update", "x", actions=[OPEN])
    notice = h.service.notices()[0]
    with pytest.raises(KeyError):
        h.service.run_action("nope", "open")
    with pytest.raises(KeyError):
        h.service.run_action(notice.id, "other")
    assert len(h.service.notices()) == 1


def test_notification_text_has_no_paths_or_tokens() -> None:
    redactor = Redactor()
    redactor.add_secret("s3cret-token-value")
    h = Harness(redactor=redactor)
    h.service.notify("updates", "Key s3cret-token-value", "api_key=abcdefgh1234")
    sent = h.sender.sent[0]
    assert "s3cret" not in sent.title and "[redacted]" in sent.title
    assert "abcdefgh1234" not in sent.body
    h2 = Harness(FakeNotifier(available=False), redactor=redactor)
    h2.service.notify("updates", "Key s3cret-token-value", "x")
    assert "s3cret" not in h2.service.notices()[0].title


def test_set_enabled_publishes_settings_changed_with_no_text() -> None:
    h = Harness()
    h.service.set_enabled("updates", False)
    assert h.events == [SettingsChanged(area="notifications")]
    assert h.service.categories_view() == [
        (BUILTIN_CATEGORIES[0], False),
        (BUILTIN_CATEGORIES[1], True),
    ]


def test_events_carry_only_their_type() -> None:
    h = Harness(FakeNotifier(available=False))
    h.service.notify("updates", "Secret title", "Secret body")
    h.service.set_enabled("updates", False)
    for event in h.events:
        dumped = event.model_dump()
        assert "Secret" not in str(dumped)
        assert set(dumped) <= {"type", "area"}


def test_category_default_off_is_respected() -> None:
    sender = FakeNotifier()
    service = NotificationService(
        sender,
        FakeSettings(),
        [NotificationCategory("x", "X", default=False)],
        lambda e: None,
        lambda p: None,
    )
    assert service.notify("x", "t", "b") == "suppressed"


def test_fallback_says_why_in_the_debug_log(caplog: pytest.LogCaptureFixture) -> None:
    h = Harness(FakeNotifier(available=False))
    with caplog.at_level(logging.DEBUG, logger="scribe.notifications.service"):
        assert h.service.notify("updates", "Title", "Body text") == "in_app"
    records = [r for r in caplog.records if "shown in the app" in r.getMessage()]
    assert len(records) == 1 and records[0].levelno == logging.DEBUG
    assert "Notifications are off" in records[0].getMessage()
    assert "Body text" not in records[0].getMessage()


def test_fallback_log_is_below_info(caplog: pytest.LogCaptureFixture) -> None:
    h = Harness(FakeNotifier(result="refused"))
    with caplog.at_level(logging.INFO, logger="scribe.notifications.service"):
        h.service.notify("updates", "Title", "Body text")
    assert caplog.records == []


def test_turning_a_category_off_takes_down_its_notices() -> None:
    h = Harness(FakeNotifier(available=False))
    h.service.notify("updates", "Update ready", "x")
    h.events.clear()
    h.service.set_enabled("updates", False)
    assert h.service.notices() == []
    assert h.events == [SettingsChanged(area="notifications"), NoticesChanged()]


def test_turning_a_category_on_keeps_notices_and_publishes_no_notice_event() -> None:
    h = Harness(FakeNotifier(available=False))
    h.service.notify("updates", "Update ready", "x")
    h.events.clear()
    h.service.set_enabled("updates", True)
    assert len(h.service.notices()) == 1
    assert h.events == [SettingsChanged(area="notifications")]


FOUR = tuple(NotificationAction(f"a{i}", f"A{i}") for i in range(4))


def test_reminders_category_listed_and_on_by_default() -> None:
    h = Harness()
    view = {c.id: (c.label, on) for c, on in h.service.categories_view()}
    assert view["reminders"] == ("Reminders", True)
    assert view["updates"] == ("Updates", True)


def test_reminders_off_suppresses_reminders_but_not_updates() -> None:
    h = Harness()
    h.service.set_enabled("reminders", False)
    assert h.service.notify("reminders", "Standup", "in 2 minutes", FOUR) == "suppressed"
    assert h.service.notify("updates", "Update", "0.2 is ready") == "native"
    assert [n.title for n in h.sender.sent] == ["Update"]


def test_four_actions_sent_natively_when_actions_supported() -> None:
    h = Harness()
    assert h.service.notify("reminders", "Standup", "soon", FOUR) == "native"
    assert len(h.sender.sent[0].actions) == 4


def test_four_actions_in_app_when_native_has_no_actions() -> None:
    h = Harness(FakeNotifier(actions=False))
    assert h.service.notify("reminders", "Standup", "soon", FOUR) == "in_app"
    assert h.sender.sent == []
    assert [a.id for a in h.service.notices()[0].actions] == ["a0", "a1", "a2", "a3"]


@pytest.mark.parametrize("native", [True, False], ids=["native", "in-app"])
def test_lone_surrogates_in_title_and_body_are_replaced(native: bool) -> None:
    h = Harness(FakeNotifier(available=native))
    h.service.notify("updates", "Up\ud800date", "body \udfff end", key="k")
    shown = h.sender.sent if native else h.service.notices()
    [item] = shown
    assert (item.title, item.body) == ("Up\ufffddate", "body \ufffd end")
    item.title.encode("utf-8")
    item.body.encode("utf-8")
