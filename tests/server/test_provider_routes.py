"""The provider endpoints, with fake vendors and a fake credential store."""

import logging
import threading
from collections.abc import Callable
from inspect import iscoroutinefunction
from io import BytesIO
from pathlib import Path
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from scribe.core.ports import CredentialsRejected, StoreLocked
from scribe.core.providers import UnknownVendor
from scribe.core.registry import CredentialField, ProviderKind
from scribe.server.routes import providers
from scribe.server.services import Services, delete_all
from tests.fakes.credentials import FakeBackend
from tests.fakes.vendor import FakeTester, fake_vendor
from tests.server.conftest import ClientWith

SECRET = "sk-" + "q7" * 20
URL = "/providers/fake-llm/credentials"
VALUES = {"api_key": SECRET, "region": "eu"}
FIELDS = (
    CredentialField("api_key", "API key"),
    CredentialField("region", "Region", secret=False),
    CredentialField("project", "Project", secret=False, required=False),
)
NO_STORE = "No credential store is available."


class Running:
    def __init__(self, client: TestClient, services: Services, tester: FakeTester) -> None:
        self.client = client
        self.services = services
        self.tester = tester
        vault = services.vault
        self.backend: FakeBackend = vault._backend  # pyright: ignore

    def vendor(self) -> dict[str, object]:
        response = self.client.get("/providers")
        assert response.status_code == 200
        return response.json()["kinds"][1]["vendors"][0]

    def save(self, values: dict[str, str] | None = None) -> None:
        response = self.client.put(URL, json={"values": VALUES if values is None else values})
        assert response.status_code == 204, response.text


@pytest.fixture
def running(client_with: ClientWith, tmp_path: Path) -> Running:
    tester = FakeTester()
    client, services = client_with(tmp_path, vendors=[fake_vendor(fields=FIELDS, tester=tester)])
    return Running(client, services, tester)


def test_only_the_calendar_kind_has_built_in_vendors(
    client_with: ClientWith, tmp_path: Path
) -> None:
    # How sign-in vendors are listed: tests/server/test_calendar_routes.py.
    client, _ = client_with(tmp_path)
    kinds = {
        k["kind"]: [v["id"] for v in k["vendors"]] for k in client.get("/providers").json()["kinds"]
    }
    assert kinds == {
        ProviderKind.TRANSCRIPTION: [],
        ProviderKind.LLM: [],
        ProviderKind.CALENDAR: ["microsoft", "google"],
    }


def test_a_vendor_is_listed_with_what_it_needs(running: Running) -> None:
    assert running.vendor() == {
        "id": "fake-llm",
        "name": "Fake LLM",
        "capabilities": ["summaries"],
        "auth": "fields",
        "fields": [
            {"id": "api_key", "label": "API key", "secret": True, "required": True},
            {"id": "region", "label": "Region", "secret": False, "required": True},
            {"id": "project", "label": "Project", "secret": False, "required": False},
        ],
        "registration": [],
        "configured": False,
        "values": {},
        "masked": {},
        "test": None,
    }


