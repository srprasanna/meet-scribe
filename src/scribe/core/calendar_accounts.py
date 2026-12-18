"""Connecting calendar accounts: sign-in in the system browser with a loopback redirect (D4).

`begin_sign_in` checks the registration, starts the loopback listener, builds the vendor's
address and asks the browser to open it; a worker thread then waits for the redirect,
exchanges the code, and stores the account: its tokens (and client secret) in the vault first,
then its row. If anything of that fails, nothing from the attempt is kept. The same vendor and
address again is the same account: its tokens and registration are replaced and its state is
cleared to `working`.

The sign-ins themselves are in `calendar_sign_in`, and storing an account in
`calendar_account_writes`; this module is the service the server uses.

Reading or writing a secret can wait for the user to unlock the keyring, so nothing here may be
called from the event loop. Logs hold the sign-in id and a code name only: never a token, a
secret, an address, a URL or vendor text.
"""

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime

from scribe.core.calendar_account_writes import AccountStore, AccountWriter
from scribe.core.calendar_sign_in import (
    FINISHED_TTL,
    MAX_FINISHED,
    MAX_WAITING,
    SIGN_IN_TIMEOUT_S,
    PendingSignIn,
    SignInFailed,
    SignInProvider,
    SignIns,
    SignInSession,
    SignInState,
    SignInStatus,
    UnknownSignIn,
    start_daemon,
)
from scribe.core.calendar_types import AccountIdentity, AccountRecord, TokenResponse
from scribe.core.ports import (
    AccountVault,
    ChangeNotifier,
    RedirectListener,
    StoreUnavailable,
    UrlOpener,
    Vault,
)
from scribe.core.providers import MissingFields
from scribe.core.registry import (
    MissingRegistration,
    ProviderKind,
    ProviderRegistry,
    UnknownVendor,
    VendorDeclaration,
    registration_for,
)

__all__ = [
    "FINISHED_TTL",
    "MAX_FINISHED",
    "MAX_WAITING",
    "SECRET_MASK",
    "SIGN_IN_TIMEOUT_S",
    "AccountStore",
    "CalendarAccountService",
    "MaskedRegistration",
    "SignInProvider",
    "SignInSession",
    "SignInState",
    "SignInStatus",
    "UnknownAccount",
    "UnknownSignIn",
]

_log = logging.getLogger(__name__)

SECRET_MASK = "•" * 8
"""What `masked_registration` shows for a stored client secret: never any of it."""

# Used only to check a registration before a listener is started; never opened.
_PROBE_REDIRECT = "http://127.0.0.1/"


@dataclass(frozen=True)
class MaskedRegistration:
    """An account's registration as it may be shown: the client secret is `SECRET_MASK` when
    one is stored, else None.
    """

    client_id: str
    authority: str | None
    client_secret: str | None


class UnknownAccount(Exception):
    def __init__(self) -> None:
        super().__init__("This calendar account is not connected.")


