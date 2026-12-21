"""A calendar account's secrets as three vault entries (design D4)."""

import json
from datetime import UTC, datetime

import pytest

from scribe.core.calendar_types import StoredTokens
from scribe.core.ports import StoreAccessFailed
from scribe.logs.redact import Redactor
from scribe.secrets.account_secrets import VaultAccountSecrets, secret_names
from scribe.secrets.vault import KeyringVault
from tests.fakes.credentials import FakeBackend

ACCOUNT = "0123456789abcdef0123456789abcdef"
EXPIRES = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


@pytest.fixture
def vault() -> KeyringVault:
    return KeyringVault(FakeBackend(), Redactor())


def test_names_are_under_calendar_and_the_account_id(vault: KeyringVault) -> None:
    assert secret_names(ACCOUNT) == (
        f"calendar/{ACCOUNT}/client_secret",
        f"calendar/{ACCOUNT}/refresh_token",
        f"calendar/{ACCOUNT}/access_token",
    )


@pytest.mark.parametrize("bad", ["", "a@example.com", "../x", "ABCDEF", "a/b", "x" * 32])
def test_an_id_that_is_not_a_uuid_hex_is_refused(vault: KeyringVault, bad: str) -> None:
    with pytest.raises(ValueError):
        VaultAccountSecrets(vault).tokens(bad)


def test_tokens_round_trip(vault: KeyringVault) -> None:
    secrets = VaultAccountSecrets(vault)
    secrets.save_tokens(ACCOUNT, StoredTokens("access", "refresh", EXPIRES))
    assert secrets.tokens(ACCOUNT) == StoredTokens("access", "refresh", EXPIRES)
    assert vault.read(f"calendar/{ACCOUNT}/refresh_token") == "refresh"
    stored = json.loads(vault.read(f"calendar/{ACCOUNT}/access_token") or "")
    assert stored["access_token"] == "access"


def test_no_refresh_token_means_no_tokens(vault: KeyringVault) -> None:
    assert VaultAccountSecrets(vault).tokens(ACCOUNT) is None


def test_without_an_access_token_the_old_one_is_removed(vault: KeyringVault) -> None:
    secrets = VaultAccountSecrets(vault)
    secrets.save_tokens(ACCOUNT, StoredTokens("access", "refresh", EXPIRES))
    secrets.save_tokens(ACCOUNT, StoredTokens(None, "refresh-2", None))
    assert secrets.tokens(ACCOUNT) == StoredTokens(None, "refresh-2", None)
    assert vault.read(f"calendar/{ACCOUNT}/access_token") is None


def test_a_damaged_access_entry_reads_as_none(vault: KeyringVault) -> None:
    vault.save(f"calendar/{ACCOUNT}/refresh_token", "refresh")
    vault.save(f"calendar/{ACCOUNT}/access_token", "not json")
    assert VaultAccountSecrets(vault).tokens(ACCOUNT) == StoredTokens(None, "refresh", None)


def test_client_secret_saved_read_and_removed(vault: KeyringVault) -> None:
    secrets = VaultAccountSecrets(vault)
    assert secrets.client_secret(ACCOUNT) is None
    secrets.save_client_secret(ACCOUNT, "the-secret")
    assert secrets.client_secret(ACCOUNT) == "the-secret"
    secrets.save_client_secret(ACCOUNT, None)
    assert secrets.client_secret(ACCOUNT) is None


def test_remove_all_removes_the_three_names(vault: KeyringVault) -> None:
    secrets = VaultAccountSecrets(vault)
    secrets.save_client_secret(ACCOUNT, "the-secret")
    secrets.save_tokens(ACCOUNT, StoredTokens("access", "refresh", EXPIRES))
    other = "f" * 32
    secrets.save_client_secret(other, "kept")
    secrets.remove_all(ACCOUNT)
    assert all(vault.read(name) is None for name in secret_names(ACCOUNT))
    assert secrets.client_secret(other) == "kept"


def test_remove_all_tries_every_name_then_raises() -> None:
    backend = FakeBackend()
    vault = KeyringVault(backend, Redactor())
    secrets = VaultAccountSecrets(vault)
    secrets.save_tokens(ACCOUNT, StoredTokens("access", "refresh", EXPIRES))
    removed: list[str] = []
    real_remove = vault.remove

    def remove(name: str) -> None:
        removed.append(name)
        if name.endswith("client_secret"):
            raise StoreAccessFailed("nope")
        real_remove(name)

    vault.remove = remove  # type: ignore[method-assign]
    with pytest.raises(StoreAccessFailed):
        secrets.remove_all(ACCOUNT)
    assert removed == list(secret_names(ACCOUNT))
    assert secrets.tokens(ACCOUNT) is None


def test_repr_of_the_store_holds_nothing_secret(vault: KeyringVault) -> None:
    secrets = VaultAccountSecrets(vault)
    secrets.save_client_secret(ACCOUNT, "the-secret")
    assert "the-secret" not in repr(secrets)
