import logging
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Annotated, cast

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from scribe.core.ports import (
    DataUnavailable,
    StoreAccessFailed,
    StoreError,
    StoreLocked,
    StoreUnavailable,
)
from scribe.server.app import create_app
from scribe.server.errors import require_files
from scribe.storage.database import DataState
from scribe.storage.files import FileStore
from tests.server.conftest import TOKEN, ClientWith

AUTH = {"Authorization": f"Bearer {TOKEN}"}


def info(client: TestClient) -> dict[str, str | None]:
    response = client.get("/data")
    assert response.status_code == 200
    return response.json()


def raising(client: TestClient, error: Exception) -> TestClient:
    def boom() -> None:
        raise error

    cast(FastAPI, client.app).get("/boom")(boom)
    return client


def test_ok_gives_the_folder(client_with: ClientWith, tmp_path: Path) -> None:
    client, _ = client_with(tmp_path)
    assert info(client) == {"state": "ok", "problem": None, "folder": str(tmp_path)}


def test_requires_the_token(client_with: ClientWith, tmp_path: Path) -> None:
    client, _ = client_with(tmp_path)
    response = client.get("/data", headers={"Authorization": "Bearer wrong"})
    assert response.status_code == 401
    assert str(tmp_path) not in response.text


def test_damaged_database(client_with: ClientWith, tmp_path: Path) -> None:
    database = tmp_path / "db" / "scribe.db"
    database.parent.mkdir()
    database.write_bytes(b"garbage" * 100)
    client, _ = client_with(tmp_path)
    body = info(client)
    assert (body["state"], body["folder"]) == ("damaged", str(tmp_path))
    assert str(database) in str(body["problem"])
    assert "it is not a database" not in str(body["problem"])
    assert database.read_bytes() == b"garbage" * 100


def test_newer_data_asks_for_an_update(client_with: ClientWith, tmp_path: Path) -> None:
    database = tmp_path / "db" / "scribe.db"
    database.parent.mkdir()
    with closing(sqlite3.connect(database)) as conn:
        conn.execute("PRAGMA user_version = 999")
    client, _ = client_with(tmp_path)
    body = info(client)
    assert (body["state"], body["folder"]) == ("newer", str(tmp_path))
    assert "latest version" in str(body["problem"])


def test_blocked_data_folder(client_with: ClientWith, tmp_path: Path) -> None:
    blocked = tmp_path / "blocked"
    blocked.write_text("a file where the folder should be")
    client, services = client_with(blocked)
    body = info(client)
    assert (body["state"], body["folder"]) == ("unwritable", str(blocked))
    assert str(blocked) in str(body["problem"])
    assert services.data_problem
    assert body["problem"] != services.data_problem  # that one ends with the OS's own words
    assert list(tmp_path.iterdir()) == [blocked]


def test_no_data_folder_is_worded_for_users(client_with: ClientWith) -> None:
    client, _ = client_with(None)
    body = info(client)
    assert (body["state"], body["folder"]) == ("unwritable", None)
    assert body["problem"]
    assert "SCRIBE" not in body["problem"]


def test_failed_upgrade_hides_the_error(client_with: ClientWith, tmp_path: Path) -> None:
    client, services = client_with(tmp_path)
    services.db.close()
    services.db.state, services.db.problem = DataState.UPGRADE_FAILED, "near 'x': syntax error"
    body = info(client)
    assert body["state"] == "upgradeFailed"
    assert str(tmp_path) in str(body["problem"])
    assert "syntax error" not in str(body["problem"])


def test_data_unavailable_is_409_in_user_words(
    client_with: ClientWith, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    client, services = client_with(tmp_path)
    services.db.close()
    services.db.state, services.db.problem = DataState.DAMAGED, "raw reason"
    with caplog.at_level(logging.WARNING):
        response = raising(client, DataUnavailable("raw reason")).get("/boom")
    assert response.status_code == 409
    assert response.json() == {
        "code": "data-unavailable",
        "detail": info(client)["problem"],
        "missing": [],
    }
    assert "raw reason" in caplog.text


def test_data_unavailable_while_the_state_is_ok(client_with: ClientWith, tmp_path: Path) -> None:
    client, _ = client_with(tmp_path)
    response = raising(client, DataUnavailable("raw reason")).get("/boom")
    assert response.status_code == 409
    assert response.json()["detail"]
    assert "raw reason" not in response.text


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (StoreLocked("The store is locked."), "store-locked"),
        (StoreUnavailable("There is no store."), "store-unavailable"),
        (StoreAccessFailed("It was refused."), "store-failed"),
        (StoreError("It failed."), "store-failed"),
    ],
)
def test_store_errors_are_503(
    client_with: ClientWith, tmp_path: Path, error: StoreError, code: str
) -> None:
    client, _ = client_with(tmp_path)
    response = raising(client, error).get("/boom")
    assert response.status_code == 503
    assert response.json() == {"code": code, "detail": str(error), "missing": []}


def test_without_services_is_503() -> None:
    response = TestClient(create_app(TOKEN), headers=AUTH).get("/data")
    assert response.status_code == 503
    assert response.json()["code"] == "services-unavailable"


@pytest.mark.parametrize("has_folder", [True, False])
def test_file_routes_need_a_data_folder(
    client_with: ClientWith, tmp_path: Path, has_folder: bool
) -> None:
    client, _ = client_with(tmp_path if has_folder else None)

    def files(store: Annotated[FileStore, Depends(require_files)]) -> int:
        return len(store.list_files())

    cast(FastAPI, client.app).get("/files-probe")(files)
    response = client.get("/files-probe")
    if has_folder:
        assert (response.status_code, response.json()) == (200, 0)
    else:
        assert response.status_code == 503
        assert response.json()["code"] == "services-unavailable"
