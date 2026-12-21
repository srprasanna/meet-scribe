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
from typing import assert_never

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

FAILURE_CODE: Mapping[AccountState, str] = MappingProxyType(
    {
        AccountState.ADMIN_APPROVAL_NEEDED: "admin_approval_needed",
        AccountState.BLOCKED: "blocked_by_policy",
        AccountState.NEEDS_RECONNECT: "reconnect_needed",
        AccountState.UNREACHABLE: "vendor_unreachable",
    }
)
"""The API error code of each failure state (design D8)."""
