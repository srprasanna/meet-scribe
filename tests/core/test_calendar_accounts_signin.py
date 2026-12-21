"""Connecting a calendar account: begin, the worker, status, cancel (design D4).

Workers run inline when the test calls `run()`, except where a test says otherwise. The
listener is a fake unless a test uses the real loopback listener on 127.0.0.1.
"""

import http.client
import logging
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest

from scribe.core.builtin_registrations import BuiltinRegistrations
from scribe.core.calendar_accounts import (
    FINISHED_TTL,
    MAX_FINISHED,
    MAX_WAITING,
    SECRET_MASK,
    CalendarAccountService,
    SignInSession,
    SignInStatus,
    SignInUnavailable,
    UnknownAccount,
    UnknownSignIn,
    mask_client_secret,
)
from scribe.core.calendar_states import STATE_TEXT
from scribe.core.calendar_types import AccountState, StoredTokens
from scribe.core.ports import ChangeArea, StoreLocked
from scribe.core.providers import MissingFields
from scribe.core.registry import (
    BuiltinRegistrationUnavailable,
    InvalidRegistration,
    ProviderRegistry,
    UnknownVendor,
    VendorDeclaration,
)
from scribe.logs.redact import Redactor
from scribe.providers._common.loopback import LoopbackListener, LoopbackResult, Outcome
from scribe.providers.calendar.base import CalendarProvider
from scribe.providers.calendar.google import GOOGLE, GoogleCalendar
from scribe.providers.calendar.microsoft import MICROSOFT, MicrosoftCalendar
from scribe.secrets.account_secrets import VaultAccountSecrets, secret_names
from scribe.secrets.vault import KeyringVault
from scribe.storage.calendar import CalendarStore
from scribe.storage.database import Database
from tests.fakes.builtins import FAKE_MS_CLIENT_ID, fake_builtins
from tests.fakes.calendar_vendor import (
    FAKE_VENDOR_TEXT,
    FakeCalendarProvider,
    fake_calendar_declaration,
)
from tests.fakes.credentials import FakeBackend
from tests.fakes.openers import FakeUrlOpener
from tests.storage.helpers import opened

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
FAKE = "fake-calendar"
TWO = "fake-two"
VALUES = {"client_id": "the-client-id"}
WITH_SECRET = {"client_id": "the-client-id", "client_secret": "the-client-secret-value"}
ACCESS = "access-token-value"
REFRESH = "refresh-token-value"


# --- Fakes. ---


class FakeListener:
    """A `RedirectListener` the test answers by hand. Ignores a callback with the wrong state."""

    def __init__(self, timeout_s: float) -> None:
        self.timeout_s = timeout_s
        self.started = False
        self.closed = False
        self.expected: str | None = None
        self.result: LoopbackResult | None = None
        self._done = threading.Event()

    def start(self) -> str:
        self.started = True
        return "http://127.0.0.1:5555/"

    def expect_state(self, state: str) -> None:
        self.expected = state

    def callback(
        self,
        state: str,
        code: str | None = None,
        error: str | None = None,
        subcode: str | None = None,
        *,
        denied: bool = False,
        description: str | None = None,
    ) -> bool:
        """What a browser request would deliver; False if it was refused. `denied` ends the
        wait as a redirect whose error was not a plain code (the listener drops it)."""
        if self.result is not None or state != self.expected:
            return False
        if error is not None or denied:
            self.result = LoopbackResult(None, error, "denied", subcode, description)
        elif code:
            self.result = LoopbackResult(code, None, "code")
        else:
            return False
        self._done.set()
        return True

    def end(self, outcome: Outcome) -> None:
        if self.result is None:
            self.result = LoopbackResult(None, None, outcome)
        self._done.set()

    def wait(self) -> LoopbackResult:
        self._done.wait(5)
        self.closed = True
        return self.result or LoopbackResult(None, None, "timeout")

    def cancel(self) -> None:
        self.end("cancelled")

    def close(self) -> None:
        self.closed = True
        self.end("cancelled")


@dataclass
class Vendor:
    """What the fake vendor answers: the address that signs in, or an error."""

    address: str = "person@example.com"
    name: str = "Example Person"
    error: tuple[int, str] | None = None
    refresh: str | None = REFRESH
    requests: list[httpx2.Request] = field(default_factory=lambda: [])

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.error is not None:
            status, code = self.error
            return httpx2.Response(
                status, json={"error": code, "error_description": FAKE_VENDOR_TEXT}
            )
        if request.url.path == "/token":
            body: dict[str, Any] = {"access_token": ACCESS, "expires_in": 3600}
            if self.refresh:
                body["refresh_token"] = self.refresh
            return httpx2.Response(200, json=body)
        if request.url.path == "/me":
            return httpx2.Response(200, json={"address": self.address, "name": self.name})
        return httpx2.Response(404, json={"error": "not_found"})


class Notifier:
    def __init__(self, error: Exception | None = None) -> None:
        self.areas: list[ChangeArea] = []
        self.error = error

    def notify(self, area: ChangeArea) -> None:
        self.areas.append(area)
        if self.error is not None:
            raise self.error


class LockedOn:
    """A vault whose `save` of names ending in `suffix` raises `StoreLocked`: `times` times,
    or always when `times` is None. No `suffix`: nothing fails.
    """

    def __init__(self, vault: KeyringVault, suffix: str | None, times: int | None = None) -> None:
        self._vault = vault
        self.suffix = suffix
        self.times = times

    def __getattr__(self, name: str) -> Any:
        return getattr(self._vault, name)

    def save(self, name: str, secret: str) -> None:
        if self.suffix is not None and name.endswith(self.suffix) and self.times != 0:
            if self.times is not None:
                self.times -= 1
            raise StoreLocked("The keyring is locked.")
        self._vault.save(name, secret)


