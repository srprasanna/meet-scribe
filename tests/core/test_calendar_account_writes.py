"""What `AccountWriter` stores for a signed-in account, over a real store and vault."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal, cast

import pytest

from scribe.core.calendar_account_writes import AccountWriter
from scribe.core.calendar_sign_in import PendingSignIn, SignInProvider
from scribe.core.calendar_types import AccountRecord, TokenResponse
from scribe.core.ports import RedirectListener, StoreAccessFailed, StoreError
from scribe.core.registry import Registration
from scribe.logs.redact import Redactor
from scribe.providers.calendar.google import GOOGLE
from scribe.secrets.account_secrets import VaultAccountSecrets
from scribe.secrets.vault import KeyringVault
from scribe.storage.calendar import CalendarStore
from tests.fakes.builtins import FAKE_GOOGLE_CLIENT_ID, FAKE_GOOGLE_SECRET, fake_builtins
from tests.fakes.credentials import FakeBackend
from tests.storage.helpers import opened

NOW = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
ADDRESS = "person@example.invalid"
OWN_CLIENT_ID = "fake-own.apps.example.invalid"
OWN_SECRET = "fake-own-secret-value"


class TokenRefusingBackend(FakeBackend):
    """Refuses to store any part of a refresh token."""

    def set(self, name: str, value: str) -> None:
        if "fake-refresh" in value:
            raise StoreAccessFailed("The stored credential could not be saved.")
        super().set(name, value)


class Harness:
    def __init__(self, store: CalendarStore, backend: FakeBackend | None = None) -> None:
        self.backend = backend or FakeBackend()
        self.secrets = VaultAccountSecrets(KeyringVault(self.backend, Redactor()))
        self.store = store
        self.writer = AccountWriter(store, self.secrets, lambda: NOW)

    def add(self, source: Literal["own", "builtin"]) -> AccountRecord:
        account = self.writer.add(pending(source), ADDRESS, "A Person", tokens("first"))
        assert account is not None
        return account


@pytest.fixture
def store(tmp_path: Path) -> Iterator[CalendarStore]:
    db = opened(tmp_path)
    yield CalendarStore(db)
    db.close()


def pending(source: Literal["own", "builtin"]) -> PendingSignIn:
    if source == "builtin":
        registration = fake_builtins().for_vendor(GOOGLE.id)
        assert registration is not None
    else:
        registration = Registration({"client_id": OWN_CLIENT_ID, "client_secret": OWN_SECRET})
    return PendingSignIn(
        id="sign-in",
        vendor=GOOGLE,
        source=source,
        registration=registration,
        provider=cast(SignInProvider, None),
        listener=cast(RedirectListener, None),
        verifier="verifier",
        redirect_uri="http://127.0.0.1:1/",
    )


def tokens(label: str) -> TokenResponse:
    return TokenResponse(
        access_token=f"fake-access-{label}",
        refresh_token=f"fake-refresh-{label}",
        expires_at=NOW + timedelta(hours=1),
    )


def assert_no_builtin_value(backend: FakeBackend) -> None:
    stored = "".join(backend.items.values())
    assert FAKE_GOOGLE_CLIENT_ID not in stored
    assert FAKE_GOOGLE_SECRET not in stored


def assert_row(account: AccountRecord, source: str, client_id: str) -> None:
    assert account.registration_source == source
    assert account.client_id == client_id
    assert account.authority is None


def test_a_builtin_account_row_and_vault_hold_no_builtin_value(store: CalendarStore) -> None:
    h = Harness(store)

    account = h.add("builtin")

    assert_row(account, "builtin", "")
    assert h.secrets.client_secret(account.id) is None
    assert_no_builtin_value(h.backend)
    stored = h.secrets.tokens(account.id)
    assert stored is not None and stored.refresh_token == "fake-refresh-first"


def test_an_own_account_is_stored_as_before(store: CalendarStore) -> None:
    h = Harness(store)

    account = h.add("own")

    assert_row(account, "own", OWN_CLIENT_ID)
    assert h.secrets.client_secret(account.id) == OWN_SECRET


def test_own_then_builtin_clears_the_old_client_id_and_secret(store: CalendarStore) -> None:
    h = Harness(store)
    existing = h.add("own")

    account = h.writer.replace(pending("builtin"), existing, tokens("second"))

    assert_row(account, "builtin", "")
    assert h.secrets.client_secret(account.id) is None
    assert OWN_SECRET not in "".join(h.backend.items.values())
    assert_no_builtin_value(h.backend)


def test_a_failed_switch_to_builtin_keeps_the_own_secret_and_row(
    store: CalendarStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = Harness(store)
    existing = h.add("own")

    def fail(*args: object, **kwargs: object) -> None:
        raise RuntimeError("no write")

    monkeypatch.setattr(store, "set_signed_in", fail)

    with pytest.raises(RuntimeError):
        h.writer.replace(pending("builtin"), existing, tokens("second"))

    assert h.secrets.client_secret(existing.id) == OWN_SECRET
    stored = h.secrets.tokens(existing.id)
    assert stored is not None
    assert (stored.access_token, stored.refresh_token) == (
        "fake-access-first",
        "fake-refresh-first",
    )
    assert store.get_account(existing.id) == existing
    assert_no_builtin_value(h.backend)


@pytest.mark.parametrize("source", ["own", "builtin"])
def test_a_failed_vault_write_leaves_nothing(
    store: CalendarStore, source: Literal["own", "builtin"]
) -> None:
    h = Harness(store, TokenRefusingBackend())

    with pytest.raises(StoreError):
        h.writer.add(pending(source), ADDRESS, "A Person", tokens("first"))

    assert store.list_accounts() == []
    assert not any("calendar/" in name for name in h.backend.items)
    assert OWN_SECRET not in "".join(h.backend.items.values())
    assert_no_builtin_value(h.backend)