def test_a_saved_secret_is_in_no_response_or_log(
    running: Running, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    client = running.client

    responses = [
        client.put(URL, json={"values": VALUES}),
        client.get("/providers"),
        client.post("/providers/fake-llm/test"),
        client.get("/providers"),
        client.get("/credential-store"),
        client.delete(URL),
    ]

    assert all(response.is_success for response in responses)
    assert all(SECRET not in response.text for response in responses)
    assert SECRET not in caplog.text
    assert running.tester.calls[0][0] == VALUES


def test_save_test_and_remove(running: Running) -> None:
    running.save()
    vendor = running.vendor()
    assert (vendor["configured"], vendor["values"]) == (True, {"region": "eu"})
    assert vendor["masked"] == {"api_key": "••••••••" + SECRET[-4:]}

    running.tester.outcome = CredentialsRejected()
    result = {"status": "rejected", "message": "The vendor rejected the credentials."}
    assert running.client.post("/providers/fake-llm/test").json() == result
    assert running.vendor()["test"] == result

    assert running.client.delete(URL).status_code == 204
    assert running.vendor()["configured"] is False
    assert running.services.vault.read("provider/fake-llm/api_key") is None


def test_missing_values(running: Running) -> None:
    response = running.client.put(URL, json={"values": {"api_key": " "}})
    assert response.status_code == 422
    assert response.json()["code"] == "missing-fields"
    assert response.json()["missing"] == ["api_key", "region"]
    assert not running.backend.items


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"values": {**VALUES, SECRET: "x"}}, id="undeclared-key"),
        pytest.param({"values": {SECRET: 1}}, id="key-of-a-bad-value"),
        pytest.param({"values": {SECRET: [SECRET]}}, id="key-of-a-list"),
        pytest.param({"values": {"api_key": [SECRET]}}, id="bad-value"),
        pytest.param({"values": SECRET}, id="not-a-mapping"),
    ],
)
def test_a_refused_request_repeats_nothing(
    running: Running, caplog: pytest.LogCaptureFixture, body: object
) -> None:
    caplog.set_level(logging.DEBUG)
    response = running.client.put(URL, json=body)
    assert response.status_code == 422
    assert SECRET not in response.text
    assert SECRET not in caplog.text
    assert not running.backend.items


@pytest.mark.parametrize(
    ("method", "path"),
    [("put", "credentials"), ("delete", "credentials"), ("post", "test")],
)
def test_an_unknown_vendor(running: Running, method: str, path: str) -> None:
    kwargs = {"json": {"values": VALUES}} if method == "put" else {}
    response = running.client.request(method, f"/providers/nobody/{path}", **kwargs)  # pyright: ignore
    assert response.status_code == 404
    assert response.json()["code"] == "unknown-vendor"
    assert SECRET not in response.text


def test_a_kind_of_a_mapped_error_is_answered_like_it(running: Running) -> None:
    class Retired(UnknownVendor):
        pass

    def retired() -> None:
        raise Retired

    cast(FastAPI, running.client.app).get("/retired")(retired)
    response = running.client.get("/retired")
    assert response.status_code == 404
    assert response.json()["code"] == "unknown-vendor"


def test_testing_a_vendor_that_is_not_set_up(running: Running) -> None:
    response = running.client.post("/providers/fake-llm/test")
    assert response.status_code == 409
    assert response.json()["code"] == "not-configured"
    assert not running.tester.calls


def test_a_secret_that_cannot_be_stored_whole(running: Running) -> None:
    long = "z" * (16 * 1024 + 1)
    response = running.client.put(URL, json={"values": {**VALUES, "api_key": long}})
    assert response.status_code == 422
    assert response.json()["code"] == "secret-rejected"
    assert long not in response.text


def test_without_a_credential_store(running: Running) -> None:
    running.backend.unavailable = NO_STORE
    client = running.client

    assert client.get("/data").status_code == 200
    assert client.get("/providers").status_code == 200
    assert client.get("/credential-store").json() == {"usable": False, "problem": NO_STORE}
    response = client.put(URL, json={"values": VALUES})
    assert response.status_code == 503
    assert response.json() == {"code": "store-unavailable", "detail": NO_STORE, "missing": []}


def test_a_locked_credential_store(running: Running) -> None:
    running.save()
    running.backend.error = StoreLocked("The keyring is locked.")
    client = running.client

    assert client.get("/data").status_code == 200
    assert running.vendor()["masked"] == {"api_key": None}
    assert client.get("/credential-store").json() == {"usable": True, "problem": None}
    for response in (client.put(URL, json={"values": VALUES}), client.delete(URL)):
        assert response.status_code == 503
        assert response.json()["code"] == "store-locked"


def test_unusable_data(running: Running) -> None:
    running.services.db.mark_damaged("The database is damaged.")
    response = running.client.put(URL, json={"values": VALUES})
    assert response.status_code == 409
    assert response.json()["code"] == "data-unavailable"
    assert not running.backend.items


