"""The calendar setup guide (`docs/calendar-setup.md`) and the app agree, and design D8 lists
every error code the routes can answer. No network."""

import inspect
import re
from pathlib import Path
from urllib.parse import urlparse

import pytest

from scribe.core.calendar_links import SETUP_GUIDE_URL
from scribe.core.calendar_states import FAILURE_CODE, STATE_TEXT
from scribe.core.calendar_types import AccountState
from scribe.core.registry import OAuthSignIn
from scribe.providers.calendar.google import GOOGLE
from scribe.providers.calendar.microsoft import MICROSOFT
from scribe.server import errors

ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "docs" / "calendar-setup.md"
DESIGN = (
    ROOT
    / "openspec"
    / "changes"
    / "archive"
    / "2026-12-21-add-calendar-and-reminders"
    / "design.md"
)

REQUIRED_HEADINGS = (
    "What leaves the machine",
    "Connect with the built-in registration",
    "Seeing an error from Google?",
    "Advanced: use your own app registration",
    "Microsoft",
    "Admin consent needed",
    "Blocked by Conditional Access",
    "Google",
    "Testing vs In production",
    "Reconnecting an account",
)
# Microsoft's sign-in error numbers the guide explains (the vendor module maps them).
MICROSOFT_ERRORS = ("AADSTS65001", "AADSTS90094", "AADSTS53003")
GOOGLE_SCOPES = ("calendar.readonly", "openid", "email")
GOOGLE_ERROR = "invalid_grant"


def guide() -> str:
    return GUIDE.read_text(encoding="utf-8")


def headings(text: str) -> list[str]:
    return [m.group(2).strip() for m in re.finditer(r"^(#{1,6})\s+(.+?)\s*#*$", text, re.M)]


def anchor(heading: str) -> str:
    """GitHub's anchor for a heading."""
    slug = re.sub(r"[^\w\- ]", "", heading.lower())
    return slug.replace(" ", "-")


def state_title(state: AccountState) -> str:
    """The first sentence of a state's fixed text, e.g. 'Administrator approval needed'."""
    return STATE_TEXT[state].split(".", 1)[0]


def permissions() -> set[str]:
    found: set[str] = set()
    for state in AccountState:
        found.update(re.findall(r"\b[A-Za-z]+\.Read\b|\boffline_access\b", STATE_TEXT[state]))
    return found


def test_the_guide_exists() -> None:
    assert GUIDE.is_file()


def test_the_guide_has_each_required_heading_in_order() -> None:
    found = headings(guide())
    positions = []
    for wanted in REQUIRED_HEADINGS:
        matches = [i for i, h in enumerate(found) if h.lower().startswith(wanted.lower())]
        assert matches, f"missing heading: {wanted}"
        positions.append(matches[0])
    assert positions == sorted(positions)


def test_every_failure_state_title_is_a_heading_or_in_a_section() -> None:
    text = guide()
    for state in FAILURE_CODE:
        assert state_title(state).lower() in text.lower(), state


def test_state_titles_for_microsoft_failures_are_headings() -> None:
    found = [h.lower() for h in headings(guide())]
    for state in (AccountState.ADMIN_APPROVAL_NEEDED, AccountState.BLOCKED):
        title = state_title(state).lower()
        assert any(title in h for h in found), title


def test_the_guide_names_every_permission_the_app_names() -> None:
    wanted = permissions()
    assert wanted >= {"Calendars.Read", "User.Read", "offline_access"}
    text = guide()
    for permission in wanted:
        assert permission in text, permission


def test_the_guide_names_the_vendor_error_codes_and_scopes() -> None:
    text = guide()
    for item in (*MICROSOFT_ERRORS, *GOOGLE_SCOPES, GOOGLE_ERROR):
        assert item in text, item


def test_the_guide_states_the_privacy_promises() -> None:
    text = guide().lower()
    assert "nothing is ever written to a calendar" in text
    assert "keyring" in text
    assert "client secret" in text and "once" in text


def test_the_guide_says_the_default_needs_no_setup() -> None:
    text = guide()
    for wanted in (
        "needs no setup",
        "](../PRIVACY.md)",
        "With the built-in registration the app to approve is named **Meet Scribe**",
    ):
        assert wanted in text, wanted
    assert "no shared key" not in text


