"""The calendar account routes and the setup-guide route (design D8), over the real account
service with a fake vendor, fake loopback listeners and a fake browser.

Every response of every test is checked for the secrets fed through the fakes (tokens, the
client secret, the vendor's error text, the authorization code), and every log record at INFO
or above for those and the user's address and the sign-in URL.
"""

import base64
import json
import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from inspect import iscoroutinefunction
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from scribe.core.calendar_accounts import CalendarAccountService
from scribe.core.calendar_links import SETUP_GUIDE_URL
from scribe.core.calendar_sign_in import SignInStatus
from scribe.core.calendar_states import STATE_TEXT, state_text
from scribe.core.calendar_types import AccountState
from scribe.core.meetings import MeetingNotFound
from scribe.core.ports import DataBeingReplaced, StoreLocked
from scribe.core.registry import ProviderKind, VendorDeclaration
from scribe.core.rules import RuleNotFound
from scribe.providers.calendar.base import CalendarProvider
from scribe.providers.calendar.google import GOOGLE, GoogleCalendar
from scribe.providers.calendar.microsoft import MICROSOFT, MicrosoftCalendar
from scribe.secrets.account_secrets import VaultAccountSecrets, secret_names
from scribe.server.errors import CodedRoute
from scribe.server.routes import calendar
from scribe.server.services import Services
from scribe.server.wording import data_problem
from scribe.storage.calendar import CalendarStore
from tests.core.test_calendar_accounts_signin import NOW, FakeListener
from tests.fakes.builtins import (
    FAKE_GOOGLE_CLIENT_ID,
    FAKE_GOOGLE_SECRET,
    FAKE_MS_CLIENT_ID,
    fake_builtins,
)
from tests.fakes.calendar_vendor import (
    FAKE_VENDOR_TEXT,
    FakeCalendarProvider,
    fake_calendar_declaration,
)
from tests.fakes.credentials import FakeBackend
from tests.fakes.openers import FakeUrlOpener
from tests.fakes.vendor import fake_vendor
from tests.server.conftest import TOKEN, ClientWith

FAKE = "fake-calendar"
SECRET_ACCESS = "SECRET-access-token-1b7e"
SECRET_REFRESH = "SECRET-refresh-token-5d2c"
SECRET_CLIENT = "SECRET-client-secret-8a4f"
SECRET_VENDOR = "SECRET-vendor-text-" + FAKE_VENDOR_TEXT
SECRET_CODE = "SECRET-code-3e9d"
SECRETS = (
    SECRET_ACCESS,
    SECRET_REFRESH,
    SECRET_CLIENT,
    SECRET_VENDOR,
    SECRET_CODE,
    FAKE_GOOGLE_SECRET,
)
BUILTIN_VALUES = (FAKE_MS_CLIENT_ID, FAKE_GOOGLE_CLIENT_ID, FAKE_GOOGLE_SECRET)
ADDRESS = "person@example.com"
VALUES = {"client_id": "the-client-id"}
WITH_SECRET = {"client_id": "the-client-id", "client_secret": SECRET_CLIENT}


@dataclass
class Vendor:
    """The fake vendor behind every provider: who signs in, and what fails."""

    address: str = ADDRESS
    name: str = "Example Person"
    token_error: str | None = None
    calendars_error: tuple[int, str] | None = None
    id_token: str | None = None  # Google says who signed in here
    calendars: list[dict[str, Any]] = field(
        default_factory=lambda: [
            {"id": "cal-1", "name": "Work", "primary": True},
            {"id": "cal-2", "name": "Team"},
        ]
    )

    def _error(self, status: int, code: str) -> httpx2.Response:
        return httpx2.Response(status, json={"error": code, "error_description": SECRET_VENDOR})

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if path.endswith("/token"):
            if self.token_error is not None:
                return self._error(400, self.token_error)
            body = {
                "access_token": SECRET_ACCESS,
                "refresh_token": SECRET_REFRESH,
                "expires_in": 3600,
            }
            if self.id_token is not None:
                body["id_token"] = self.id_token
            return httpx2.Response(200, json=body)
        if path == "/v1.0/me":
            return httpx2.Response(200, json={"mail": self.address, "displayName": self.name})
        if path == "/me":
            return httpx2.Response(200, json={"address": self.address, "name": self.name})
        if path == "/calendars":
            if self.calendars_error is not None:
                return self._error(*self.calendars_error)
            return httpx2.Response(200, json={"value": self.calendars})
        return self._error(404, "not_found")


