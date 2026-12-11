"""The update settings endpoints. Update checks themselves are not here yet."""

from pathlib import Path

import pytest

from scribe.core.updates import UpdateSettings
from tests.fakes.settings import FakeSettings
from tests.server.conftest import ClientWith


def test_checks_are_on_unless_turned_off() -> None:
    settings = UpdateSettings(FakeSettings())
    assert settings.auto_check is True
    settings.set_auto_check(False)
    assert settings.auto_check is False
    settings.set_auto_check(True)
    assert settings.auto_check is True


def test_the_choice_is_kept_by_the_store() -> None:
    store = FakeSettings()
    UpdateSettings(store).set_auto_check(False)
    assert UpdateSettings(store).auto_check is False


def test_the_default_is_reported(client_with: ClientWith, tmp_path: Path) -> None:
    client, _ = client_with(tmp_path)
    response = client.get("/updates/settings")
    assert response.status_code == 200
    assert response.json() == {"auto_check": True}


def test_turning_checks_off_and_on(client_with: ClientWith, tmp_path: Path) -> None:
    client, services = client_with(tmp_path)
    assert client.put("/updates/settings", json={"auto_check": False}).status_code == 204
    assert client.get("/updates/settings").json() == {"auto_check": False}
    assert UpdateSettings(services.db).auto_check is False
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