def test_the_letter_to_the_administrator_holds_no_instructions_to_the_sender() -> None:
    section = guide().split("### A note you can send to your administrator")[1]
    section = section.split("### How an administrator grants consent")[0]
    quotes = [q for q in re.findall(r"(?:^>.*\n)+", section, re.M)]
    letter = next(q for q in quotes if "> Subject:" in q)
    assert "Using the built-in registration" not in letter
    assert 'the app I am asking you to approve is "Meet Scribe"' not in letter
    assert any('the app I am asking you to approve is "Meet Scribe"' in q for q in quotes)


def test_the_guide_quotes_the_field_labels_of_the_form() -> None:
    text = guide()
    for vendor in (MICROSOFT, GOOGLE):
        sign_in = vendor.sign_in
        assert isinstance(sign_in, OAuthSignIn)
        for field in sign_in.registration:
            assert f"**{field.label}**" in text, field.label


def test_the_guide_holds_no_real_values() -> None:
    text = guide()
    assert not re.search(r"client_secret\s*=", text, re.I)
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", text), "email address"
    guid = r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"
    assert not re.search(guid, text, re.I), "GUID"
    assert not re.search(r"\bGOCSPX-[\w-]+", text), "Google client secret"
    assert not re.search(r"\b\d{6,}-\w+\.apps\.googleusercontent\.com", text), "Google client ID"


def test_the_setup_guide_address_points_at_this_file() -> None:
    parsed = urlparse(SETUP_GUIDE_URL)
    assert parsed.path.endswith("/blob/main/docs/calendar-setup.md")


def test_an_anchor_in_the_app_address_exists_in_the_guide() -> None:
    fragment = urlparse(SETUP_GUIDE_URL).fragment
    if fragment:
        assert fragment in {anchor(h) for h in headings(guide())}


def test_the_button_label_names_the_guide_title() -> None:
    label = "How to set up an app registration"
    source = (ROOT / "ui" / "src" / "calendar" / "SetupGuideButton.tsx").read_text("utf-8")
    assert label in source
    assert label.lower() in headings(guide())[0].lower()


ALLOWED_URL_FILES = {
    Path("src/scribe/core/calendar_links.py"),
    Path("ui/src/calendar/links.ts"),
    Path("ui/src/calendar/links.test.ts"),
}


def test_the_guide_address_is_defined_only_in_the_two_constants() -> None:
    hits: set[Path] = set()
    for base in ("src", "ui/src", "src-tauri/src"):
        for path in (ROOT / base).rglob("*"):
            if not path.is_file() or path.suffix in {".pyc", ".png", ".ico"}:
                continue
            if "node_modules" in path.parts or "__pycache__" in path.parts:
                continue
            try:
                content = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            if SETUP_GUIDE_URL in content or "docs/calendar-setup.md" in content:
                hits.add(path.relative_to(ROOT))
    assert hits <= ALLOWED_URL_FILES, sorted(hits - ALLOWED_URL_FILES)


# --- design D8 lists every error code the calendar routes can answer ---


def d8_text() -> str:
    text = DESIGN.read_text(encoding="utf-8")
    start = text.index("### D8.")
    return text[start : text.index("### D9.", start)]


def later_design_text() -> str:
    """The design of the later change that added codes, before and after it is archived."""
    found = (ROOT / "openspec" / "changes").glob("**/*add-builtin-calendar-registrations/design.md")
    return "".join(path.read_text(encoding="utf-8") for path in found)


def coded_error_codes() -> set[str]:
    """The codes of `errors._CODED` (a constant), those `coded_response` answers directly (found
    in its source, as they are literals in code, not a table) and the sign-in failure codes."""
    codes = {code for _, _, code, _ in errors._CODED}  # pyright: ignore[reportPrivateUsage]
    codes.update(re.findall(r'_response\(\d+, "(\w+)"', inspect.getsource(errors.coded_response)))
    codes.update(FAILURE_CODE.values())
    return codes


def test_the_code_collection_is_not_empty() -> None:
    codes = coded_error_codes()
    assert {"missing_registration", "data_unavailable", "unknown_meeting", "no_join_url"} <= codes
    assert len(codes) >= 20


@pytest.mark.parametrize("code", sorted(coded_error_codes()))
def test_design_d8_lists_the_code(code: str) -> None:
    assert f"`{code}`" in d8_text() + later_design_text(), code


def test_design_d8_names_the_join_route() -> None:
    assert "POST /calendar/meetings/{id}/join" in d8_text()
