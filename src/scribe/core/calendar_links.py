"""Fixed addresses of the calendar feature.

The UI holds the same setup-guide address in `ui/src/calendar/links.ts`, and a test fails if the
two differ. The route that opens it takes no address: the core opens only this one.
"""

from typing import Final

SETUP_GUIDE_URL: Final = (
    "https://github.com/srprasanna/meet-scribe/blob/main/docs/calendar-setup.md"
)
"""The repository's calendar setup guide (design D11), opened in the system browser."""

PRIVACY_URL: Final = "https://github.com/srprasanna/meet-scribe/blob/main/PRIVACY.md"
"""The privacy policy's stable public address, for the privacy-policy fields of the Microsoft
and Google app registrations."""
