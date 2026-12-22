import logging
from typing import Any

import pytest

from scribe.core.providers import ProviderService, UnknownVendor
from scribe.core.registry import (
    CredentialField,
    OAuthSignIn,
    ProviderKind,
    ProviderRegistry,
)
from scribe.logs.redact import Redactor
from scribe.secrets.vault import KeyringVault
from tests.fakes.calendar_vendor import fake_calendar_declaration
from tests.fakes.credentials import FakeBackend
from tests.fakes.settings import FakeSettings
from tests.fakes.vendor import fake_vendor


@pytest.fixture
def vault() -> KeyringVault:
    return KeyringVault(FakeBackend(), Redactor())


@pytest.fixture
def settings() -> FakeSettings:
    return FakeSettings()


def _ids(registry: ProviderRegistry, kind: ProviderKind = ProviderKind.CALENDAR) -> list[str]:
    return [vendor.id for vendor in registry.vendors(kind)]


def test_calendar_is_a_provider_kind() -> None:
    assert ProviderKind.CALENDAR == "calendar"


def test_a_sign_in_vendor_is_listed_under_calendar() -> None:
    vendor = fake_calendar_declaration()
    registry = ProviderRegistry([vendor])

    assert registry.vendors(ProviderKind.CALENDAR) == [vendor]
    assert registry.get("fake-calendar") is vendor
    assert vendor.fields == ()
    assert vendor.tester is None


def test_no_calendar_vendors_is_an_empty_list() -> None:
    assert ProviderRegistry([fake_vendor()]).vendors(ProviderKind.CALENDAR) == []


def test_builtin_is_kept() -> None:
    sign_in = OAuthSignIn(
        scopes=("read",),
        registration=(CredentialField("client_id", "Client ID", secret=False),),
        builtin=True,
    )
    vendor = fake_calendar_declaration(sign_in=sign_in)

    assert ProviderRegistry([vendor]).get("fake-calendar") == vendor


def _rejected(caplog: pytest.LogCaptureFixture, **overrides: Any) -> None:
    caplog.set_level(logging.WARNING)
    other = fake_vendor(id="other-llm")
    registry = ProviderRegistry([fake_calendar_declaration(**overrides), other])

    assert registry.get("fake-calendar") is None
    assert _ids(registry) == []
    assert _ids(registry, ProviderKind.LLM) == ["other-llm"]
    assert "fake-calendar" in caplog.text


def test_both_fields_and_sign_in_is_not_offered(caplog: pytest.LogCaptureFixture) -> None:
    _rejected(caplog, fields=(CredentialField("api_key", "API key"),))


def test_neither_fields_nor_sign_in_is_not_offered(caplog: pytest.LogCaptureFixture) -> None:
    _rejected(caplog, sign_in=None)


def test_sign_in_without_multi_account_is_not_offered(caplog: pytest.LogCaptureFixture) -> None:
    _rejected(caplog, multi_account=False)


def test_sign_in_without_scopes_is_not_offered(caplog: pytest.LogCaptureFixture) -> None:
    _rejected(caplog, sign_in=OAuthSignIn(scopes=(), registration=()))


def test_sign_in_with_a_blank_scope_is_not_offered(caplog: pytest.LogCaptureFixture) -> None:
    _rejected(caplog, sign_in=OAuthSignIn(scopes=("read", " "), registration=()))


def test_sign_in_with_a_bad_registration_field_is_not_offered(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bad = OAuthSignIn(scopes=("read",), registration=(CredentialField("Bad Id", "Label"),))
    _rejected(caplog, sign_in=bad)


def test_sign_in_with_duplicate_registration_ids_is_not_offered(
    caplog: pytest.LogCaptureFixture,
) -> None:
    field = CredentialField("client_id", "Client ID")
    _rejected(caplog, sign_in=OAuthSignIn(scopes=("read",), registration=(field, field)))


def test_a_sign_in_that_is_not_one_is_not_offered(caplog: pytest.LogCaptureFixture) -> None:
    _rejected(caplog, sign_in="oauth")


def test_sign_in_with_a_builtin_that_is_not_a_flag_is_not_offered(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bad = OAuthSignIn(scopes=("read",), registration=(), builtin="yes")  # pyright: ignore[reportArgumentType]
    _rejected(caplog, sign_in=bad)


def test_a_fields_vendor_must_not_be_multi_account(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    registry = ProviderRegistry([fake_vendor(multi_account=True)])

    assert registry.vendors(ProviderKind.LLM) == []


def test_a_fields_vendor_without_a_tester_is_not_offered() -> None:
    assert ProviderRegistry([fake_vendor(tester=None)]).vendors(ProviderKind.LLM) == []


def test_key_operations_do_not_apply_to_a_sign_in_vendor(
    vault: KeyringVault, settings: FakeSettings
) -> None:
    service = ProviderService(ProviderRegistry([fake_calendar_declaration()]), vault, settings)

    with pytest.raises(UnknownVendor):
        service.save("fake-calendar", {})
    with pytest.raises(UnknownVendor):
        service.remove("fake-calendar")
    with pytest.raises(UnknownVendor):
        service.test("fake-calendar")
    with pytest.raises(UnknownVendor):
        service.status("fake-calendar")


def test_saving_a_key_vendor_twice_keeps_one_record(
    vault: KeyringVault, settings: FakeSettings
) -> None:
    service = ProviderService(ProviderRegistry([fake_vendor()]), vault, settings)

    service.save("fake-llm", {"api_key": "first"})
    service.save("fake-llm", {"api_key": "second"})

    assert vault.read("provider/fake-llm/api_key") == "second"
    assert service.status("fake-llm").configured
    assert list(settings.items) == ["providers.fake-llm"]


def test_a_registration_repr_holds_no_value() -> None:
    from scribe.core.registry import Registration

    registration = Registration({"client_id": "the-client-id", "client_secret": "the-secret"})
    for text in (repr(registration), str(registration)):
        assert "the-secret" not in text and "the-client-id" not in text


def test_invalid_registration_is_a_value_error() -> None:
    from scribe.core.registry import InvalidRegistration

    assert issubclass(InvalidRegistration, ValueError)
