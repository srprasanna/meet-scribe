import pytest

from scribe.core.providers import UnknownVendor
from scribe.core.registry import (
    BuiltinRegistrationUnavailable,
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
_BUILTIN = Registration({"client_id": "the-builtin-value"})


class _Source:
    def __init__(self, registration: Registration | None = _BUILTIN) -> None:
        self.registration = registration
        self.asked: list[str] = []

    def for_vendor(self, vendor_id: str) -> Registration | None:
        self.asked.append(vendor_id)
        return self.registration


def _vendor(*, builtin: bool = True) -> VendorDeclaration:
    return VendorDeclaration(
        id="cal",
        name="Cal",
        kind=ProviderKind.CALENDAR,
        capabilities=(),
        sign_in=OAuthSignIn(scopes=("s",), registration=_FIELDS, builtin=builtin),
        multi_account=True,
    )


def test_own_values_are_used_and_the_holder_is_not_asked() -> None:
    source = _Source()
    registration, chosen = registration_for(
        _vendor(), {"client_id": "mine", "other": "x"}, use_own=True, builtin=source
    )
    assert chosen == "own"
    assert registration.values == {"client_id": "mine"}
    assert source.asked == []


@pytest.mark.parametrize("own", [{}, {"client_id": "  "}, {"authority": "common"}])
def test_blank_own_values_never_select_the_builtin(own: dict[str, str]) -> None:
    source = _Source()
    with pytest.raises(MissingRegistration) as caught:
        registration_for(_vendor(), own, use_own=True, builtin=source)
    assert caught.value.fields == ["client_id"]
    assert source.asked == []


def test_the_builtin_is_used_when_own_is_not_asked_for() -> None:
    source = _Source()
    registration, chosen = registration_for(_vendor(), {}, use_own=False, builtin=source)
    assert chosen == "builtin"
    assert registration is _BUILTIN
    assert source.asked == ["cal"]


def test_unavailable_names_the_vendor_and_no_value() -> None:
    with pytest.raises(BuiltinRegistrationUnavailable) as caught:
        registration_for(_vendor(), {}, use_own=False, builtin=_Source(None))
    assert str(caught.value) == (
        "This build has no built-in registration for Cal. Use your own app registration."
    )


def test_a_vendor_without_builtin_support_is_unavailable() -> None:
    source = _Source()
    with pytest.raises(BuiltinRegistrationUnavailable):
        registration_for(_vendor(builtin=False), {}, use_own=False, builtin=source)
    assert source.asked == []


@pytest.mark.parametrize("use_own", [True, False])
def test_vendor_without_sign_in_is_unknown(use_own: bool) -> None:
    with pytest.raises(UnknownVendor):
        registration_for(fake_vendor(), {}, use_own=use_own, builtin=_Source())
