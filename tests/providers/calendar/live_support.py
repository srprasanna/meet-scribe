"""What the live tests and the fixture recorder share: which environment variables hold the
credentials, and how a real provider is built from them without any sign-in.

Nothing here prints or logs a value. `describe_missing` names variables, never contents.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx2

from scribe.core.calendar_types import AccountRecord, AccountState, StoredTokens
from scribe.core.registry import Registration
from scribe.providers.calendar.base import AUTHORITY, CLIENT_ID, CLIENT_SECRET, CalendarProvider
from scribe.providers.calendar.google import GoogleCalendar
from scribe.providers.calendar.microsoft import MicrosoftCalendar

ACCOUNT_ID = "live-recorder-account"

# vendor -> (required variables, optional variables)
ENV_VARS: Mapping[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "microsoft": (
        ("SCRIBE_LIVE_MS_CLIENT_ID", "SCRIBE_LIVE_MS_REFRESH_TOKEN"),
        ("SCRIBE_LIVE_MS_AUTHORITY",),
    ),
    "google": (
        (
            "SCRIBE_LIVE_GOOGLE_CLIENT_ID",
            "SCRIBE_LIVE_GOOGLE_CLIENT_SECRET",
            "SCRIBE_LIVE_GOOGLE_REFRESH_TOKEN",
        ),
        (),
    ),
}


@dataclass(frozen=True)
class LiveCredentials:
    vendor: str
    registration: Registration = field(repr=False)
    refresh_token: str = field(repr=False)


def describe_missing(vendor: str, env: Mapping[str, str]) -> list[str]:
    """Names of the required variables that are unset or blank."""
    return [name for name in ENV_VARS[vendor][0] if not env.get(name, "").strip()]


def credentials_from_env(vendor: str, env: Mapping[str, str]) -> LiveCredentials | None:
    """The vendor's credentials, or None when a required variable is missing."""
    if describe_missing(vendor, env):
        return None
    get = lambda name: env[name].strip()  # noqa: E731
    if vendor == "microsoft":
        values = {CLIENT_ID: get("SCRIBE_LIVE_MS_CLIENT_ID")}
        if env.get("SCRIBE_LIVE_MS_AUTHORITY", "").strip():
            values[AUTHORITY] = get("SCRIBE_LIVE_MS_AUTHORITY")
        return LiveCredentials(vendor, Registration(values), get("SCRIBE_LIVE_MS_REFRESH_TOKEN"))
    values = {
        CLIENT_ID: get("SCRIBE_LIVE_GOOGLE_CLIENT_ID"),
        CLIENT_SECRET: get("SCRIBE_LIVE_GOOGLE_CLIENT_SECRET"),
    }
    return LiveCredentials(vendor, Registration(values), get("SCRIBE_LIVE_GOOGLE_REFRESH_TOKEN"))


class MemorySecrets:
    """`AccountSecrets` in memory: the refresh token, any token the provider refreshes to, and
    the client secret. Never persisted."""

    def __init__(self, credentials: LiveCredentials) -> None:
        self.stored: dict[str, StoredTokens] = {
            ACCOUNT_ID: StoredTokens(None, credentials.refresh_token, None)
        }
        self._client_secret = credentials.registration.values.get(CLIENT_SECRET)

    def tokens(self, account_id: str) -> StoredTokens | None:
        return self.stored.get(account_id)

    def save_tokens(self, account_id: str, tokens: StoredTokens) -> None:
        self.stored[account_id] = tokens

    def client_secret(self, account_id: str) -> str | None:
        return self._client_secret if account_id == ACCOUNT_ID else None


@dataclass
class LiveProvider:
    provider: CalendarProvider
    account: AccountRecord
    secrets: MemorySecrets
    http: httpx2.Client


def build_provider(
    credentials: LiveCredentials,
    *,
    transport: httpx2.BaseTransport | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> LiveProvider:
    """A real provider whose only stored secret is the refresh token, so the first call
    refreshes (no sign-in). `transport` is for tests; leave it out for the real network."""
    http = httpx2.Client(transport=transport) if transport else httpx2.Client()
    secrets = MemorySecrets(credentials)
    provider: CalendarProvider
    if credentials.vendor == "microsoft":
        provider = MicrosoftCalendar(http, secrets, clock)
    else:
        provider = GoogleCalendar(http, secrets, clock)
    now = clock()
    account = AccountRecord(
        id=ACCOUNT_ID,
        vendor_id=credentials.vendor,
        address="live@example.com",
        display_name="Live",
        client_id=credentials.registration.values[CLIENT_ID],
        authority=credentials.registration.values.get(AUTHORITY),
        registration_source="own",
        state=AccountState.WORKING,
        state_changed_at=now,
        last_sync_at=None,
        removing=False,
    )
    return LiveProvider(provider, account, secrets, http)
