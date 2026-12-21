import pytest

from scribe.core.providers import UnknownVendor
from scribe.core.registry import (
    CredentialField,
    MissingRegistration,
    OAuthSignIn,
    ProviderKind,
    Registration,
    VendorDeclaration,
    registration_for,
)
from tests.fakes.vendor import fake_vendor

_FIELDS = (
    CredentialField("client_id", "Client ID", secret=False),
    CredentialField("authority", "Authority", secret=False, required=False),
)
_DEFAULT = Registration({"client_id": "builtin-id"})


def _vendor(default: Registration | None = None) -> VendorDeclaration:
    return VendorDeclaration(
        id="cal",
        name="Cal",
        kind=ProviderKind.CALENDAR,
        capabilities=(),
        sign_in=OAuthSignIn(scopes=("s",), registration=_FIELDS, default_registration=default),
        multi_account=True,
    )


def test_complete_own_values_are_used() -> None:
    registration, source = registration_for(_vendor(), {"client_id": "mine", "other": "x"})
    assert source == "own"
    assert registration.values == {"client_id": "mine"}


def test_missing_required_field_without_default_raises() -> None:
    with pytest.raises(MissingRegistration) as caught:
        registration_for(_vendor(), {"authority": "common"})
    assert caught.value.fields == ["client_id"]


def test_blank_value_counts_as_missing() -> None:
    with pytest.raises(MissingRegistration) as caught:
        registration_for(_vendor(), {"client_id": "   "})
    assert caught.value.fields == ["client_id"]


def test_default_is_used_when_own_is_incomplete() -> None:
    registration, source = registration_for(_vendor(_DEFAULT), {})
    assert (registration, source) == (_DEFAULT, "builtin")


def test_own_wins_over_default() -> None:
    registration, source = registration_for(_vendor(_DEFAULT), {"client_id": "mine"})
    assert source == "own"
    assert registration.values == {"client_id": "mine"}


def test_vendor_without_sign_in_is_unknown() -> None:
    with pytest.raises(UnknownVendor):
        registration_for(fake_vendor(), {})
