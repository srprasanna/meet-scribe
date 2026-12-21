"""The setup endpoints, over a real database in a temporary folder."""

from pathlib import Path

import pytest

from scribe.core.ports import DataBeingReplaced
from scribe.server.services import delete_all
from tests.server.conftest import ClientWith

STEPS = [
    "credential-store",
    "start-at-login",
    "update-checks",
    "calendar-accounts",
    "calendar-choose",
    "reminder-lead-time",
]


def test_first_run_offers_setup(client_with: ClientWith, tmp_path: Path) -> None:
    client, _ = client_with(tmp_path)
    response = client.get("/onboarding")
    assert response.status_code == 200
    assert response.json() == {
        "open": True,
        "current": "credential-store",
        "new_steps": [],
        "steps": [{"id": step, "status": "pending"} for step in STEPS],
    }


def test_a_step_is_recorded_and_the_new_view_returned(
    client_with: ClientWith, tmp_path: Path
) -> None:
    client, _ = client_with(tmp_path)
    response = client.post("/onboarding/steps/credential-store", json={"status": "skipped"})
    assert response.status_code == 200
    body = response.json()
    assert body["current"] == "start-at-login"
    assert body["steps"][0] == {"id": "credential-store", "status": "skipped"}
    assert client.get("/onboarding").json() == body


def test_leaving_closes_setup(client_with: ClientWith, tmp_path: Path) -> None:
    client, _ = client_with(tmp_path)
    response = client.post("/onboarding/leave")
    assert response.status_code == 200
    assert response.json()["open"] is False
    assert response.json()["current"] == "credential-store"
    assert client.get("/onboarding").json()["open"] is False


def test_an_unknown_step_is_not_found(client_with: ClientWith, tmp_path: Path) -> None:
    client, services = client_with(tmp_path)
    response = client.post("/onboarding/steps/nope", json={"status": "done"})
    assert response.status_code == 404
    assert response.json()["code"] == "unknown-step"
    assert services.db.get("onboarding") is None


@pytest.mark.parametrize("body", [{"status": "pending"}, {"status": "nope"}, {}])
def test_only_done_or_skipped_can_be_recorded(
    client_with: ClientWith, tmp_path: Path, body: dict[str, str]
) -> None:
    client, _ = client_with(tmp_path)
    assert client.post("/onboarding/steps/credential-store", json=body).status_code == 422


def test_progress_survives_a_restart(client_with: ClientWith, tmp_path: Path) -> None:
    client, services = client_with(tmp_path)
    client.post("/onboarding/steps/credential-store", json={"status": "done"})
    services.db.close()
    again, _ = client_with(tmp_path)
    assert again.get("/onboarding").json()["current"] == "start-at-login"


def test_delete_all_makes_the_next_run_a_first_run(client_with: ClientWith, tmp_path: Path) -> None:
    client, services = client_with(tmp_path)
    client.post("/onboarding/leave")
    assert client.post("/data/delete", json={"confirm": True}).json()["ok"]
    view = client.get("/onboarding").json()
    assert view["open"] and view["current"] == "credential-store"
    assert all(step["status"] == "pending" for step in view["steps"])
    assert services.db.get("onboarding") is None


def test_progress_is_not_written_while_delete_all_runs(
    client_with: ClientWith, tmp_path: Path
) -> None:
    client, services = client_with(tmp_path)
    with services.onboarding.paused():
        response = client.post("/onboarding/steps/credential-store", json={"status": "done"})
        assert response.status_code == 409
        assert response.json()["code"] == "data-busy"
    assert services.db.get("onboarding") is None


def test_delete_all_pauses_onboarding(client_with: ClientWith, tmp_path: Path) -> None:
    _, services = client_with(tmp_path)
    seen: list[bool] = []
    original = services.onboarding.paused

    def watching():  # type: ignore[no-untyped-def]
        seen.append(True)
        return original()

    services.onboarding.paused = watching  # type: ignore[method-assign]
    delete_all(services)
    assert seen == [True]


def test_restore_brings_back_the_backups_progress(client_with: ClientWith, tmp_path: Path) -> None:
    client, _ = client_with(tmp_path / "data")
    client.post("/onboarding/steps/credential-store", json={"status": "done"})
    backup = tmp_path / "backup.zip"
    assert client.post("/data/backup", json={"destination": str(backup)}).json()["ok"]
    client.post("/onboarding/steps/start-at-login", json={"status": "done"})
    assert client.post("/data/restore", json={"source": str(backup)}).json()["ok"]
    statuses = {s["id"]: s["status"] for s in client.get("/onboarding").json()["steps"]}
    assert statuses == {
        "credential-store": "done",
        "start-at-login": "pending",
        "update-checks": "pending",
        "calendar-accounts": "pending",
        "calendar-choose": "pending",
        "reminder-lead-time": "pending",
    }


def test_restore_pauses_onboarding(client_with: ClientWith, tmp_path: Path) -> None:
    client, services = client_with(tmp_path / "data")
    backup = tmp_path / "backup.zip"
    client.post("/data/backup", json={"destination": str(backup)})
    entered: list[bool] = []
    original = services.onboarding.paused

    def watching():  # type: ignore[no-untyped-def]
        entered.append(True)
        return original()

    services.onboarding.paused = watching  # type: ignore[method-assign]
    client.post("/data/restore", json={"source": str(backup)})
    assert entered == [True]


def test_unusable_data_does_not_open_setup(client_with: ClientWith) -> None:
    client, _ = client_with(None)
    response = client.get("/onboarding")
    assert response.status_code == 200
    assert response.json()["open"] is False
    refused = client.post("/onboarding/leave")
    assert refused.status_code == 409
    assert refused.json()["code"] == "data-unavailable"


def test_the_error_for_a_replaced_database_is_not_a_crash() -> None:
    assert "deleted or restored" in str(DataBeingReplaced())
