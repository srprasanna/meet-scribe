"""What a calendar sign-in or token failure means for an account, in fixed words.

A vendor's own error text never gets here: vendors map their codes to a `VendorProblem`, and
this module maps each problem to one of the account states the spec names. For a connected
account (a token refresh, a sync, listing its calendars), problems that are not about its access
(rate limiting, a delta position the vendor dropped, an error the vendor does not explain) are
shown as `unreachable`: they pass, and the account keeps its tokens. A sign-in shows only
problems about access or the network as a state; it ends any other as a plain sign-in failure
(see `calendar_sign_in`). The texts hold for both.
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final, assert_never

from scribe.core.calendar_types import AccountState, VendorProblem


def state_for(problem: VendorProblem) -> AccountState:
    """The account state a vendor problem shows as. Never `working`."""
    match problem:
        case VendorProblem.ADMIN_CONSENT_REQUIRED:
            return AccountState.ADMIN_APPROVAL_NEEDED
        case VendorProblem.BLOCKED_BY_POLICY:
            return AccountState.BLOCKED
        case VendorProblem.ACCESS_REVOKED:
            return AccountState.NEEDS_RECONNECT
        case (
            VendorProblem.UNREACHABLE
            | VendorProblem.RATE_LIMITED
            | VendorProblem.POSITION_INVALID
            | VendorProblem.USER_CAP_REACHED
            | VendorProblem.OTHER
        ):
            return AccountState.UNREACHABLE
        case _:
            assert_never(problem)


STATE_TEXT: Mapping[AccountState, str] = MappingProxyType(
    {
        AccountState.WORKING: "Connected.",
        AccountState.ADMIN_APPROVAL_NEEDED: (
            "Administrator approval needed. An administrator of your organisation must approve "
            "this app before it can read your calendar. It asks for these permissions: "
            "Calendars.Read, User.Read and offline_access."
        ),
        AccountState.BLOCKED: (
            "Blocked by Conditional Access. Your organisation's Conditional Access policy blocks "
            "this sign-in. Ask your administrator."
        ),
        AccountState.NEEDS_RECONNECT: (
            "Reconnect needed. Access was revoked, or the sign-in expired. For a Google app left "
            "in Testing mode, Google ends sign-ins after 7 days. Reconnect to continue."
        ),
        AccountState.UNREACHABLE: "Could not reach the vendor. Try again in a moment.",
    }
)
"""The plain explanation and next step for each state. Safe to show."""

_BUILTIN_STATE_TEXT: Mapping[AccountState, str] = MappingProxyType(
    {
        AccountState.ADMIN_APPROVAL_NEEDED: (
            "Administrator approval needed. An administrator of your organisation must approve "
            '"Meet Scribe" before it can read your calendar. It asks for these permissions: '
            "Calendars.Read, User.Read and offline_access. Ask your IT team to approve it, or "
            "connect with your own app registration."
        ),
        AccountState.NEEDS_RECONNECT: (
            "Reconnect needed. Access was revoked, or the sign-in expired. Reconnect to continue."
        ),
    }
)
"""The states of a built-in registration that read differently from `STATE_TEXT`."""

BUILTIN_MISSING_TEXT: Final = (
    "Reconnect needed. This build of Meet Scribe has no built-in registration for this account. "
    "Connect the account again with your own app registration. Its meetings are kept."
)


def state_text(state: AccountState, source: str = "own", *, builtin_missing: bool = False) -> str:
    """The text of an account's or a sign-in's state. `source` is its registration source;
    `builtin_missing`: this build has no built-in registration for its vendor."""
    if source != "builtin":
        return STATE_TEXT[state]
    if state is AccountState.NEEDS_RECONNECT and builtin_missing:
        return BUILTIN_MISSING_TEXT
    return _BUILTIN_STATE_TEXT.get(state, STATE_TEXT[state])


FAILURE_CODE: Mapping[AccountState, str] = MappingProxyType(
    {
        AccountState.ADMIN_APPROVAL_NEEDED: "admin_approval_needed",
        AccountState.BLOCKED: "blocked_by_policy",
        AccountState.NEEDS_RECONNECT: "reconnect_needed",
        AccountState.UNREACHABLE: "vendor_unreachable",
    }
)
"""The API error code of each failure state (design D8)."""
