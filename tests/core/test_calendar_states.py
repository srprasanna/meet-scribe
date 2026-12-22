"""Fixed states and texts for calendar sign-in and token failures."""

import pytest

from scribe.core.calendar_states import (
    BUILTIN_MISSING_TEXT,
    FAILURE_CODE,
    STATE_TEXT,
    state_for,
    state_text,
)
from scribe.core.calendar_types import AccountState, VendorProblem


@pytest.mark.parametrize("problem", list(VendorProblem))
def test_every_vendor_problem_has_a_state(problem: VendorProblem) -> None:
    assert isinstance(state_for(problem), AccountState)


def test_the_named_problems_map_to_their_states() -> None:
    assert state_for(VendorProblem.ADMIN_CONSENT_REQUIRED) is AccountState.ADMIN_APPROVAL_NEEDED
    assert state_for(VendorProblem.BLOCKED_BY_POLICY) is AccountState.BLOCKED
    assert state_for(VendorProblem.ACCESS_REVOKED) is AccountState.NEEDS_RECONNECT
    assert state_for(VendorProblem.UNREACHABLE) is AccountState.UNREACHABLE
    assert state_for(VendorProblem.RATE_LIMITED) is AccountState.UNREACHABLE


def test_no_problem_means_working() -> None:
    assert all(state_for(problem) is not AccountState.WORKING for problem in VendorProblem)


def test_every_state_has_a_text_and_every_failure_a_code() -> None:
    assert set(STATE_TEXT) == set(AccountState)
    assert set(FAILURE_CODE) == set(AccountState) - {AccountState.WORKING}


def test_admin_text_names_the_permissions() -> None:
    text = STATE_TEXT[AccountState.ADMIN_APPROVAL_NEEDED]
    assert "administrator" in text.lower()
    for permission in ("Calendars.Read", "User.Read", "offline_access"):
        assert permission in text


def test_reconnect_text_names_revoked_access_and_testing_mode() -> None:
    text = STATE_TEXT[AccountState.NEEDS_RECONNECT]
    assert "revoked" in text and "Testing" in text and "7 days" in text


def test_blocked_text_names_conditional_access() -> None:
    assert "Conditional Access" in STATE_TEXT[AccountState.BLOCKED]


def test_unreachable_text_is_distinct_from_rejected_access() -> None:
    text = STATE_TEXT[AccountState.UNREACHABLE]
    assert "reach" in text and "revoked" not in text


def test_codes_are_the_api_codes() -> None:
    assert FAILURE_CODE[AccountState.ADMIN_APPROVAL_NEEDED] == "admin_approval_needed"
    assert FAILURE_CODE[AccountState.BLOCKED] == "blocked_by_policy"
    assert FAILURE_CODE[AccountState.NEEDS_RECONNECT] == "reconnect_needed"
    assert FAILURE_CODE[AccountState.UNREACHABLE] == "vendor_unreachable"


def test_builtin_missing_text_offers_an_own_registration() -> None:
    text = state_text(AccountState.NEEDS_RECONNECT, "builtin", builtin_missing=True)
    assert text == BUILTIN_MISSING_TEXT
    assert "your own app registration" in text and "meetings are kept" in text


BUILTIN_ADMIN_TEXT = (
    'Administrator approval needed. An administrator of your organisation must approve "Meet '
    'Scribe" before it can read your calendar. It asks for these permissions: Calendars.Read, '
    "User.Read and offline_access. Ask your IT team to approve it, or connect with your own app "
    "registration."
)
BUILTIN_RECONNECT_TEXT = (
    "Reconnect needed. Access was revoked, or the sign-in expired. Reconnect to continue."
)
BUILTIN_TEXTS = {
    AccountState.ADMIN_APPROVAL_NEEDED: BUILTIN_ADMIN_TEXT,
    AccountState.NEEDS_RECONNECT: BUILTIN_RECONNECT_TEXT,
}


@pytest.mark.parametrize("state", list(AccountState))
def test_an_own_registration_shows_the_states_own_text(state: AccountState) -> None:
    assert state_text(state) == STATE_TEXT[state]
    assert state_text(state, "own", builtin_missing=True) == STATE_TEXT[state]


@pytest.mark.parametrize("state", list(AccountState))
def test_a_builtin_registration_has_its_own_admin_and_reconnect_texts(state: AccountState) -> None:
    assert state_text(state, "builtin") == BUILTIN_TEXTS.get(state, STATE_TEXT[state])
    if state is not AccountState.NEEDS_RECONNECT:
        assert state_text(state, "builtin", builtin_missing=True) == state_text(state, "builtin")


def test_a_full_registration_is_not_a_state_the_user_can_fix_by_reconnecting() -> None:
    assert state_for(VendorProblem.USER_CAP_REACHED) is AccountState.UNREACHABLE