class World:
    """The fakes behind the account service, and the client over it."""

    client: TestClient
    services: Services
    backend: FakeBackend
    store: CalendarStore

    def __init__(self) -> None:
        self.vendor = Vendor()
        self.listeners: list[FakeListener] = []
        self.workers: list[Callable[[], None]] = []
        self.ran: set[int] = set()
        self.listener_class: type[FakeListener] = FakeListener
        self.synced: list[str | None] = []
        self.responses: list[httpx2.Response] = []
        self.builtins = fake_builtins()

    accounts: CalendarAccountService

    def build(self, services: Services) -> CalendarAccountService:
        secrets = VaultAccountSecrets(services.vault)
        self.store = CalendarStore(services.db)

        def make_provider(vendor: VendorDeclaration) -> CalendarProvider:
            client = httpx2.Client(transport=httpx2.MockTransport(self.vendor))
            real = {MICROSOFT.id: MicrosoftCalendar, GOOGLE.id: GoogleCalendar}
            cls = real.get(vendor.id, FakeCalendarProvider)
            return cls(
                client, secrets, lambda: NOW, sleep=lambda _s: None, builtins=services.builtins
            )

        def listener(timeout_s: float) -> FakeListener:
            made = self.listener_class(timeout_s)
            self.listeners.append(made)
            return made

        self.accounts = CalendarAccountService(
            services.registry,
            self.store,
            secrets,
            services.vault,
            services.url_opener,
            make_provider,
            services.notifier,
            lambda: NOW,
            self.synced.append,
            listener_factory=listener,
            start_worker=self.workers.append,
            builtins=services.builtins,
        )
        return self.accounts

    @property
    def opener(self) -> FakeUrlOpener:
        return cast(FakeUrlOpener, self.services.url_opener)

    def run(self, index: int | None = None) -> None:
        """Run the sign-in workers that have not run (only the `index`-th, if given)."""
        for at, work in enumerate(self.workers):
            if at not in self.ran and index in (None, at):
                self.ran.add(at)
                work()

    def start(self, values: dict[str, str] = VALUES, vendor_id: str = FAKE) -> dict[str, Any]:
        """A sign-in with the user's own registration."""
        return self.post_start(
            {"vendor_id": vendor_id, "values": values, "use_own_registration": True}
        )

    def post_start(self, body: dict[str, Any]) -> dict[str, Any]:
        response = self.client.post("/calendar/sign-ins", json=body)
        assert response.status_code == 200, response.text
        return response.json()

    def connect_builtin(self) -> str:
        started = self.post_start({"vendor_id": MICROSOFT.id, "use_own_registration": False})
        status = self.finish(started)
        assert status["state"] == "done", status
        return status["account_id"]

    def finish(self, started: dict[str, Any], listener: int = -1) -> dict[str, Any]:
        """The browser comes back with a code; the worker runs. Returns the sign-in status."""
        state = parse_qs(urlsplit(started["url"]).query)["state"][0]
        assert self.listeners[listener].callback(state, code=SECRET_CODE)
        self.run(len(self.listeners) + listener if listener < 0 else listener)
        response = self.client.get(f"/calendar/sign-ins/{started['id']}")
        assert response.status_code == 200, response.text
        return response.json()

    def connect(self, values: dict[str, str] = WITH_SECRET, address: str = ADDRESS) -> str:
        self.vendor.address = address
        status = self.finish(self.start(values))
        assert status["state"] == "done", status
        return status["account_id"]


