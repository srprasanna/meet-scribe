"""The notification settings and notice endpoints."""

from pathlib import Path

from scribe.core.ports import NotificationAction
from scribe.events.models import NoticesChanged, SettingsChanged
from tests.fakes.notifier import FakeNotifier
from tests.server.conftest import ClientWith
from tests.server.test_events_publishers import capture


def test_settings_list_every_category(client_with: ClientWith, tmp_path: Path) -> None:
    client, _ = client_with(tmp_path)
    response = client.get("/notifications/settings")
    assert response.status_code == 200
    assert response.json() == {
        "categories": [
            {"id": "updates", "label": "Updates", "enabled": True},
            {"id": "reminders", "label": "Reminders", "enabled": True},
        ]
    }


def test_turning_a_category_off_and_on(client_with: ClientWith, tmp_path: Path) -> None:
    client, services = client_with(tmp_path, sender=FakeNotifier())
    seen = capture(services)
    assert client.put("/notifications/settings/updates", json={"enabled": False}).status_code == 204
    assert client.get("/notifications/settings").json()["categories"][0]["enabled"] is False
    assert seen == [SettingsChanged(area="notifications")]
    assert client.put("/notifications/settings/updates", json={"enabled": True}).status_code == 204
    assert services.notifications.is_enabled("updates") is True


def test_unknown_category_is_404(client_with: ClientWith, tmp_path: Path) -> None:
    client, services = client_with(tmp_path)
    seen = capture(services)
    response = client.put("/notifications/settings/nope", json={"enabled": False})
    assert response.status_code == 404
    assert response.json()["code"] == "unknown-category"
    assert seen == []


def test_only_a_boolean_is_taken(client_with: ClientWith, tmp_path: Path) -> None:
    client, _ = client_with(tmp_path)
    assert client.put("/notifications/settings/updates", json={"enabled": "no"}).status_code == 422


def test_unusable_data_is_reported_and_publishes_nothing(client_with: ClientWith) -> None:
    client, services = client_with(None)
    seen = capture(services)
    assert client.put("/notifications/settings/updates", json={"enabled": False}).status_code == 409
    assert seen == []


def test_a_choice_is_not_saved_while_the_data_is_being_replaced(
    client_with: ClientWith, tmp_path: Path
) -> None:
    client, services = client_with(tmp_path)
    with services.onboarding.paused():
        response = client.put("/notifications/settings/updates", json={"enabled": False})
    assert response.status_code == 409
    assert response.json()["code"] == "data-busy"
    assert services.notifications.is_enabled("updates") is True


def _with_notice(client_with: ClientWith, tmp_path: Path):  # type: ignore[no-untyped-def]
    client, services = client_with(tmp_path, sender=FakeNotifier(available=False))
    ran: list[int] = []
    services.notifications.register_action("open", lambda: ran.append(1))
    services.notifications.notify(
        "updates", "Update", "0.2 is ready", [NotificationAction("open", "Open")], page="updates"
    )
    return client, services, ran


def test_notices_are_listed(client_with: ClientWith, tmp_path: Path) -> None:
    client, services, _ = _with_notice(client_with, tmp_path)
    [notice] = client.get("/notices").json()
    assert notice == {
        "id": services.notifications.notices()[0].id,
        "category": "updates",
        "title": "Update",
        "body": "0.2 is ready",
        "actions": [{"id": "open", "label": "Open"}],
        "page": "updates",
    }


def test_dismissing_a_notice_publishes(client_with: ClientWith, tmp_path: Path) -> None:
    client, services, _ = _with_notice(client_with, tmp_path)
    seen = capture(services)
    notice_id = client.get("/notices").json()[0]["id"]
    assert client.delete(f"/notices/{notice_id}").status_code == 204
    assert client.get("/notices").json() == []
    assert seen == [NoticesChanged()]
    assert client.delete(f"/notices/{notice_id}").status_code == 204


def test_running_a_notice_action(client_with: ClientWith, tmp_path: Path) -> None:
    client, _, ran = _with_notice(client_with, tmp_path)
    notice_id = client.get("/notices").json()[0]["id"]
    assert client.post(f"/notices/{notice_id}/actions/open").status_code == 204
    assert ran == [1]
    assert client.get("/notices").json() == []


def test_unknown_notice_or_action_is_404(client_with: ClientWith, tmp_path: Path) -> None:
    client, _, ran = _with_notice(client_with, tmp_path)
    notice_id = client.get("/notices").json()[0]["id"]
    assert client.post("/notices/nope/actions/open").status_code == 404
    response = client.post(f"/notices/{notice_id}/actions/nope")
    assert response.status_code == 404 and response.json()["code"] == "unknown-action"
    assert ran == [] and len(client.get("/notices").json()) == 1


def test_turning_a_category_off_removes_its_notices_and_says_so(
    client_with: ClientWith, tmp_path: Path
) -> None:
    client, services, _ = _with_notice(client_with, tmp_path)
    seen = capture(services)
    assert client.put("/notifications/settings/updates", json={"enabled": False}).status_code == 204
    assert client.get("/notices").json() == []
    assert seen == [SettingsChanged(area="notifications"), NoticesChanged()]


def test_notice_handlers_are_not_exposed_and_run_through_the_route(
    client_with: ClientWith, tmp_path: Path
) -> None:
    client, services = client_with(tmp_path, sender=FakeNotifier(available=False))
    ran: list[str] = []
    services.notifications.notify(
        "reminders",
        "Standup",
        "Starts at 10:00",
        [NotificationAction("record", "Record")],
        handlers={"record": lambda: ran.append("own")},
    )
    [notice] = client.get("/notices").json()
    assert set(notice) == {"id", "category", "title", "body", "actions", "page"}
    assert client.post(f"/notices/{notice['id']}/actions/record").status_code == 204
    assert ran == ["own"]