class Harness:
    def __init__(
        self,
        db: Database,
        *,
        vault: Any = None,
        builtins: BuiltinRegistrations | None = None,
    ) -> None:
        self.builtins = builtins or fake_builtins()
        self.backend = FakeBackend()
        self.base_vault = KeyringVault(self.backend, Redactor())
        self.vault = vault(self.base_vault) if vault else self.base_vault
        self.secrets = VaultAccountSecrets(self.vault)
        self.store = CalendarStore(db)
        self.opener = FakeUrlOpener()
        self.vendor = Vendor()
        self.notifier = Notifier()
        self.synced: list[str | None] = []
        self.listeners: list[FakeListener] = []
        self.workers: list[Callable[[], None]] = []
        self.now = NOW
        self.listener_factory: Callable[[float], Any] = self._fake_listener
        self.start_worker: Callable[[Callable[[], None]], None] | None = self.workers.append
        self.trigger_error: Exception | None = None

    def _fake_listener(self, timeout_s: float) -> FakeListener:
        listener = FakeListener(timeout_s)
        self.listeners.append(listener)
        return listener

    def make_provider(self, vendor: VendorDeclaration) -> CalendarProvider:
        client = httpx2.Client(transport=httpx2.MockTransport(self.vendor))
        cls = MicrosoftCalendar if vendor.id == MICROSOFT.id else FakeCalendarProvider
        return cls(
            client,
            self.secrets,
            lambda: self.now,
            sleep=lambda _s: None,
            builtins=self.builtins,
        )

    def trigger(self, account_id: str | None) -> None:
        self.synced.append(account_id)
        if self.trigger_error is not None:
            raise self.trigger_error

    def service(self) -> CalendarAccountService:
        registry = ProviderRegistry(
            [fake_calendar_declaration(), fake_calendar_declaration(id=TWO), MICROSOFT]
        )
        return CalendarAccountService(
            registry,
            self.store,
            self.secrets,
            self.vault,
            self.opener,
            self.make_provider,
            self.notifier,
            lambda: self.now,
            self.trigger,
            listener_factory=self.listener_factory,
            start_worker=self.start_worker,
            builtins=self.builtins,
        )

    def run(self) -> None:
        while self.workers:
            self.workers.pop(0)()


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = opened(tmp_path)
    yield database
    database.close()


@pytest.fixture
def h(db: Database) -> Harness:
    return Harness(db)


def state_of(url: str) -> str:
    return parse_qs(urlsplit(url).query)["state"][0]


def sign_in(
    h: Harness,
    service: CalendarAccountService,
    vendor_id: str = FAKE,
    values: Mapping[str, str] = VALUES,
) -> tuple[SignInSession, SignInStatus]:
    session = service.begin_sign_in(vendor_id, values)
    listener = h.listeners[-1]
    assert listener.callback(state_of(session.url), code="the-code")
    h.run()
    return session, service.sign_in_status(session.id)


def vault_is_empty(h: Harness) -> bool:
    """No secret is stored: only the vault's own (empty) index may be left."""
    return all(key.startswith("__index__") for key in h.backend.items)


# --- Success. ---


def test_success_creates_a_working_account_with_its_tokens_in_the_vault(h: Harness) -> None:
    service = h.service()
    session, status = sign_in(h, service)

    assert status.state == "done" and status.failure is None and status.code is None
    account = status.account
    assert account is not None
    assert account.state is AccountState.WORKING
    assert account.vendor_id == FAKE and account.address == "person@example.com"
    assert account.client_id == "the-client-id"
    assert len(account.id) == 32 and "person" not in account.id
    assert h.secrets.tokens(account.id) == StoredTokens(ACCESS, REFRESH, NOW + timedelta(hours=1))
    assert h.vault.read(f"calendar/{account.id}/refresh_token") == REFRESH
    assert h.store.list_accounts() == [account]
    assert h.opener.urls == [session.url] and session.opened
    assert h.notifier.areas == ["accounts"]
    assert h.synced == [account.id]
    assert h.listeners[-1].closed


def test_the_client_id_is_on_the_row_and_never_in_the_vault(h: Harness) -> None:
    _, status = sign_in(h, h.service())
    assert status.account is not None
    backend_values = h.backend.items.values()
    assert not any("the-client-id" in value for value in backend_values)
    assert h.secrets.client_secret(status.account.id) is None


def test_a_client_secret_is_only_in_the_vault_and_shown_masked(h: Harness, db: Database) -> None:
    service = h.service()
    _, status = sign_in(h, service, values=WITH_SECRET)
    account = status.account
    assert account is not None
    assert h.vault.read(f"calendar/{account.id}/client_secret") == "the-client-secret-value"
    masked = service.masked_registration(account.id)
    assert masked.client_id == "the-client-id" and masked.authority is None
    assert masked.client_secret == "••••alue"
    assert "the-client-secret-value" not in repr(masked)
    assert db.path is not None
    db_bytes = db.path.read_bytes()
    assert b"the-client-secret-value" not in db_bytes


@pytest.mark.parametrize(
    ("secret", "shown"),
    [
        ("123456789012", "••••9012"),
        ("12345678901", SECRET_MASK),
        ("12345678", SECRET_MASK),
        ("x", SECRET_MASK),
        ("GOCSPX-abcdefghijklmnop-wxyz", "••••wxyz"),
    ],
)
def test_a_client_secret_shows_its_last_four_only_when_long_enough(
    h: Harness, secret: str, shown: str
) -> None:
    service = h.service()
    _, status = sign_in(h, service, values={"client_id": "the-client-id", "client_secret": secret})
    assert status.account is not None
    assert service.masked_registration(status.account.id).client_secret == shown


@pytest.mark.parametrize(
    "secret",
    # Stored before values were bounded, or by another way in: an odd tail is never shown.
    ["0123456789ab\u202ecd", "0123456789abc\u200bd", "0123456789abc\x07d", "0123456789abc\nd"],
)
def test_mask_client_secret_hides_an_odd_tail(secret: str) -> None:
    assert mask_client_secret(secret) == SECRET_MASK


def test_mask_client_secret_shows_a_plain_tail_from_12() -> None:
    assert mask_client_secret("abcdefghijkl") == "••••ijkl"
    assert mask_client_secret("abcdefghijk") == SECRET_MASK