@pytest.fixture
def w(client_with: ClientWith, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> Iterator[World]:
    caplog.set_level(logging.DEBUG)
    world = World()
    vendors = [fake_calendar_declaration(), MICROSOFT, GOOGLE, fake_vendor()]
    world.client, world.services = client_with(
        tmp_path, vendors=vendors, calendar=world.build, builtins=world.builtins
    )
    world.backend = world.services.vault._backend  # pyright: ignore
    world.client.event_hooks["response"] = [world.responses.append]
    yield world
    for response in world.responses:
        response.read()
        assert not any(secret in response.text for secret in SECRETS), response.text
    # In teardown `caplog.records` holds only teardown's records: read the test's own.
    records = [*caplog.get_records("setup"), *caplog.get_records("call")]
    shown = [
        record.getMessage()
        for record in records
        if record.levelno >= logging.INFO and record.name.startswith("scribe")
    ]
    for message in shown:
        assert not any(secret in message for secret in (*SECRETS, ADDRESS, "https://")), message


def account_ids(w: World) -> list[str]:
    response = w.client.get("/calendar/accounts")
    assert response.status_code == 200
    return [a["id"] for a in response.json()["accounts"]]


# --- Authorization and shape. ---


ROUTERS = (calendar.router, calendar.settings_router)


def _calls() -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []
    for router in ROUTERS:
        for route in router.routes:
            assert isinstance(route, APIRoute)
            path = route.path.replace("{account_id}", "a" * 32).replace("{sign_in_id}", "s")
            calls.extend((method, path) for method in route.methods or ())
    return calls


def test_the_token_check_covers_the_reminder_settings_routes() -> None:
    assert {("GET", "/settings/reminders"), ("PUT", "/settings/reminders")} <= set(_calls())


@pytest.mark.parametrize(("method", "path"), _calls())
def test_every_route_needs_the_token(w: World, method: str, path: str) -> None:
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": f"Basic {TOKEN}"}):
        response = w.client.request(  # pyright: ignore
            method, path, headers={"Authorization": "", **headers}, json={}
        )
        assert response.status_code == 401
        assert response.json() == {"detail": "unauthorized"}
    assert w.opener.urls == [] and w.listeners == []


def test_routes_run_in_threads_and_answer_coded_errors() -> None:
    # The credential store can wait for the user; the vendor can be slow.
    routes = [r for router in ROUTERS for r in router.routes if isinstance(r, APIRoute)]
    assert len(routes) == 20
    assert not any(iscoroutinefunction(route.endpoint) for route in routes)
    assert all(isinstance(route, CodedRoute) for route in routes)


def _enums(schema: object) -> list[object]:
    """Every `enum` anywhere inside a schema."""
    if isinstance(schema, dict):
        items = cast(dict[str, object], schema)
        found = [items["enum"]] if "enum" in items else []
        return found + [e for value in items.values() for e in _enums(value)]
    if isinstance(schema, list):
        return [e for value in cast(list[object], schema) for e in _enums(value)]
    return []


def test_an_error_code_is_an_open_string_in_the_schema(w: World) -> None:
    app = cast(FastAPI, w.client.app)
    schemas: dict[str, Any] = app.openapi()["components"]["schemas"]
    code = schemas["ApiError"]["properties"]["code"]
    assert code["type"] == "string"
    assert "does not know" in code["description"]
    with_code = [name for name, s in schemas.items() if "code" in s.get("properties", {})]
    assert {"ApiError", "SignInStatusInfo"} <= set(with_code)
    for name in with_code:
        assert _enums(schemas[name]["properties"]["code"]) == [], name


def test_body_validation_failures_keep_their_own_shape_in_the_schema(w: World) -> None:
    paths: dict[str, Any] = cast(FastAPI, w.client.app).openapi()["paths"]
    choice = paths["/calendar/accounts/{account_id}/calendars"]["put"]["responses"]["422"]
    assert choice["content"]["application/json"]["schema"]["$ref"].endswith("/HTTPValidationError")


def test_a_422_that_can_be_coded_says_both_shapes_in_the_schema(w: World) -> None:
    paths: dict[str, Any] = cast(FastAPI, w.client.app).openapi()["paths"]
    for path, method in (
        ("/calendar/sign-ins", "post"),
        ("/calendar/accounts/{account_id}/reconnect", "post"),
    ):
        schema = paths[path][method]["responses"]["422"]["content"]["application/json"]["schema"]
        refs = sorted(option["$ref"].rsplit("/", 1)[-1] for option in schema["anyOf"])
        assert refs == ["ApiError", "HTTPValidationError"], path
    components: dict[str, Any] = cast(FastAPI, w.client.app).openapi()["components"]["schemas"]
    assert set(components["HTTPValidationError"]["properties"]) == {"detail"}


def test_without_the_account_service_the_routes_answer_services_unavailable(
    client_with: ClientWith, tmp_path: Path
) -> None:
    client, _ = client_with(tmp_path)
    for method, path in (
        ("get", "/calendar/accounts"),
        ("post", "/calendar/accounts/x/reconnect"),
        ("get", "/calendar/sign-ins/x"),
    ):
        response = client.request(method, path)  # pyright: ignore
        assert response.status_code == 503
        assert response.json()["code"] == "services_unavailable"
    assert client.get("/calendar/vendors").status_code == 200


# --- Vendors. ---


def test_calendar_vendors_list_their_registration(w: World) -> None:
    response = w.client.get("/calendar/vendors")
    assert response.status_code == 200
    vendors = response.json()["vendors"]
    assert [v["id"] for v in vendors] == [FAKE, "microsoft", "google"]
    fake = vendors[0]
    assert fake == {
        "id": FAKE,
        "name": "Fake calendar",
        "capabilities": list(fake_calendar_declaration().capabilities),
        "registration": [
            {"id": "client_id", "label": "Client ID", "secret": False, "required": True},
            {"id": "client_secret", "label": "Client secret", "secret": True, "required": False},
        ],
        "builtin_registration": False,
        "builtin_warns_unverified": False,
    }
    assert [f["id"] for f in vendors[1]["registration"]] == ["client_id", "authority"]


def _providers(w: World) -> dict[str, dict[str, Any]]:
    response = w.client.get("/providers")
    assert response.status_code == 200
    return {v["id"]: v for kind in response.json()["kinds"] for v in kind["vendors"]}


def test_an_account_being_removed_does_not_make_its_vendor_configured(w: World) -> None:
    account_id = w.connect()
    w.store.set_removing(account_id)
    assert _providers(w)[FAKE]["configured"] is False


def test_the_providers_listing_tells_sign_in_vendors_from_key_vendors(w: World) -> None:
    listed = _providers(w)
    fake = listed[FAKE]
    assert fake["auth"] == "sign_in"
    assert fake["fields"] == []
    assert [f["id"] for f in fake["registration"]] == ["client_id", "client_secret"]
    assert fake["configured"] is False
    assert listed["fake-llm"]["auth"] == "fields"
    assert listed["fake-llm"]["registration"] == []
    kinds = {k["kind"] for k in w.client.get("/providers").json()["kinds"]}
    assert ProviderKind.CALENDAR in kinds

    w.connect()
    assert _providers(w)[FAKE]["configured"] is True
    assert _providers(w)["microsoft"]["configured"] is False


@pytest.mark.parametrize(
    ("method", "path"),
    [("put", "credentials"), ("delete", "credentials"), ("post", "test")],
)
def test_key_operations_on_a_sign_in_vendor_are_unknown_vendor(
    w: World, method: str, path: str
) -> None:
    kwargs = {"json": {"values": WITH_SECRET}} if method == "put" else {}
    response = w.client.request(method, f"/providers/{FAKE}/{path}", **kwargs)  # pyright: ignore
    assert response.status_code == 404
    assert response.json()["code"] == "unknown-vendor"
    assert not w.backend.items


# --- Sign-in. ---


def test_a_sign_in_opens_the_browser_and_connects_an_account(w: World) -> None:
    started = w.start(WITH_SECRET)
    assert set(started) == {"id", "url", "opened"}
    assert started["opened"] is True
    assert w.opener.urls == [started["url"]]
    assert started["url"].startswith("https://fake.test/authorize?")

    waiting = w.client.get(f"/calendar/sign-ins/{started['id']}").json()
    assert waiting == {"state": "waiting", "code": None, "detail": None, "account_id": None}

    status = w.finish(started)

    assert status["state"] == "done" and status["code"] is None and status["detail"] is None
    assert account_ids(w) == [status["account_id"]]
    assert w.synced == [status["account_id"]]
    assert w.services.vault.read(f"calendar/{status['account_id']}/client_secret") == SECRET_CLIENT


def test_an_account_is_listed_with_its_state_and_a_masked_client_secret(w: World) -> None:
    account_id = w.connect()
    w.store.set_last_sync(account_id, NOW)

    (account,) = w.client.get("/calendar/accounts").json()["accounts"]

    assert account == {
        "id": account_id,
        "vendor_id": FAKE,
        "address": ADDRESS,
        "display_name": "Example Person",
        "state": "working",
        "state_text": STATE_TEXT[AccountState.WORKING],
        "last_sync_at": "2026-12-18T09:00:00Z",
        "removing": False,
        "calendars_unreachable": False,
        "missing_calendars": [],
        "registration_source": "own",
        "registration": {
            "client_id": "the-client-id",
            "authority": None,
            "client_secret": "••••" + SECRET_CLIENT[-4:],
        },
    }


def test_an_account_without_a_client_secret_shows_none(w: World) -> None:
    w.connect(VALUES)
    (account,) = w.client.get("/calendar/accounts").json()["accounts"]
    assert account["registration"]["client_secret"] is None


def test_a_client_secret_that_cannot_be_read_just_now_shows_none(w: World) -> None:
    w.connect()
    w.backend.error = StoreLocked("The keyring is locked.")
    (account,) = w.client.get("/calendar/accounts").json()["accounts"]
    assert account["registration"]["client_secret"] is None


def test_no_accounts(w: World) -> None:
    assert w.client.get("/calendar/accounts").json() == {"accounts": []}


def test_a_browser_that_does_not_open_still_gives_the_address(w: World) -> None:
    w.opener.error = OSError("no browser")
    started = w.start()
    assert started["opened"] is False
    assert started["url"].startswith("https://fake.test/authorize?")
    assert w.finish(started)["state"] == "done"


def test_a_missing_registration_value_is_named_and_nothing_starts(w: World) -> None:
    response = w.client.post(
        "/calendar/sign-ins",
        json={"vendor_id": FAKE, "values": {"client_id": " "}, "use_own_registration": True},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "missing_registration"
    assert response.json()["missing"] == ["client_id"]
    assert w.listeners == [] and w.opener.urls == []


def test_a_registration_value_the_vendor_refuses(w: World) -> None:
    response = w.client.post(
        "/calendar/sign-ins",
        json={
            "vendor_id": "microsoft",
            "values": {"client_id": "the-client-id", "authority": "evil/../" + SECRET_CLIENT},
            "use_own_registration": True,
        },
    )
    assert response.status_code == 422
    assert response.json() == {
        "code": "invalid_registration",
        "detail": "The authority is not valid.",
        "missing": [],
    }
    assert w.listeners == [] and w.opener.urls == []


@pytest.mark.parametrize("vendor_id", ["nobody", "fake-llm"])
def test_a_sign_in_with_an_unknown_or_key_vendor(w: World, vendor_id: str) -> None:
    response = w.client.post(
        "/calendar/sign-ins",
        json={"vendor_id": vendor_id, "values": WITH_SECRET, "use_own_registration": True},
    )
    assert response.status_code == 404
    assert response.json()["code"] == "unknown_vendor"


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"vendor_id": FAKE, "values": {SECRET_CLIENT: 1}}, id="key-of-a-bad-value"),
        pytest.param({"vendor_id": FAKE, "values": {"client_id": [SECRET_CLIENT]}}, id="list"),
        pytest.param({"vendor_id": FAKE, "values": SECRET_CLIENT}, id="not-a-mapping"),
        pytest.param({"values": VALUES}, id="no-vendor"),
    ],
)
def test_a_malformed_sign_in_repeats_nothing(w: World, body: object) -> None:
    response = w.client.post("/calendar/sign-ins", json=body)
    assert response.status_code == 422
    assert SECRET_CLIENT not in response.text
    assert w.listeners == []


