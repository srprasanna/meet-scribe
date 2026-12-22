"""The privacy policy (`PRIVACY.md`) matches the permissions the app asks for, keeps its
promises in words, and is linked and addressable. No network."""

import re
from pathlib import Path
from urllib.parse import urlparse

import pytest

from scribe.core.calendar_links import PRIVACY_URL
from scribe.core.registry import OAuthSignIn, VendorDeclaration
from scribe.providers.calendar.google import GOOGLE
from scribe.providers.calendar.microsoft import MICROSOFT

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "PRIVACY.md"


def policy() -> str:
    return POLICY.read_text(encoding="utf-8")


def scopes(vendor: VendorDeclaration) -> tuple[str, ...]:
    sign_in = vendor.sign_in
    assert isinstance(sign_in, OAuthSignIn)
    return sign_in.scopes


def permissions_section() -> str:
    found = re.search(r"^## Permissions\n(.*?)(?=^## )", policy(), re.M | re.S)
    assert found, "no '## Permissions' section"
    return found.group(1)


@pytest.mark.parametrize("vendor", (MICROSOFT, GOOGLE), ids=lambda v: v.id)
def test_the_policy_names_every_permission_requested(vendor: VendorDeclaration) -> None:
    section = permissions_section()
    for scope in scopes(vendor):
        assert f"`{scope}`" in section, scope


def test_the_permissions_section_names_no_other_permission() -> None:
    requested = {*scopes(MICROSOFT), *scopes(GOOGLE)}
    named = {
        value
        for value in re.findall(r"`([^`\n]+)`", permissions_section())
        if re.search(r"\.Read(Write)?(\.|$)|googleapis\.com/auth/", value)
    }
    assert named <= requested, sorted(named - requested)


def test_the_policy_makes_its_promises() -> None:
    text = policy()
    assert "no Meet Scribe server" in text
    assert "Nothing is written" in text or "never written" in text
    assert "revoke" in text


def test_the_policy_holds_no_email_address() -> None:
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", policy())


@pytest.mark.parametrize(
    ("document", "link"),
    (("README.md", "](PRIVACY.md)"), ("docs/calendar-setup.md", "](../PRIVACY.md)")),
)
def test_the_policy_is_linked(document: str, link: str) -> None:
    assert link in (ROOT / document).read_text(encoding="utf-8")


def test_the_policy_address_points_at_this_file() -> None:
    parsed = urlparse(PRIVACY_URL)
    assert parsed.scheme == "https"
    assert parsed.path.endswith("/blob/main/PRIVACY.md")
