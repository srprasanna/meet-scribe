"""An update found is announced once per version, with an Install action."""

from pathlib import Path
from typing import Any

from scribe.core.ports import NotificationAction
from scribe.events.models import CoreEvent, UpdateChanged
from scribe.server.services import Services
from tests.fakes.notifier import FakeNotifier
from tests.fakes.recording import FakeRecording
from tests.server.conftest import ClientWith

TITLE = "Update ready to install"


def found(version: str) -> dict[str, Any]:
    return {"ok": True, "available": {"version": version}}


def events(services: Services) -> list[CoreEvent]:
    seen: list[CoreEvent] = []
    services.events.publish = seen.append  # type: ignore[method-assign]
    return seen


def test_new_version_notifies_once(client_with: ClientWith, tmp_path: Path) -> None:
    notifier = FakeNotifier()
    client, _ = client_with(tmp_path, sender=notifier, install_type="msi")
    assert client.post("/updates/result", json=found("9.9.9")).status_code == 204
    assert client.post("/updates/result", json=found("9.9.9")).status_code == 204
    [sent] = notifier.sent
    assert sent.title == TITLE
    assert sent.body == "Meet Scribe 9.9.9 is available."
    assert sent.actions == (NotificationAction("install_update", "Install"),)


def test_new_later_version_notifies_again(client_with: ClientWith, tmp_path: Path) -> None:
    notifier = FakeNotifier()
    client, _ = client_with(tmp_path, sender=notifier)
    client.post("/updates/result", json=found("9.9.9"))
    client.post("/updates/result", json=found("9.9.10"))
    assert [n.body for n in notifier.sent] == [
        "Meet Scribe 9.9.9 is available.",
        "Meet Scribe 9.9.10 is available.",
    ]


def test_category_off_no_notification_but_update_changed_still_published(
    client_with: ClientWith, tmp_path: Path
) -> None:
    notifier = FakeNotifier()
    client, services = client_with(tmp_path, sender=notifier)
    assert client.put("/notifications/settings/updates", json={"enabled": False}).status_code == 204
    seen = events(services)
    client.post("/updates/result", json=found("9.9.9"))
    assert notifier.sent == [] and services.notifications.notices() == []
    assert seen == [UpdateChanged()]


def test_failed_check_changes_nothing_and_does_not_announce(
    client_with: ClientWith, tmp_path: Path
) -> None:
    notifier = FakeNotifier()
    client, services = client_with(tmp_path, sender=notifier)
    seen = events(services)
    client.post("/updates/result", json={"ok": False})
    assert notifier.sent == [] and seen == []


def test_the_result_publishes_update_changed_once(client_with: ClientWith, tmp_path: Path) -> None:
    client, services = client_with(tmp_path, sender=FakeNotifier())
    seen = events(services)
    client.post("/updates/result", json=found("9.9.9"))
    assert seen == [UpdateChanged()]


def _announced(
    client_with: ClientWith, tmp_path: Path, **overrides: Any
) -> tuple[FakeNotifier, list[str | None]]:
    notifier = FakeNotifier()
    shown: list[str | None] = []
    client, _ = client_with(tmp_path, sender=notifier, show_window=shown.append, **overrides)
    client.post("/updates/result", json=found("9.9.9"))
    return notifier, shown


def test_install_action_allowed_sends_show_with_install_param(
    client_with: ClientWith, tmp_path: Path
) -> None:
    notifier, shown = _announced(client_with, tmp_path, install_type="msi")
    notifier.activate(notifier.sent[0].id, "install_update")
    assert shown == ["/settings/updates?install=1"]


def test_install_action_blocked_by_recording_posts_notice_with_reason_and_no_show(
    client_with: ClientWith, tmp_path: Path
) -> None:
    notifier = FakeNotifier()
    shown: list[str | None] = []
    client, services = client_with(
        tmp_path,
        sender=notifier,
        show_window=shown.append,
        install_type="msi",
        recording=FakeRecording(True),
    )
    client.post("/updates/result", json=found("9.9.9"))
    notifier.activate(notifier.sent[0].id, "install_update")
    assert shown == []
    [notice] = [n for n in notifier.sent if n.title == "Update not installed"]
    assert notice.body == services.updates.view().blocked_reason
    assert "recording" in notice.body


def test_install_action_on_non_self_updating_install_posts_reason(
    client_with: ClientWith, tmp_path: Path
) -> None:
    notifier, shown = _announced(client_with, tmp_path, install_type="deb")
    notifier.activate(notifier.sent[0].id, "install_update")
    assert shown == []
    assert notifier.sent[-1].title == "Update not installed"
    assert "not updated by the app" in notifier.sent[-1].body


def test_delete_all_forgets_notified_version(client_with: ClientWith, tmp_path: Path) -> None:
    notifier = FakeNotifier()
    client, _ = client_with(tmp_path, sender=notifier)
    client.post("/updates/result", json=found("9.9.9"))
    assert client.post("/data/delete", json={"confirm": True}).status_code == 200
    client.post("/updates/result", json=found("9.9.9"))
    assert len([n for n in notifier.sent if n.title == TITLE]) == 2