@pytest.mark.parametrize(
    "values",
    [
        pytest.param({"client_id": "c" * 2049}, id="too-long"),
        pytest.param({"client_id": "c", **{f"k{i}": "v" for i in range(16)}}, id="too-many"),
        pytest.param({"client_id": "abc\ndef"}, id="newline"),
        pytest.param({"client_id": "abc\x00def"}, id="control"),
        pytest.param({"client_id": "abc\u202edef"}, id="bidi-override"),
        pytest.param({"client_id": "abc\u200bdef"}, id="zero-width"),
        pytest.param({"client_id": "c", "client_secret": SECRET_CLIENT + "\u2066"}, id="isolate"),
    ],
)
def test_registration_values_out_of_bounds_are_invalid_registration(
    w: World, values: dict[str, str]
) -> None:
    response = w.client.post(
        "/calendar/sign-ins",
        json={"vendor_id": FAKE, "values": values, "use_own_registration": True},
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "invalid_registration" and body["missing"] == []
    assert "abc" not in body["detail"] and "ccc" not in body["detail"]
    assert w.listeners == [] and w.opener.urls == [] and not w.backend.items


def test_undeclared_registration_values_are_dropped(w: World) -> None:
    extra = "SECRET-client-secret-undeclared"
    started = w.start({**VALUES, "tenant_hint": extra})
    assert extra not in started["url"]
    assert w.finish(started)["state"] == "done"
    assert not any(extra in value for value in w.backend.items.values())


class _Unstartable(FakeListener):
    def start(self) -> str:
        raise OSError(98, "SECRET-errno-address-in-use")


def _assert_sign_in_unavailable(w: World, response: httpx2.Response) -> None:
    assert response.status_code == 503
    assert response.json() == {
        "code": "sign_in_unavailable",
        "detail": "Sign-in could not be started. Try again.",
        "missing": [],
    }
    assert "SECRET-errno" not in response.text
    assert w.opener.urls == [] and w.workers == [] and account_ids(w) == []
    assert all(listener.closed for listener in w.listeners)


def test_a_loopback_address_that_cannot_be_opened(w: World) -> None:
    w.listener_class = _Unstartable
    response = w.client.post(
        "/calendar/sign-ins",
        json={"vendor_id": FAKE, "values": VALUES, "use_own_registration": True},
    )
    _assert_sign_in_unavailable(w, response)
    assert len(w.listeners) == 1


def test_a_reconnect_whose_loopback_address_cannot_be_opened(w: World) -> None:
    account_id = w.connect()
    w.listener_class = _Unstartable
    response = w.client.post(f"/calendar/accounts/{account_id}/reconnect")
    assert response.status_code == 503
    assert response.json()["code"] == "sign_in_unavailable"
    assert account_ids(w) == [account_id]


def test_a_vendor_address_that_cannot_be_built(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_state(*_args: object) -> str:
        return "https://fake.test/authorize"

    monkeypatch.setattr(FakeCalendarProvider, "_authorize_url", no_state)
    response = w.client.post(
        "/calendar/sign-ins",
        json={"vendor_id": FAKE, "values": VALUES, "use_own_registration": True},
    )
    _assert_sign_in_unavailable(w, response)
    assert w.listeners == []


def test_a_sign_in_without_a_credential_store(w: World) -> None:
    w.backend.unavailable = "No credential store is available."
    response = w.client.post(
        "/calendar/sign-ins",
        json={"vendor_id": FAKE, "values": VALUES, "use_own_registration": True},
    )
    assert response.status_code == 503
    assert response.json() == {
        "code": "store_unavailable",
        "detail": "No credential store is available.",
        "missing": [],
    }
    assert w.listeners == []


def test_a_sign_in_while_data_is_replaced(w: World) -> None:
    service = w.services.calendar_accounts
    assert service is not None
    with service.paused():
        response = w.client.post(
            "/calendar/sign-ins",
            json={"vendor_id": FAKE, "values": VALUES, "use_own_registration": True},
        )
    assert response.status_code == 409
    assert response.json()["code"] == "data_busy"


def test_a_cancelled_sign_in(w: World) -> None:
    started = w.start()
    response = w.client.delete(f"/calendar/sign-ins/{started['id']}")
    assert response.status_code == 204
    w.run()
    status = w.client.get(f"/calendar/sign-ins/{started['id']}").json()
    assert status["state"] == "cancelled" and status["code"] == "sign_in_cancelled"
    assert status["detail"] and status["account_id"] is None
    assert w.listeners[-1].closed
    assert account_ids(w) == []


def test_a_timed_out_sign_in(w: World) -> None:
    started = w.start()
    w.listeners[-1].end("timeout")
    w.run()
    status = w.client.get(f"/calendar/sign-ins/{started['id']}").json()
    assert (status["state"], status["code"]) == ("failed", "sign_in_timeout")
    assert "10 minutes" in status["detail"]


def test_consent_refused_in_the_browser_is_cancelled(w: World) -> None:
    started = w.start()
    state = parse_qs(urlsplit(started["url"]).query)["state"][0]
    assert w.listeners[-1].callback(state, error="access_denied")
    w.run()
    status = w.client.get(f"/calendar/sign-ins/{started['id']}").json()
    assert (status["state"], status["code"]) == ("cancelled", "sign_in_cancelled")


@pytest.mark.parametrize(
    ("subcode", "code", "state"),
    [
        ("AADSTS65001", "admin_approval_needed", AccountState.ADMIN_APPROVAL_NEEDED),
        ("AADSTS90094", "admin_approval_needed", AccountState.ADMIN_APPROVAL_NEEDED),
        ("AADSTS53003", "blocked_by_policy", AccountState.BLOCKED),
    ],
)
def test_a_coded_microsoft_redirect_error_reaches_the_status_as_its_state(
    w: World, subcode: str, code: str, state: AccountState
) -> None:
    started = w.start(
        {"client_id": "ms-client", "authority": "contoso.onmicrosoft.com"}, vendor_id="microsoft"
    )
    query = parse_qs(urlsplit(started["url"]).query)
    assert w.listeners[-1].callback(query["state"][0], error="access_denied", subcode=subcode)
    w.run()
    status = w.client.get(f"/calendar/sign-ins/{started['id']}").json()
    assert status == {
        "state": "failed",
        "code": code,
        "detail": STATE_TEXT[state],
        "account_id": None,
    }
    assert subcode not in json.dumps(status)


def test_a_builtin_sign_in_that_needs_an_administrator_shows_the_builtin_text(w: World) -> None:
    session = w.accounts.begin_sign_in(MICROSOFT.id, {}, use_own_registration=False)
    state = parse_qs(urlsplit(session.url).query)["state"][0]
    assert w.listeners[-1].callback(state, error="access_denied", subcode="AADSTS65001")
    w.run()
    status = w.client.get(f"/calendar/sign-ins/{session.id}").json()
    assert status == {
        "state": "failed",
        "code": "admin_approval_needed",
        "detail": state_text(AccountState.ADMIN_APPROVAL_NEEDED, "builtin"),
        "account_id": None,
    }
    assert '"Meet Scribe"' in status["detail"]
    assert "AADSTS" not in json.dumps(status)


@pytest.mark.parametrize(
    ("error", "code", "state"),
    [
        ("admin_consent", "admin_approval_needed", AccountState.ADMIN_APPROVAL_NEEDED),
        ("blocked", "blocked_by_policy", AccountState.BLOCKED),
        ("invalid_grant", "reconnect_needed", AccountState.NEEDS_RECONNECT),
    ],
)
def test_a_sign_in_the_vendor_refuses_shows_a_fixed_explanation(
    w: World, error: str, code: str, state: AccountState
) -> None:
    w.vendor.token_error = error
    status = w.finish(w.start())
    assert status == {
        "state": "failed",
        "code": code,
        "detail": STATE_TEXT[state],
        "account_id": None,
    }
    assert account_ids(w) == []


def test_a_sign_in_the_vendor_fails_otherwise(w: World) -> None:
    w.vendor.token_error = "invalid_client"
    status = w.finish(w.start())
    assert (status["state"], status["code"]) == ("failed", "sign_in_failed")
    assert status["detail"]


def test_a_failed_builtin_sign_in_offers_the_own_registration(w: World) -> None:
    session = w.accounts.begin_sign_in(MICROSOFT.id, {}, use_own_registration=False)
    state = parse_qs(urlsplit(session.url).query)["state"][0]
    assert w.listeners[-1].callback(state, error="server_error")
    w.run()
    status = w.client.get(f"/calendar/sign-ins/{session.id}").json()
    assert (status["state"], status["code"]) == ("failed", "sign_in_failed")
    assert status["detail"] == (
        "Could not sign in with Meet Scribe's registration. "
        "Try again, or use your own app registration."
    )


def test_a_sign_in_whose_secrets_cannot_be_stored(w: World) -> None:
    started = w.start(WITH_SECRET)
    w.backend.error = StoreLocked("The keyring is locked.")
    status = w.finish(started)
    assert (status["state"], status["code"]) == ("failed", "store_locked")
    w.backend.error = None
    assert account_ids(w) == []


def test_two_sign_ins_at_once_each_end_on_their_own(w: World) -> None:
    first = w.start()
    second = w.start()
    assert first["id"] != second["id"] and first["url"] != second["url"]
    w.vendor.address = "second@example.com"
    assert w.finish(second, listener=1)["state"] == "done"
    assert w.client.get(f"/calendar/sign-ins/{first['id']}").json()["state"] == "waiting"
    w.vendor.address = ADDRESS
    assert w.finish(first, listener=0)["state"] == "done"
    assert len(account_ids(w)) == 2


@pytest.mark.parametrize("method", ["get", "delete"])
def test_an_unknown_sign_in(w: World, method: str) -> None:
    response = w.client.request(method, "/calendar/sign-ins/nobody")  # pyright: ignore
    assert response.status_code == 404
    assert response.json()["code"] == "unknown_sign_in"


# --- Reconnect and remove. ---


def test_reconnect_signs_in_again_with_the_accounts_own_registration(w: World) -> None:
    account_id = w.connect()
    w.store.set_state(account_id, AccountState.NEEDS_RECONNECT, NOW)
    w.synced.clear()

    response = w.client.post(f"/calendar/accounts/{account_id}/reconnect")
    assert response.status_code == 200
    started = response.json()
    assert set(started) == {"id", "url", "opened"} and started["opened"] is True
    assert "client_id=the-client-id" in started["url"]

    status = w.finish(started)

    assert status["state"] == "done" and status["account_id"] == account_id
    (account,) = w.client.get("/calendar/accounts").json()["accounts"]
    assert account["state"] == "working"
    assert w.synced == [account_id]


def test_reconnect_as_another_address_changes_nothing(w: World) -> None:
    account_id = w.connect()
    w.vendor.address = "someone-else@example.com"
    started = w.client.post(f"/calendar/accounts/{account_id}/reconnect").json()
    status = w.finish(started)
    assert (status["state"], status["code"]) == ("failed", "different_account")
    assert "different account" in status["detail"]
    assert account_ids(w) == [account_id]


def test_reconnect_of_an_unknown_account(w: World) -> None:
    response = w.client.post(f"/calendar/accounts/{'f' * 32}/reconnect")
    assert response.status_code == 404
    assert response.json()["code"] == "unknown_account"


def test_remove_an_account_then_again(w: World) -> None:
    account_id = w.connect()
    response = w.client.delete(f"/calendar/accounts/{account_id}")
    assert response.status_code == 204
    assert account_ids(w) == []
    assert all(w.services.vault.read(name) is None for name in secret_names(account_id))
    again = w.client.delete(f"/calendar/accounts/{account_id}")
    assert again.status_code == 404
    assert again.json()["code"] == "unknown_account"
    assert w.client.delete(f"/calendar/accounts/{'f' * 32}").status_code == 404


def test_an_account_removed_while_it_reconnects_is_not_brought_back(w: World) -> None:
    account_id = w.connect()
    started = w.client.post(f"/calendar/accounts/{account_id}/reconnect").json()
    assert w.client.delete(f"/calendar/accounts/{account_id}").status_code == 204

    status = w.finish(started)

    assert (status["state"], status["code"]) == ("failed", "sign_in_failed")
    assert account_ids(w) == []
    assert not any(f"calendar/{account_id}" in key for key in w.backend.items)
    assert all(w.services.vault.read(name) is None for name in secret_names(account_id))


def test_a_removal_the_credential_store_refuses_keeps_the_account(w: World) -> None:
    account_id = w.connect()
    w.backend.error = StoreLocked("The keyring is locked.")
    response = w.client.delete(f"/calendar/accounts/{account_id}")
    assert response.status_code == 503
    assert response.json()["code"] == "store_locked"
    (account,) = w.client.get("/calendar/accounts").json()["accounts"]
    assert account["removing"] is True
    w.backend.error = None
    assert w.client.delete(f"/calendar/accounts/{account_id}").status_code == 204
    assert account_ids(w) == []


def test_unusable_data(w: World) -> None:
    technical = "SECRET-technical-reason-c0de"
    w.services.db.mark_damaged(technical)
    response = w.client.get("/calendar/accounts")
    assert response.status_code == 409
    assert response.json()["code"] == "data_unavailable"
    assert response.json()["detail"] == data_problem(w.services)
    assert technical not in response.text


# --- Calendars. ---


def test_calendars_are_listed_and_chosen(w: World) -> None:
    account_id = w.connect()
    url = f"/calendar/accounts/{account_id}/calendars"

    response = w.client.get(url)
    assert response.status_code == 200
    assert response.json() == {
        "calendars": [
            {"id": "cal-1", "name": "Work", "primary": True, "watched": True},
            {"id": "cal-2", "name": "Team", "primary": False, "watched": False},
        ]
    }
    w.synced.clear()

    assert w.client.put(url, json={"watched": ["cal-2", "unknown"]}).status_code == 204

    watched = [c["id"] for c in w.client.get(url).json()["calendars"] if c["watched"]]
    assert watched == ["cal-2"]
    assert w.synced == [account_id]


def test_calendars_when_the_vendor_cannot_be_reached_keep_the_choices(w: World) -> None:
    account_id = w.connect()
    url = f"/calendar/accounts/{account_id}/calendars"
    before = w.client.get(url).json()
    w.vendor.calendars_error = (503, "unavailable")

    assert w.client.get(url).json() == before
    (account,) = w.client.get("/calendar/accounts").json()["accounts"]
    assert account["calendars_unreachable"] is True


def test_calendars_when_the_vendor_refuses_access_show_the_state(w: World) -> None:
    account_id = w.connect()
    w.client.get(f"/calendar/accounts/{account_id}/calendars")
    w.vendor.calendars_error = (400, "invalid_grant")
    assert w.client.get(f"/calendar/accounts/{account_id}/calendars").status_code == 200
    (account,) = w.client.get("/calendar/accounts").json()["accounts"]
    assert account["state"] == "needsReconnect"


@pytest.mark.parametrize("method", ["get", "put"])
def test_calendars_of_an_unknown_account(w: World, method: str) -> None:
    body: dict[str, Any] | None = {"watched": []} if method == "put" else None
    response = w.client.request(method, f"/calendar/accounts/{'f' * 32}/calendars", json=body)
    assert response.status_code == 404
    assert response.json()["code"] == "unknown_account"


def test_a_malformed_calendar_choice(w: World) -> None:
    account_id = w.connect()
    url = f"/calendar/accounts/{account_id}/calendars"
    assert w.client.put(url, json={"watched": "cal-1"}).status_code == 422
    assert w.client.put(url, json={}).status_code == 422


# --- Setup guide. ---


def test_the_setup_guide_opens_the_fixed_address(w: World) -> None:
    response = w.client.post("/calendar/setup-guide/open")
    assert response.status_code == 204
    assert w.opener.urls == [SETUP_GUIDE_URL]
    assert SETUP_GUIDE_URL == (
        "https://github.com/srprasanna/meet-scribe/blob/main/docs/calendar-setup.md"
    )


@pytest.mark.parametrize(
    "body",
    [
        {"url": "https://evil.example/phish"},
        {"address": "https://evil.example/phish"},
        "https://evil.example/phish",
    ],
)
def test_the_setup_guide_ignores_an_address_in_the_body(w: World, body: object) -> None:
    response = w.client.post("/calendar/setup-guide/open", json=body)
    assert response.status_code == 204
    assert w.opener.urls == [SETUP_GUIDE_URL]


def test_the_setup_guide_ignores_an_address_in_the_query(w: World) -> None:
    response = w.client.post(
        "/calendar/setup-guide/open", params={"url": "https://evil.example/phish"}
    )
    assert response.status_code == 204
    assert w.opener.urls == [SETUP_GUIDE_URL]


@pytest.mark.parametrize("error", [OSError("no browser"), ValueError("refused")])
def test_the_setup_guide_answers_open_failed(w: World, error: Exception) -> None:
    w.opener.error = error
    response = w.client.post("/calendar/setup-guide/open")
    assert response.status_code == 503
    assert response.json() == {
        "code": "open_failed",
        "detail": "The browser could not be opened. Copy the address and open it by hand.",
        "missing": [],
    }


def test_the_setup_guide_needs_no_account_service(client_with: ClientWith, tmp_path: Path) -> None:
    client, services = client_with(tmp_path)
    assert client.post("/calendar/setup-guide/open").status_code == 204
    assert cast(FakeUrlOpener, services.url_opener).urls == [SETUP_GUIDE_URL]


# --- Errors the next routes reuse. ---


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (MeetingNotFound(), 404, "unknown_meeting"),
        (RuleNotFound(), 404, "unknown_rule"),
        (DataBeingReplaced(), 409, "data_busy"),
        (StoreLocked("The keyring is locked."), 503, "store_locked"),
    ],
)
def test_coded_routes_map_core_errors(w: World, error: Exception, status: int, code: str) -> None:
    router = APIRouter(route_class=CodedRoute)

    @router.get("/coded-probe")
    def probe() -> None:  # pyright: ignore[reportUnusedFunction]
        raise error

    cast(FastAPI, w.client.app).include_router(router)
    response = w.client.get("/coded-probe")
    assert response.status_code == status
    body = response.json()
    assert body["code"] == code and body["detail"] and body["missing"] == []


