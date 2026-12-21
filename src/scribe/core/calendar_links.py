"""Fixed addresses the core opens for the calendar feature.

The UI holds the same setup-guide address in `ui/src/calendar/links.ts`, and a test fails if the
two differ. The route that opens it takes no address: the core opens only this one.
"""

from typing import Final

SETUP_GUIDE_URL: Final = (
    "https://github.com/srprasanna/meet-scribe/blob/main/docs/calendar-setup.md"
)
"""The repository's calendar setup guide (design D11), opened in the system browser."""