def test_masked_registration_without_a_secret_and_for_an_unknown_account(h: Harness) -> None:
    service = h.service()
    _, status = sign_in(h, service)
    assert status.account is not None
    assert service.masked_registration(status.account.id).client_secret is None
    with pytest.raises(UnknownAccount):
        service.masked_registration("f" * 32)


def test_masked_registrations_ask_a_locked_store_once(h: Harness) -> None:
    service = h.service()
    _, first = sign_in(h, service, values=WITH_SECRET)
    h.vendor.address = "second@example.com"
    _, second = sign_in(h, service, values=WITH_SECRET)
    assert first.account and second.account
    assert {k: v.client_secret for k, v in service.masked_registrations().items()} == {
        first.account.id: "••••alue",
        second.account.id: "••••alue",
    }
    reads: list[str] = []
    original = h.backend.get

    def locked(name: str) -> str | None:
        reads.append(name)
        raise StoreLocked("The keyring is locked.")

    h.backend.get = locked  # type: ignore[method-assign]
    masked = service.masked_registrations()
    h.backend.get = original  # type: ignore[method-assign]
    assert [m.client_secret for m in masked.values()] == [None, None]
    assert [m.client_id for m in masked.values()] == ["the-client-id", "the-client-id"]
    assert len(reads) == 1


def test_two_accounts_of_one_vendor(h: Harness) -> None:
    service = h.service()
    _, first = sign_in(h, service)
    h.vendor.address = "second@example.com"
    _, second = sign_in(h, service)
    assert first.account and second.account and first.account.id != second.account.id
    assert [a.address for a in h.store.list_accounts()] == [
        "person@example.com",
        "second@example.com",
    ]


def test_the_same_address_again_keeps_one_account_and_clears_its_state(h: Harness) -> None:
    service = h.service()
    _, first = sign_in(h, service, values=WITH_SECRET)
    assert first.account is not None
    h.store.set_state(first.account.id, AccountState.NEEDS_RECONNECT, NOW)
    h.vendor.address = "PERSON@example.com"
    h.vendor.refresh = "refresh-2"
    h.now = NOW + timedelta(minutes=5)

    _, again = sign_in(h, service, values={"client_id": "client-2"})

    assert again.state == "done" and again.account is not None
    assert again.account.id == first.account.id
    assert again.account.state is AccountState.WORKING
    assert again.account.client_id == "client-2"
    assert len(h.store.list_accounts()) == 1
    tokens = h.secrets.tokens(first.account.id)
    assert tokens is not None and tokens.refresh_token == "refresh-2"
    # The new registration has no secret: the old one is not left behind.
    assert h.secrets.client_secret(first.account.id) is None
    assert h.synced == [first.account.id, first.account.id]


def test_same_address_without_a_new_refresh_token_keeps_the_old_one(h: Harness) -> None:
    service = h.service()
    _, first = sign_in(h, service)
    assert first.account is not None
    h.vendor.refresh = None
    _, again = sign_in(h, service)
    assert again.state == "done"
    tokens = h.secrets.tokens(first.account.id)
    assert tokens is not None and tokens.refresh_token == REFRESH


def test_a_new_account_without_a_refresh_token_fails_and_keeps_nothing(h: Harness) -> None:
    h.vendor.refresh = None
    _, status = sign_in(h, h.service())
    assert status.state == "failed" and status.code == "sign_in_failed"
    assert h.store.list_accounts() == []
    assert vault_is_empty(h)


def test_values_are_trimmed_and_blank_optional_ones_dropped(h: Harness) -> None:
    _, status = sign_in(
        h, h.service(), values={"client_id": "  the-client-id ", "client_secret": " "}
    )
    assert status.account is not None and status.account.client_id == "the-client-id"
    assert h.secrets.client_secret(status.account.id) is None


# --- Refused before anything starts. ---


def test_unknown_vendor(h: Harness) -> None:
    with pytest.raises(UnknownVendor):
        h.service().begin_sign_in("nope", VALUES)
    assert h.listeners == [] and h.opener.urls == []


def test_missing_required_value_starts_nothing(h: Harness) -> None:
    with pytest.raises(MissingFields) as raised:
        h.service().begin_sign_in(FAKE, {"client_secret": "x"})
    assert raised.value.fields == ["client_id"]
    assert h.listeners == [] and h.opener.urls == [] and h.workers == []


def test_an_invalid_registration_is_refused_before_any_listener_or_vault_write(
    h: Harness,
) -> None:
    with pytest.raises(InvalidRegistration):
        h.service().begin_sign_in("microsoft", {"client_id": "c", "authority": "a/b"})
    assert h.listeners == [] and h.opener.urls == [] and h.workers == []
    assert vault_is_empty(h)
    assert h.vendor.requests == []


@pytest.mark.parametrize(
    "values",
    [
        pytest.param({"client_id": "c" * 2049}, id="too-long"),
        pytest.param({"client_id": "c", **{f"k{i}": "v" for i in range(16)}}, id="too-many"),
        pytest.param({"client_id": "c", "k" * 65: "v"}, id="key-too-long"),
        pytest.param({"client_id": "abc\ndef"}, id="newline"),
        pytest.param({"client_id": "abc\x00def"}, id="nul"),
        pytest.param({"client_id": "abc\u202edef"}, id="bidi-override"),
        pytest.param({"client_id": "abc\u200bdef"}, id="zero-width"),
        pytest.param({"client_id": "c", "client_secret": "s\u2028t"}, id="line-separator"),
    ],
)
def test_registration_values_out_of_bounds_are_refused_before_anything(
    h: Harness, values: dict[str, str]
) -> None:
    with pytest.raises(InvalidRegistration) as raised:
        h.service().begin_sign_in(FAKE, values)
    assert "c" * 20 not in str(raised.value) and "def" not in str(raised.value)
    assert h.listeners == [] and h.opener.urls == [] and h.workers == []
    assert vault_is_empty(h)