class CalendarAccountService:
    """Calendar accounts: sign-in (this task), later reconnect, remove and calendar choice."""

    def __init__(
        self,
        registry: ProviderRegistry,
        store: AccountStore,
        secrets: AccountVault,
        vault: Vault,
        opener: UrlOpener,
        make_provider: Callable[[VendorDeclaration], SignInProvider],
        notifier: ChangeNotifier,
        clock: Callable[[], datetime],
        trigger_sync: Callable[[str | None], None],
        *,
        listener_factory: Callable[[float], RedirectListener],
        start_worker: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        """`listener_factory(timeout_s)` makes an unstarted loopback listener. `start_worker`
        runs a sign-in's worker; by default on a daemon thread (tests may queue it instead).
        """
        self._registry = registry
        self._store = store
        self._secrets = secrets
        self._vault = vault
        self._opener = opener
        self._make_provider = make_provider
        self._notifier = notifier
        self._clock = clock
        self._trigger_sync = trigger_sync
        self._writer = AccountWriter(store, secrets, clock)
        self._sign_ins = SignIns(
            clock,
            listener_factory,
            start_worker or start_daemon,
            self._connect,
            self._announce,
        )

    @property
    def _sessions(self) -> dict[str, PendingSignIn]:
        """The sign-ins kept in memory (for tests)."""
        return self._sign_ins.sessions

    # --- Sign-in. ---

    def begin_sign_in(self, vendor_id: str, values: Mapping[str, str]) -> SignInSession:
        """Start a sign-in and ask the browser to open the vendor's page.

        Raises `UnknownVendor`, `MissingFields`, `InvalidRegistration` (a value the vendor
        refuses) or `StoreError` (no usable credential store), each before anything is
        started. A browser that does not open is not an error: `opened` is then False.
        """
        vendor = self._registry.get(vendor_id)
        if vendor is None or vendor.kind is not ProviderKind.CALENDAR or vendor.sign_in is None:
            raise UnknownVendor
        cleaned = {key: value.strip() for key, value in values.items() if value.strip()}
        try:
            registration, source = registration_for(vendor, cleaned)
        except MissingRegistration as missing:
            raise MissingFields(missing.fields) from None
        problem = self._vault.problem()
        if problem is not None:
            raise StoreUnavailable(problem)
        provider = self._make_provider(vendor)
        # The vendor checks the registration while building its address: done once here, so
        # that a value it refuses is reported before a port is opened.
        provider.sign_in_request(registration, _PROBE_REDIRECT)
        session_id, request = self._sign_ins.start(vendor, source, registration, provider)
        return SignInSession(id=session_id, url=request.url, opened=self._open(request.url))

    def sign_in_status(self, session_id: str) -> SignInStatus:
        """Raises `UnknownSignIn` for an id never given or one that ended too long ago."""
        return self._sign_ins.status(session_id)

    def cancel_sign_in(self, session_id: str) -> None:
        """Stop a waiting sign-in and close its loopback address. One that ended stays as it
        ended. Raises `UnknownSignIn`.
        """
        self._sign_ins.cancel(session_id)

    def close(self) -> None:
        """Cancel every waiting sign-in and close its listener (the core is stopping)."""
        self._sign_ins.close()

    def masked_registration(self, account_id: str) -> MaskedRegistration:
        """The account's client ID and authority as stored; whether it has a client secret."""
        account = self._store.get_account(account_id)
        if account is None:
            raise UnknownAccount
        stored = self._secrets.client_secret(account.id)
        return MaskedRegistration(
            client_id=account.client_id,
            authority=account.authority,
            client_secret=SECRET_MASK if stored else None,
        )

    # --- Helpers. ---

    def _open(self, url: str) -> bool:
        try:
            self._opener.open(url)
        except OSError, ValueError:
            _log.info("The browser could not be opened for a calendar sign-in.")
            return False
        return True

    def _connect(
        self, session: PendingSignIn, identity: AccountIdentity, tokens: TokenResponse
    ) -> AccountRecord:
        """Store the account a sign-in signed in to (the sign-in's `commit`)."""
        address = identity.address.strip()
        if not address:
            raise SignInFailed("sign_in_failed")
        existing = self._store.find_account(session.vendor.id, address)
        if existing is None:
            added = self._writer.add(session, address, identity.display_name.strip(), tokens)
            if added is not None:
                return added
            # Another sign-in added the same account meanwhile.
            existing = self._store.find_account(session.vendor.id, address)
            if existing is None:
                raise SignInFailed("sign_in_failed")
        return self._writer.replace(session, existing, tokens)

    def _announce(self, account_id: str) -> None:
        """Tell the UI and start a sync. Their failures do not undo the account."""
        try:
            self._notifier.notify("accounts")
        except Exception as error:
            _log.warning("Accounts change was not announced: %s.", type(error).__name__)
        try:
            self._trigger_sync(account_id)
        except Exception as error:
            _log.warning("A sync was not started after sign-in: %s.", type(error).__name__)
