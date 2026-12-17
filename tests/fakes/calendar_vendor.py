"""A calendar vendor that exists only in tests (declaration only for now)."""

from dataclasses import replace
from typing import Any

from scribe.core.registry import (
    CredentialField,
    OAuthSignIn,
    ProviderKind,
    VendorDeclaration,
)


def fake_calendar_declaration(**overrides: Any) -> VendorDeclaration:
    vendor = VendorDeclaration(
        id="fake-calendar",
        name="Fake calendar",
        kind=ProviderKind.CALENDAR,
        capabilities=("events",),
        sign_in=OAuthSignIn(
            scopes=("read",),
            registration=(
                CredentialField("client_id", "Client ID", secret=False),
                CredentialField("client_secret", "Client secret", secret=True, required=False),
            ),
        ),
        multi_account=True,
    )
    return replace(vendor, **overrides)