def test_registration_values_within_bounds_and_a_trailing_newline_pass(h: Harness) -> None:
    values = {"client_id": "c" * 2048 + "\n", **{f"k{i}": "v" for i in range(15)}}
    h.service().begin_sign_in(FAKE, values)
    assert len(h.listeners) == 1


def test_a_listener_that_cannot_start_leaves_nothing_behind(
    h: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    class Unstartable(FakeListener):
        def start(self) -> str:
            raise OSError(98, "SECRET-errno-text")

    made: list[Unstartable] = []

    def factory(timeout_s: float) -> Unstartable:
        made.append(Unstartable(timeout_s))
        return made[-1]

    h.listener_factory = factory
    service = h.service()
    with pytest.raises(SignInUnavailable) as raised:
        service.begin_sign_in(FAKE, VALUES)
    assert str(raised.value) == "Sign-in could not be started. Try again."
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    assert made[0].closed
    assert service._sessions == {}  # pyright: ignore[reportPrivateUsage]
    assert h.opener.urls == [] and h.workers == []
    assert "SECRET-errno-text" not in caplog.text


def test_a_vendor_address_without_what_it_needs_is_sign_in_unavailable(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_state(*_args: object) -> str:
        return "https://fake.test/authorize"

    monkeypatch.setattr(FakeCalendarProvider, "_authorize_url", no_state)
    service = h.service()
    with pytest.raises(SignInUnavailable):
        service.begin_sign_in(FAKE, VALUES)
    assert h.listeners == [] and h.opener.urls == [] and h.workers == []


def test_an_unusable_credential_store_is_refused_before_the_browser_opens(h: Harness) -> None:
    h.backend.unavailable = "No keyring"
    from scribe.core.ports import StoreUnavailable

    with pytest.raises(StoreUnavailable):
        h.service().begin_sign_in(FAKE, VALUES)
    assert h.listeners == [] and h.opener.urls == []


def test_the_microsoft_url_uses_the_registration(h: Harness) -> None:
    session = h.service().begin_sign_in(
        "microsoft", {"client_id": "ms-client", "authority": "contoso.onmicrosoft.com"}
    )
    parts = urlsplit(session.url)
    assert parts.path.startswith("/contoso.onmicrosoft.com/")
    assert parse_qs(parts.query)["client_id"] == ["ms-client"]
    assert parse_qs(parts.query)["redirect_uri"] == ["http://127.0.0.1:5555/"]
    h.service().close()


# --- The browser. ---


@pytest.mark.parametrize("error", [OSError("no browser"), ValueError("refused")])
def test_an_opener_failure_still_returns_the_url_and_keeps_waiting(
    h: Harness, error: Exception
) -> None:
    h.opener.error = error
    service = h.service()
    session = service.begin_sign_in(FAKE, VALUES)
    assert not session.opened and session.url.startswith("https://fake.test/authorize?")
    assert service.sign_in_status(session.id).state == "waiting"
    assert h.listeners[-1].callback(state_of(session.url), code="c")
    h.run()
    assert service.sign_in_status(session.id).state == "done"


def test_the_listener_gets_the_state_in_the_url_and_a_ten_minute_deadline(h: Harness) -> None:
    session = h.service().begin_sign_in(FAKE, VALUES)
    listener = h.listeners[-1]
    assert listener.started and listener.expected == state_of(session.url)
    assert listener.timeout_s == 600
    query = parse_qs(urlsplit(session.url).query)
    assert query["redirect_uri"] == ["http://127.0.0.1:5555/"]


# --- Ends other than success. ---


def test_a_wrong_state_is_ignored_and_the_sign_in_keeps_waiting(h: Harness) -> None:
    service = h.service()
    session = service.begin_sign_in(FAKE, VALUES)
    listener = h.listeners[-1]
    assert not listener.callback("not-the-state", code="evil")
    assert not listener.callback("not-the-state", error="access_denied")
    assert service.sign_in_status(session.id).state == "waiting"
    assert listener.callback(state_of(session.url), code="good")
    h.run()
    assert service.sign_in_status(session.id).state == "done"


def test_user_denies_means_cancelled_and_no_account(h: Harness) -> None:
    service = h.service()
    session = service.begin_sign_in(FAKE, VALUES)
    assert h.listeners[-1].callback(state_of(session.url), error="access_denied")
    h.run()
    status = service.sign_in_status(session.id)
    assert status.state == "cancelled" and status.code == "sign_in_cancelled"
    assert status.account is None and h.store.list_accounts() == []
    assert h.vendor.requests == [] and h.notifier.areas == [] and h.synced == []


def test_a_builtin_sign_in_uses_the_holder_and_authority_common(h: Harness) -> None:
    session = h.service().begin_sign_in("microsoft", {}, use_own_registration=False)
    url = urlsplit(session.url)
    assert session.url.startswith("https://login.microsoftonline.com/common/")
    assert parse_qs(url.query)["client_id"] == [FAKE_MS_CLIENT_ID]


def test_blank_values_may_come_with_the_builtin(h: Harness) -> None:
    h.service().begin_sign_in("microsoft", {"client_id": "  "}, use_own_registration=False)
    assert len(h.opener.urls) == 1


def test_builtin_with_values_is_refused_and_nothing_is_opened(h: Harness) -> None:
    with pytest.raises(InvalidRegistration) as caught:
        h.service().begin_sign_in("microsoft", VALUES, use_own_registration=False)
    assert str(caught.value) == (
        "Values were sent with the built-in registration. "
        "Choose your own app registration to use them."
    )
    assert h.listeners == [] and h.opener.urls == [] and h.workers == []


def test_builtin_unavailable_starts_nothing(db: Database) -> None:
    h = Harness(db, builtins=fake_builtins({}))
    with pytest.raises(BuiltinRegistrationUnavailable):
        h.service().begin_sign_in("microsoft", {}, use_own_registration=False)
    assert h.listeners == [] and h.opener.urls == [] and h.workers == []


MS_VALUES = {"client_id": "ms-client", "authority": "contoso.onmicrosoft.com"}


@pytest.mark.parametrize(
    ("vendor_id", "error", "subcode", "state", "code", "failure"),
    [
        (
            "microsoft",
            "consent_required",
            "AADSTS65001",
            "failed",
            "admin_approval_needed",
            AccountState.ADMIN_APPROVAL_NEEDED,
        ),
        (
            "microsoft",
            "access_denied",
            "AADSTS90094",
            "failed",
            "admin_approval_needed",
            AccountState.ADMIN_APPROVAL_NEEDED,
        ),
        (
            "microsoft",
            "access_denied",
            "AADSTS53003",
            "failed",
            "blocked_by_policy",
            AccountState.BLOCKED,
        ),
        ("microsoft", "access_denied", None, "cancelled", "sign_in_cancelled", None),
        ("microsoft", "server_error", None, "failed", "sign_in_failed", None),
        ("microsoft", None, None, "failed", "sign_in_failed", None),
        ("microsoft", "invalid_request", "AADSTS50011", "failed", "sign_in_failed", None),
        # The core reads no vendor code: only Microsoft's hook knows what AADSTS means.
        (FAKE, "access_denied", "AADSTS65001", "cancelled", "sign_in_cancelled", None),
        (FAKE, "consent_required", "AADSTS65001", "failed", "sign_in_failed", None),
    ],
)
def test_a_redirect_error_ends_the_sign_in_as_its_vendor_classifies_it(
    h: Harness,
    vendor_id: str,
    error: str | None,
    subcode: str | None,
    state: str,
    code: str,
    failure: AccountState | None,
) -> None:
    service = h.service()
    session = service.begin_sign_in(vendor_id, MS_VALUES if vendor_id == "microsoft" else VALUES)
    listener = h.listeners[-1]
    assert listener.callback(state_of(session.url), error=error, subcode=subcode, denied=True)
    h.run()
    status = service.sign_in_status(session.id)
    assert (status.state, status.code, status.failure) == (state, code, failure)
    assert status.account is None and h.store.list_accounts() == []
    assert h.vendor.requests == [] and h.notifier.areas == [] and h.synced == []
    assert listener.closed


def test_timeout_means_failed_with_sign_in_timeout(h: Harness) -> None:
    service = h.service()
    session = service.begin_sign_in(FAKE, VALUES)
    h.listeners[-1].end("timeout")
    h.run()
    status = service.sign_in_status(session.id)
    assert status.state == "failed" and status.code == "sign_in_timeout"
    assert status.failure is None and h.store.list_accounts() == []
    assert h.listeners[-1].closed


def test_cancel_before_the_callback_closes_the_listener(h: Harness) -> None:
    service = h.service()
    session = service.begin_sign_in(FAKE, VALUES)
    service.cancel_sign_in(session.id)
    listener = h.listeners[-1]
    assert listener.closed
    assert service.sign_in_status(session.id).state == "cancelled"
    assert not listener.callback(state_of(session.url), code="late")
    h.run()
    assert service.sign_in_status(session.id).state == "cancelled"
    assert h.store.list_accounts() == [] and h.vendor.requests == []


def test_cancel_after_the_code_arrived_keeps_nothing(h: Harness) -> None:
    service = h.service()
    session = service.begin_sign_in(FAKE, VALUES)
    assert h.listeners[-1].callback(state_of(session.url), code="c")
    service.cancel_sign_in(session.id)
    h.run()
    assert service.sign_in_status(session.id).state == "cancelled"
    assert h.store.list_accounts() == []
    assert vault_is_empty(h)


def test_cancel_of_an_unknown_or_finished_sign_in(h: Harness) -> None:
    service = h.service()
    with pytest.raises(UnknownSignIn):
        service.cancel_sign_in("nope")
    session, _ = sign_in(h, service)
    service.cancel_sign_in(session.id)
    assert service.sign_in_status(session.id).state == "done"


@pytest.mark.parametrize(
    ("error", "failure", "code"),
    [
        ((403, "admin_consent"), AccountState.ADMIN_APPROVAL_NEEDED, "admin_approval_needed"),
        ((403, "blocked"), AccountState.BLOCKED, "blocked_by_policy"),
        ((400, "invalid_grant"), AccountState.NEEDS_RECONNECT, "reconnect_needed"),
        ((503, "unavailable"), AccountState.UNREACHABLE, "vendor_unreachable"),
        # Not about access or the network (a wrong client ID or secret, say): no account state.
        ((400, "boom"), None, "sign_in_failed"),
        ((429, "slow_down"), None, "sign_in_failed"),
        ((410, "gone"), None, "sign_in_failed"),
    ],
)
def test_vendor_problems_become_fixed_failure_states(
    h: Harness,
    caplog: pytest.LogCaptureFixture,
    error: tuple[int, str],
    failure: AccountState | None,
    code: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    h.vendor.error = error
    service = h.service()
    session, status = sign_in(h, service)
    assert status == SignInStatus("failed", None, failure, code)
    assert h.store.list_accounts() == []
    assert vault_is_empty(h)
    assert FAKE_VENDOR_TEXT not in repr(status)
    assert failure is None or FAKE_VENDOR_TEXT not in STATE_TEXT[failure]
    assert_clean_logs(caplog, session)


def test_admin_approval_text_names_the_permissions(h: Harness) -> None:
    h.vendor.error = (403, "admin_consent")
    _, status = sign_in(h, h.service())
    assert status.failure is not None
    for permission in ("Calendars.Read", "User.Read", "offline_access"):
        assert permission in STATE_TEXT[status.failure]


def test_unreachable_on_an_existing_account_keeps_its_tokens(h: Harness) -> None:
    service = h.service()
    _, first = sign_in(h, service)
    assert first.account is not None
    before = h.secrets.tokens(first.account.id)
    h.vendor.error = (503, "unavailable")
    _, again = sign_in(h, service)
    assert again.failure is AccountState.UNREACHABLE
    assert h.secrets.tokens(first.account.id) == before
    assert h.store.get_account(first.account.id) == first.account


# --- The credential store fails. ---


@pytest.mark.parametrize("suffix", ["client_secret", "refresh_token", "access_token"])
def test_a_vault_failure_keeps_no_row_and_no_vault_entry(
    db: Database, caplog: pytest.LogCaptureFixture, suffix: str
) -> None:
    caplog.set_level(logging.DEBUG)
    h = Harness(db, vault=lambda vault: LockedOn(vault, suffix))
    service = h.service()
    session, status = sign_in(h, service, values=WITH_SECRET)
    assert status.state == "failed" and status.code == "store_locked"
    assert status.account is None
    assert h.store.list_accounts() == []
    assert vault_is_empty(h)
    assert h.notifier.areas == [] and h.synced == []
    assert_clean_logs(caplog, session)


def test_a_vault_failure_reads_none_for_all_three_names(db: Database) -> None:
    h = Harness(db, vault=lambda vault: LockedOn(vault, "access_token"))
    ids: list[str] = []
    real = h.secrets.save_tokens

    def spy(account_id: str, tokens: StoredTokens) -> None:
        ids.append(account_id)
        real(account_id, tokens)

    h.secrets.save_tokens = spy  # type: ignore[method-assign]
    sign_in(h, h.service(), values=WITH_SECRET)
    assert len(ids) == 1
    assert all(h.base_vault.read(name) is None for name in secret_names(ids[0]))


def test_a_database_failure_after_the_vault_write_keeps_nothing(h: Harness) -> None:
    from scribe.core.ports import DataUnavailable

    def broken(**_: object) -> None:
        raise DataUnavailable("The database cannot be used.")

    h.store.add_account = broken  # type: ignore[method-assign]
    _, status = sign_in(h, h.service(), values=WITH_SECRET)
    assert status.state == "failed" and status.code == "data_unavailable"
    assert vault_is_empty(h)


# --- The credential store or database fails for an account that is already connected. ---

OLD_SECRET = "the-client-secret-value"
NEW_VALUES = {"client_id": "client-2", "client_secret": "new-client-secret-value"}


def connected(db: Database, times: int | None) -> tuple[Harness, CalendarAccountService, Any]:
    """An account signed in once with a secret, its state `blocked`, and a vault set to fail
    `times` times (None: always) once the test names what fails."""
    h = Harness(db, vault=lambda vault: LockedOn(vault, None, times))
    service = h.service()
    _, first = sign_in(h, service, values=WITH_SECRET)
    assert first.account is not None
    h.store.set_state(first.account.id, AccountState.BLOCKED, NOW)
    account = h.store.get_account(first.account.id)
    h.vendor.refresh = "refresh-2"
    h.now = NOW + timedelta(minutes=5)
    return h, service, account


def locked(h: Harness) -> LockedOn:
    assert isinstance(h.vault, LockedOn)
    return h.vault


def assert_unchanged(h: Harness, account: Any) -> None:
    assert h.store.list_accounts() == [account]  # old registration and state
    assert h.secrets.client_secret(account.id) == OLD_SECRET
    assert h.secrets.tokens(account.id) == StoredTokens(ACCESS, REFRESH, NOW + timedelta(hours=1))


@pytest.mark.parametrize("suffix", ["client_secret", "refresh_token", "access_token"])
def test_a_vault_failure_on_a_connected_account_restores_it(
    db: Database, caplog: pytest.LogCaptureFixture, suffix: str
) -> None:
    caplog.set_level(logging.DEBUG)
    h, service, account = connected(db, times=1)
    locked(h).suffix = suffix
    session, status = sign_in(h, service, values=NEW_VALUES)
    assert status == SignInStatus("failed", None, None, "store_locked")
    assert_unchanged(h, account)
    assert h.notifier.areas == ["accounts"] and h.synced == [account.id]
    assert_clean_logs(caplog, session, "new-client-secret-value", "client-2", "refresh-2")


def test_a_database_failure_on_a_connected_account_restores_it(
    db: Database, caplog: pytest.LogCaptureFixture
) -> None:
    from scribe.core.ports import DataUnavailable

    caplog.set_level(logging.DEBUG)
    h, service, account = connected(db, times=None)

    def broken(*_: object, **__: object) -> None:
        raise DataUnavailable("The database cannot be used: " + FAKE_VENDOR_TEXT)

    h.store.set_signed_in = broken  # type: ignore[method-assign]
    session, status = sign_in(h, service, values=NEW_VALUES)
    assert status.state == "failed" and status.code == "data_unavailable"
    assert_unchanged(h, account)
    assert_clean_logs(caplog, session, "new-client-secret-value", "client-2", "refresh-2")


@pytest.mark.parametrize("suffix", ["client_secret", "refresh_token", "access_token"])
def test_a_failed_restore_leaves_the_account_needing_a_reconnect(
    db: Database, caplog: pytest.LogCaptureFixture, suffix: str
) -> None:
    caplog.set_level(logging.DEBUG)
    h, service, account = connected(db, times=None)
    locked(h).suffix = suffix
    session, status = sign_in(h, service, values=NEW_VALUES)
    assert status.state == "failed" and status.code == "store_locked"
    again = h.store.get_account(account.id)
    assert again is not None and again.state is AccountState.NEEDS_RECONNECT
    assert (again.client_id, again.authority) == (account.client_id, account.authority)
    assert len(h.store.list_accounts()) == 1
    assert_clean_logs(caplog, session, "new-client-secret-value", "client-2", "refresh-2")


def test_a_connected_account_without_tokens_to_restore_needs_a_reconnect(db: Database) -> None:
    h, service, account = connected(db, times=1)
    h.secrets.save_tokens(account.id, StoredTokens(None, REFRESH, None))
    h.base_vault.remove(secret_names(account.id)[1])  # no refresh token: no tokens to restore
    locked(h).suffix = "access_token"
    _, status = sign_in(h, service, values=NEW_VALUES)
    assert status.code == "store_locked"
    again = h.store.get_account(account.id)
    assert again is not None and again.state is AccountState.NEEDS_RECONNECT
    assert again.client_id == account.client_id


# --- After success. ---


def test_a_raising_notifier_or_trigger_does_not_undo_the_account(
    h: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    h.notifier.error = RuntimeError(FAKE_VENDOR_TEXT)
    h.trigger_error = RuntimeError(FAKE_VENDOR_TEXT)
    service = h.service()
    session, status = sign_in(h, service)
    assert status.state == "done" and status.account is not None
    assert h.store.get_account(status.account.id) is not None
    assert h.secrets.tokens(status.account.id) is not None
    assert h.notifier.areas == ["accounts"] and h.synced == [status.account.id]
    assert_clean_logs(caplog, session)
    assert "RuntimeError" in caplog.text


# --- Sessions. ---


def test_sessions_have_unguessable_ids_and_status_of_an_unknown_one_raises(h: Harness) -> None:
    service = h.service()
    a = service.begin_sign_in(FAKE, VALUES)
    b = service.begin_sign_in(FAKE, VALUES)
    assert a.id != b.id and len(a.id) >= 32
    with pytest.raises(UnknownSignIn):
        service.sign_in_status("nope")
    service.close()


def test_a_finished_session_can_be_polled_then_expires(h: Harness) -> None:
    service = h.service()
    session, _ = sign_in(h, service)
    assert service.sign_in_status(session.id).state == "done"
    assert service.sign_in_status(session.id).state == "done"
    h.now = NOW + FINISHED_TTL + timedelta(seconds=1)
    with pytest.raises(UnknownSignIn):
        service.sign_in_status(session.id)


def test_finished_sessions_are_bounded(h: Harness) -> None:
    service = h.service()
    ids = []
    for _ in range(MAX_FINISHED + 5):
        session = service.begin_sign_in(FAKE, VALUES)
        service.cancel_sign_in(session.id)
        ids.append(session.id)
    h.run()
    with pytest.raises(UnknownSignIn):
        service.sign_in_status(ids[0])
    assert service.sign_in_status(ids[-1]).state == "cancelled"
    assert len(service._sessions) <= MAX_FINISHED + 1  # pyright: ignore[reportPrivateUsage]


def test_waiting_sessions_are_bounded_by_cancelling_the_oldest(h: Harness) -> None:
    service = h.service()
    sessions = [service.begin_sign_in(FAKE, VALUES) for _ in range(MAX_WAITING + 1)]
    assert service.sign_in_status(sessions[0].id).state == "cancelled"
    assert h.listeners[0].closed
    assert all(service.sign_in_status(s.id).state == "waiting" for s in sessions[1:])
    service.close()


def test_close_cancels_every_waiting_sign_in_and_closes_its_listener(h: Harness) -> None:
    service = h.service()
    sessions = [service.begin_sign_in(FAKE, VALUES), service.begin_sign_in(TWO, VALUES)]
    service.close()
    assert all(listener.closed for listener in h.listeners)
    assert all(service.sign_in_status(s.id).state == "cancelled" for s in sessions)
    h.run()
    assert h.store.list_accounts() == []


def test_a_worker_that_cannot_start_closes_its_listener(h: Harness) -> None:
    def refuse(_: Callable[[], None]) -> None:
        raise RuntimeError("can't start new thread")

    h.start_worker = refuse
    service = h.service()
    with pytest.raises(SignInUnavailable):
        service.begin_sign_in(FAKE, VALUES)
    assert h.listeners[-1].closed and h.opener.urls == []
    assert service._sessions == {}  # pyright: ignore[reportPrivateUsage]


# --- Real threads. ---


def wait_for(service: CalendarAccountService, session_id: str) -> SignInStatus:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        status = service.sign_in_status(session_id)
        if status.state != "waiting":
            return status
        time.sleep(0.01)
    raise AssertionError("the sign-in did not finish")


def test_two_vendors_sign_in_at_once_on_real_threads(h: Harness) -> None:
    h.start_worker = None  # the service's own daemon threads
    service = h.service()
    one = service.begin_sign_in(FAKE, VALUES)
    two = service.begin_sign_in(TWO, VALUES)
    first, second = h.listeners
    assert first is not second
    assert second.callback(state_of(two.url), code="code-2")
    done_two = wait_for(service, two.id)
    assert service.sign_in_status(one.id).state == "waiting"
    h.vendor.address = "other@example.com"
    assert first.callback(state_of(one.url), code="code-1")
    done_one = wait_for(service, one.id)
    assert done_one.account and done_two.account
    assert {done_one.account.vendor_id, done_two.account.vendor_id} == {FAKE, TWO}
    assert first.closed and second.closed


def _get(redirect: str, query: str) -> int:
    port = int(redirect.rstrip("/").rsplit(":", 1)[1])
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", f"/?{query}")
        return conn.getresponse().status
    finally:
        conn.close()


def test_the_real_loopback_listener_ignores_a_wrong_state(h: Harness) -> None:
    h.start_worker = None
    h.listener_factory = lambda timeout_s: LoopbackListener(timeout_s=timeout_s)
    service = h.service()
    session = service.begin_sign_in(FAKE, VALUES)
    redirect = parse_qs(urlsplit(session.url).query)["redirect_uri"][0]
    assert redirect.startswith("http://127.0.0.1:")
    assert _get(redirect, "code=evil&state=wrong") == 400
    assert service.sign_in_status(session.id).state == "waiting"
    assert _get(redirect, f"code=good&state={state_of(session.url)}") == 200
    assert wait_for(service, session.id).state == "done"


def test_the_real_loopback_listener_is_closed_by_cancel(h: Harness) -> None:
    h.start_worker = None
    h.listener_factory = lambda timeout_s: LoopbackListener(timeout_s=timeout_s)
    service = h.service()
    session = service.begin_sign_in(FAKE, VALUES)
    redirect = parse_qs(urlsplit(session.url).query)["redirect_uri"][0]
    service.cancel_sign_in(session.id)
    assert service.sign_in_status(session.id).state == "cancelled"
    with pytest.raises(OSError):
        _get(redirect, f"code=late&state={state_of(session.url)}")


# --- Hygiene. ---


def assert_clean_logs(
    caplog: pytest.LogCaptureFixture, session: SignInSession | None, *more: str
) -> None:
    """The app's own records (the app sets `httpx2`'s logger to WARNING, see logs/setup.py)."""
    text = "\n".join(
        f"{record.levelname} {record.getMessage()}"
        for record in caplog.records
        if record.name.startswith("scribe")
    )
    for secret in (
        FAKE_VENDOR_TEXT,
        ACCESS,
        REFRESH,
        "the-client-secret-value",
        "the-client-id",
        "person@example.com",
        "Example Person",
        "the-code",
        "https://",
        *((session.url, state_of(session.url)) if session else ()),
        *more,
    ):
        assert secret not in text


def _opener_fails(h: Harness, service: CalendarAccountService) -> SignInSession | None:
    h.opener.error = OSError(FAKE_VENDOR_TEXT)
    session = service.begin_sign_in(FAKE, WITH_SECRET)
    assert h.listeners[-1].callback(state_of(session.url), code="the-code")
    return session


def _denied(h: Harness, service: CalendarAccountService) -> SignInSession | None:
    session = service.begin_sign_in(FAKE, WITH_SECRET)
    assert h.listeners[-1].callback(state_of(session.url), error=FAKE_VENDOR_TEXT)
    return session


def _timeout(h: Harness, service: CalendarAccountService) -> SignInSession | None:
    session = service.begin_sign_in(FAKE, WITH_SECRET)
    h.listeners[-1].end("timeout")
    return session


def _cancelled(h: Harness, service: CalendarAccountService) -> SignInSession | None:
    session = service.begin_sign_in(FAKE, WITH_SECRET)
    service.cancel_sign_in(session.id)
    return session


def _database_fails(h: Harness, service: CalendarAccountService) -> SignInSession | None:
    from scribe.core.ports import DataUnavailable

    def broken(**_: object) -> None:
        raise DataUnavailable(FAKE_VENDOR_TEXT)

    h.store.add_account = broken  # type: ignore[method-assign]
    session = service.begin_sign_in(FAKE, WITH_SECRET)
    assert h.listeners[-1].callback(state_of(session.url), code="the-code")
    return session


def _worker_raises(h: Harness, service: CalendarAccountService) -> SignInSession | None:
    session = service.begin_sign_in(FAKE, WITH_SECRET)
    listener = h.listeners[-1]

    def wait() -> LoopbackResult:
        raise RuntimeError(FAKE_VENDOR_TEXT + " " + session.url)

    listener.wait = wait  # type: ignore[method-assign]
    return session


def _invalid_registration(h: Harness, service: CalendarAccountService) -> SignInSession | None:
    with pytest.raises(InvalidRegistration):
        service.begin_sign_in("microsoft", {"client_id": "the-client-id", "authority": "a/b"})
    return None


@pytest.mark.parametrize(
    "path",
    [
        _opener_fails,
        _denied,
        _timeout,
        _cancelled,
        _database_fails,
        _worker_raises,
        _invalid_registration,
    ],
)
def test_no_path_logs_a_secret_a_url_or_vendor_text(
    h: Harness,
    caplog: pytest.LogCaptureFixture,
    path: Callable[[Harness, CalendarAccountService], SignInSession | None],
) -> None:
    caplog.set_level(logging.DEBUG)
    service = h.service()
    session = path(h, service)
    h.run()
    if session is not None:
        assert service.sign_in_status(session.id).state != "waiting"
        assert session.id in caplog.text
    assert_clean_logs(caplog, session, "a/b")


def test_repr_of_sessions_and_statuses_hold_no_url_or_address(h: Harness) -> None:
    service = h.service()
    session, status = sign_in(h, service)
    assert session.url not in repr(session) and "state=" not in repr(session)
    assert "person@example.com" not in repr(status)


def test_success_logs_hold_nothing_secret(h: Harness, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    session, _ = sign_in(h, h.service(), values=WITH_SECRET)
    assert_clean_logs(caplog, session)
    assert session.id in caplog.text


# --- Google's shared registration is full (best effort). ---


class GoogleHarness(Harness):
    def make_provider(self, vendor: VendorDeclaration) -> CalendarProvider:
        client = httpx2.Client(transport=httpx2.MockTransport(self.vendor))
        return GoogleCalendar(
            client, self.secrets, lambda: self.now, sleep=lambda _s: None, builtins=self.builtins
        )

    def service(self) -> CalendarAccountService:
        return CalendarAccountService(
            ProviderRegistry([GOOGLE]),
            self.store,
            self.secrets,
            self.vault,
            self.opener,
            self.make_provider,
            self.notifier,
            lambda: self.now,
            self.trigger,
            listener_factory=self.listener_factory,
            start_worker=self.start_worker,
            builtins=self.builtins,
        )


@pytest.mark.parametrize(
    ("use_own", "values", "code"),
    [(False, {}, "registration_full"), (True, WITH_SECRET, "sign_in_failed")],
)
def test_a_google_cap_redirect_ends_by_registration_source(
    db: Database,
    caplog: pytest.LogCaptureFixture,
    use_own: bool,
    values: Mapping[str, str],
    code: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    h = GoogleHarness(db)
    service = h.service()
    session = service.begin_sign_in("google", values, use_own_registration=use_own)
    assert h.listeners[-1].callback(
        state_of(session.url),
        error="access_denied",
        description=f"{FAKE_VENDOR_TEXT}: user cap reached",
    )
    h.run()
    status = service.sign_in_status(session.id)
    assert (status.state, status.code, status.failure) == ("failed", code, None)
    assert status.account is None and h.store.list_accounts() == []
    assert h.vendor.requests == [] and vault_is_empty(h)
    assert FAKE_VENDOR_TEXT not in caplog.text + repr(status)