def test_an_unexpected_error_is_not_answered_with_its_text(w: World) -> None:
    router = APIRouter(route_class=CodedRoute)

    @router.get("/coded-crash")
    def crash() -> None:  # pyright: ignore[reportUnusedFunction]
        raise RuntimeError(SECRET_VENDOR)

    cast(FastAPI, w.client.app).include_router(router)
    client = TestClient(
        w.client.app,
        headers={"Authorization": f"Bearer {TOKEN}"},
        raise_server_exceptions=False,
    )
    response = client.get("/coded-crash")
    assert response.status_code == 500
    assert SECRET_VENDOR not in response.text


def test_a_full_shared_registration_is_explained(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    full = SignInStatus("failed", code="registration_full", source="builtin")
    monkeypatch.setattr(w.accounts, "sign_in_status", lambda _id: full)
    status = w.client.get("/calendar/sign-ins/any").json()
    assert (status["code"], status["detail"]) == (
        "registration_full",
        "Meet Scribe's shared Google registration is full. "
        "Use your own app registration to connect.",
    )


# --- The built-in registration. ---


def test_vendors_say_only_whether_builtin_is_available(w: World) -> None:
    listed = {v["id"]: v for v in w.client.get("/calendar/vendors").json()["vendors"]}
    flags = {
        key: (v["builtin_registration"], v["builtin_warns_unverified"]) for key, v in listed.items()
    }
    assert flags == {FAKE: (False, False), "microsoft": (True, False), "google": (True, True)}


def test_a_builtin_sign_in_connects_and_lists_its_source(w: World) -> None:
    account_id = w.connect_builtin()
    (account,) = w.client.get("/calendar/accounts").json()["accounts"]
    assert (account["id"], account["registration_source"]) == (account_id, "builtin")
    assert account["registration"] == {"client_id": "", "authority": None, "client_secret": None}


def test_builtin_is_the_default_for_a_request(w: World) -> None:
    started = w.post_start({"vendor_id": "microsoft"})
    assert parse_qs(urlsplit(started["url"]).query)["client_id"] == [FAKE_MS_CLIENT_ID]


def test_builtin_with_values_is_422_invalid_registration(w: World) -> None:
    response = w.client.post(
        "/calendar/sign-ins", json={"vendor_id": "microsoft", "values": VALUES}
    )
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_registration"
    assert VALUES["client_id"] not in response.text
    assert w.listeners == [] and w.opener.urls == []


def test_builtin_unavailable_is_409_on_connect_and_reconnect(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    account_id = w.connect_builtin()
    listeners = len(w.listeners)
    monkeypatch.setattr(w.builtins, "for_vendor", lambda _vendor_id: None)
    for response in (
        w.client.post("/calendar/sign-ins", json={"vendor_id": "microsoft"}),
        w.client.post(f"/calendar/accounts/{account_id}/reconnect"),
    ):
        assert response.status_code == 409
        assert response.json() == {
            "code": "builtin_registration_unavailable",
            "detail": (
                "This build has no built-in registration for Microsoft 365. "
                "Use your own app registration."
            ),
            "missing": [],
        }
    assert len(w.listeners) == listeners


def test_vendor_and_account_lists_hold_no_builtin_value(w: World) -> None:
    w.connect_builtin()
    for path in ("/calendar/vendors", "/calendar/accounts", "/providers"):
        response = w.client.get(path)
        assert response.status_code == 200
        assert not any(value in response.text for value in BUILTIN_VALUES), path


def test_the_sign_in_response_holds_no_builtin_secret(w: World) -> None:
    response = w.client.post("/calendar/sign-ins", json={"vendor_id": "google"})
    assert response.status_code == 200
    assert FAKE_GOOGLE_CLIENT_ID in response.json()["url"]
    assert FAKE_GOOGLE_SECRET not in response.text


@pytest.mark.parametrize(
    ("method", "path"),
    [("post", "/calendar/sign-ins"), ("post", "/calendar/accounts/x/reconnect")],
)
def test_the_new_paths_require_the_token(w: World, method: str, path: str) -> None:
    response = w.client.request(  # pyright: ignore
        method, path, headers={"Authorization": ""}, json={"vendor_id": "microsoft"}
    )
    assert response.status_code == 401
    assert w.listeners == []


def connect_builtin_google(w: World) -> str:
    claims = json.dumps({"email": ADDRESS, "name": "Example Person"}).encode()
    payload = base64.urlsafe_b64encode(claims).decode().rstrip("=")
    w.vendor.id_token = f"header.{payload}.signature"
    status = w.finish(w.post_start({"vendor_id": GOOGLE.id}))
    assert status["state"] == "done", status
    return status["account_id"]


@pytest.mark.parametrize(
    ("vendor_id", "error", "expected_code"),
    [
        ("microsoft", {"error": "invalid_grant", "error_codes": [65001]}, "admin_approval_needed"),
        (
            "google",
            {"error": "access_denied", "error_description": "The user cap has been reached."},
            "registration_full",
        ),
    ],
)
def test_a_builtin_sign_in_that_fails_at_the_code_exchange_has_the_builtin_text(
    w: World,
    monkeypatch: pytest.MonkeyPatch,
    vendor_id: str,
    error: dict[str, Any],
    expected_code: str,
) -> None:
    def refuse(_vendor: Vendor, _request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(400, json=error)

    monkeypatch.setattr(Vendor, "__call__", refuse)
    started = w.post_start({"vendor_id": vendor_id})

    status = w.finish(started)

    assert status["code"] == expected_code
    if expected_code == "admin_approval_needed":
        assert status["detail"] == state_text(AccountState.ADMIN_APPROVAL_NEEDED, "builtin")
    else:
        assert "shared Google registration is full" in status["detail"]


def test_a_builtin_google_account_is_listed_without_any_builtin_value(w: World) -> None:
    account_id = connect_builtin_google(w)
    (account,) = w.client.get("/calendar/accounts").json()["accounts"]
    assert (account["id"], account["vendor_id"]) == (account_id, "google")
    assert account["registration"] == {"client_id": "", "authority": None, "client_secret": None}
    response = w.client.get("/calendar/accounts")
    assert not any(value in response.text for value in BUILTIN_VALUES)


def test_a_builtin_reconnect_response_holds_no_builtin_secret(w: World) -> None:
    account_id = connect_builtin_google(w)
    response = w.client.post(f"/calendar/accounts/{account_id}/reconnect")
    assert response.status_code == 200, response.text
    assert FAKE_GOOGLE_CLIENT_ID in response.json()["url"]
    assert FAKE_GOOGLE_SECRET not in response.text


# Each would start a sign-in if it were read as the boolean it resembles.
@pytest.mark.parametrize(("value", "values"), [("true", VALUES), (1, VALUES), ("no", {})])
def test_use_own_registration_must_be_a_boolean(
    w: World, value: object, values: dict[str, str]
) -> None:
    response = w.client.post(
        "/calendar/sign-ins",
        json={"vendor_id": "microsoft", "values": values, "use_own_registration": value},
    )
    assert response.status_code == 422
    assert w.listeners == []