def test_routes_run_in_threads() -> None:
    # The credential store can block, and a test takes up to 30 seconds.
    routes = [route for route in providers.router.routes if isinstance(route, APIRoute)]
    assert len(routes) == 5
    assert not any(iscoroutinefunction(route.endpoint) for route in routes)


def _block(backend: FakeBackend, operation: str) -> tuple[threading.Event, threading.Event]:
    """Make the next `operation` of the store wait. Returns (it is waiting, let it go on)."""
    waiting, release = threading.Event(), threading.Event()
    original: Callable[..., object] = getattr(backend, operation)

    def slow(*args: str) -> object:
        setattr(backend, operation, original)
        waiting.set()
        assert release.wait(5)
        return original(*args)

    setattr(backend, operation, slow)
    return waiting, release


def test_a_save_under_way_does_not_survive_delete_all(running: Running) -> None:
    writing, release = _block(running.backend, "set")
    saving = threading.Thread(target=running.save)
    saving.start()
    assert writing.wait(5)
    deleting = threading.Thread(target=delete_all, args=(running.services,))
    deleting.start()
    deleting.join(0.2)
    assert deleting.is_alive()

    release.set()
    saving.join(5)
    deleting.join(5)

    assert not deleting.is_alive()
    assert not running.backend.items
    assert running.services.db.get("providers.fake-llm") is None


def test_a_save_during_delete_all_is_refused(running: Running) -> None:
    running.save()
    deleting_secrets, release = _block(running.backend, "delete")
    deleting = threading.Thread(target=delete_all, args=(running.services,))
    deleting.start()
    assert deleting_secrets.wait(5)

    response = running.client.put(URL, json={"values": VALUES})
    release.set()
    deleting.join(5)

    assert response.status_code == 409
    assert response.json()["code"] == "data-busy"
    assert not running.backend.items
    assert running.vendor()["configured"] is False


def test_restore_waits_for_a_save(running: Running, tmp_path: Path) -> None:
    backup = tmp_path.parent / f"{tmp_path.name}.zip"
    assert running.client.post("/data/backup", json={"destination": str(backup)}).json()["ok"]
    writing, release = _block(running.backend, "set")
    saving = threading.Thread(target=running.save)
    saving.start()
    assert writing.wait(5)
    restoring = threading.Thread(
        target=running.client.post,
        args=("/data/restore",),
        kwargs={"json": {"source": str(backup)}},
    )
    restoring.start()
    restoring.join(0.5)
    assert restoring.is_alive()

    release.set()
    saving.join(5)
    restoring.join(5)

    assert not restoring.is_alive()
    # The backup was made before the vendor was saved.
    assert running.vendor()["configured"] is False


@pytest.mark.parametrize("action", ["restore", "delete"])
def test_files_are_saved_while_a_keyring_prompt_is_waited_for(
    running: Running, tmp_path: Path, action: str
) -> None:
    files = running.services.files
    assert files is not None
    backup = tmp_path.parent / f"{tmp_path.name}.zip"
    assert running.client.post("/data/backup", json={"destination": str(backup)}).json()["ok"]
    running.save()
    reading, release = _block(running.backend, "get")
    listing = threading.Thread(target=running.client.get, args=("/providers",))
    listing.start()
    assert reading.wait(5)
    body = {"source": str(backup)} if action == "restore" else {"confirm": True}
    replacing = threading.Thread(
        target=running.client.post, args=(f"/data/{action}",), kwargs={"json": body}
    )
    replacing.start()
    replacing.join(0.5)
    assert replacing.is_alive()

    adding = threading.Thread(target=files.add, args=("recording", "a.flac", BytesIO(b"audio")))
    adding.start()
    adding.join(2)
    saved = not adding.is_alive()
    release.set()
    for thread in (listing, replacing, adding):
        thread.join(5)

    assert saved
    assert not replacing.is_alive()
