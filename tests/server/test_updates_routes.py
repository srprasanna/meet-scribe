"""The updates endpoints."""

from pathlib import Path

import pytest

from tests.fakes.recording import FakeRecording
from tests.server.conftest import ClientWith


def test_the_default_is_reported(client_with: ClientWith, tmp_path: Path) -> None:
    client, _ = client_with(tmp_path)
    response = client.get("/updates/settings")
    assert response.status_code == 200
    assert response.json() == {"auto_check": True}


def test_turning_checks_off_and_on(client_with: ClientWith, tmp_path: Path) -> None:
    client, services = client_with(tmp_path)
    assert client.put("/updates/settings", json={"auto_check": False}).status_code == 204
    assert client.get("/updates/settings").json() == {"auto_check": False}
    assert services.updates.auto_check() is False
    assert client.put("/updates/settings", json={"auto_check": True}).status_code == 204
    assert client.get("/updates/settings").json() == {"auto_check": True}


@pytest.mark.parametrize("body", [{}, {"auto_check": "false"}, {"auto_check": 0}])
def test_only_a_boolean_is_taken(client_with: ClientWith, tmp_path: Path, body: object) -> None:
    client, _ = client_with(tmp_path)
    assert client.put("/updates/settings", json=body).status_code == 422
    assert client.get("/updates/settings").json() == {"auto_check": True}


def test_unusable_data_is_reported(client_with: ClientWith) -> None:
    client, _ = client_with(None)
    assert client.get("/updates/settings").status_code == 409
    assert client.put("/updates/settings", json={"auto_check": False}).status_code == 409


def test_a_choice_is_not_saved_while_the_data_is_being_replaced(
    client_with: ClientWith, tmp_path: Path
) -> None:
    client, services = client_with(tmp_path)
    with services.onboarding.paused():
        response = client.put("/updates/settings", json={"auto_check": False})
    assert response.status_code == 409
    assert response.json()["code"] == "data-busy"
    assert client.get("/updates/settings").json() == {"auto_check": True}


def test_updates_view_and_result(client_with: ClientWith, tmp_path: Path) -> None:
    client, _ = client_with(tmp_path, install_type="nsis")
    view = client.get("/updates").json()
    assert view["available"] is None
    assert view["install_allowed"] is True and view["install_type"] == "nsis"
    body = {"ok": True, "available": {"version": "0.2.0", "notes": "<b>x</b>"}}
    assert client.post("/updates/result", json=body).status_code == 204
    view = client.get("/updates").json()
    assert view["available"] == {"version": "0.2.0", "notes": "<b>x</b>"}
    assert view["last_success"] is not None


def test_recording_blocks_install(client_with: ClientWith, tmp_path: Path) -> None:
    client, _ = client_with(tmp_path, install_type="msi", recording=FakeRecording(True))
    view = client.get("/updates").json()
    assert view["install_allowed"] is False and view["blocked_reason"]


def test_updates_info_has_no_check_due(client_with: ClientWith, tmp_path: Path) -> None:
    client, _ = client_with(tmp_path)
    assert "check_due" not in client.get("/updates").json()


def test_updates_with_unusable_data_still_answer(client_with: ClientWith) -> None:
    client, _ = client_with(None)
    response = client.get("/updates")
    assert response.status_code == 200
    assert "check_due" not in response.json()


def test_a_result_is_not_taken_while_data_is_replaced(
    client_with: ClientWith, tmp_path: Path
) -> None:
    client, services = client_with(tmp_path)
    with services.onboarding.paused():
        response = client.post("/updates/result", json={"ok": True})
    assert response.status_code == 409
    assert services.updates.view().last_success is None


def test_a_result_needs_a_real_boolean(client_with: ClientWith, tmp_path: Path) -> None:
    client, _ = client_with(tmp_path)
    assert client.post("/updates/result", json={"ok": "true"}).status_code == 422
