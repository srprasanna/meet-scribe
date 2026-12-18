"""Connecting calendar accounts: sign-in in the system browser with a loopback redirect (D4).

`begin_sign_in` checks the registration, starts the loopback listener, builds the vendor's
address and asks the browser to open it; a worker thread then waits for the redirect,
exchanges the code, and stores the account: its tokens (and client secret) in the vault first,
then its row. If anything of that fails, nothing from the attempt is kept. The same vendor and
address again is the same account: its tokens and registration are replaced and its state is
cleared to `working`.

Sign-ins are kept in memory, by a random id, while they wait and for `FINISHED_TTL` after they
end, so that the UI can read how they ended; at most `MAX_WAITING` wait at once and at most
`MAX_FINISHED` ended ones are kept.

Reading or writing a secret can wait for the user to unlock the keyring, so nothing here may be
called from the event loop. Logs hold the sign-in id and a code name only: never a token, a
secret, an address, a URL or vendor text.
"""

import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from secrets import token_urlsafe
from typing import Literal, Protocol
from uuid import uuid4

from scribe.core.calendar_states import FAILURE_CODE, state_for
from scribe.core.calendar_types import (
    AccountIdentity,
    AccountRecord,
    AccountState,
    StoredTokens,
    TokenResponse,
    VendorProblem,
)
from scribe.core.ports import (
    AccountVault,
    ChangeNotifier,
    CredentialsRejected,
    DataUnavailable,
    RedirectListener,
    StoreError,
    StoreLocked,
    StoreUnavailable,
    UrlOpener,
    Vault,
    VendorFailed,
    VendorUnreachable,
)
from scribe.core.providers import MissingFields
from scribe.core.registry import (
    MissingRegistration,
    ProviderKind,
    ProviderRegistry,
    Registration,
    UnknownVendor,
    VendorDeclaration,
    registration_for,
)

_log = logging.getLogger(__name__)

SIGN_IN_TIMEOUT_S = 600.0
"""The loopback address is open for at most 10 minutes."""
FINISHED_TTL = timedelta(minutes=10)
"""How long an ended sign-in can still be read."""
MAX_FINISHED = 32
MAX_WAITING = 8
"""A further sign-in cancels the oldest one still waiting."""
SECRET_MASK = "•" * 8
"""What `masked_registration` shows for a stored client secret: never any of it."""

# Registration field ids (the same as the calendar provider base's).
_CLIENT_ID = "client_id"
_AUTHORITY = "authority"
_CLIENT_SECRET = "client_secret"
# Used only to check a registration before a listener is started; never opened.
_PROBE_REDIRECT = "http://127.0.0.1/"

type SignInState = Literal["waiting", "done", "failed", "cancelled"]


class _Request(Protocol):
    @property
    def url(self) -> str: ...

    @property
    def verifier(self) -> str: ...

    @property
    def state(self) -> str: ...


class SignInProvider(Protocol):
    """What this service uses of a `CalendarProvider` (the core never imports one:
    the shell passes `make_provider`)."""

    def sign_in_request(self, registration: Registration, redirect_uri: str) -> _Request: ...

    def complete_sign_in(
        self, registration: Registration, code: str, verifier: str, redirect_uri: str
    ) -> tuple[AccountIdentity, TokenResponse]: ...


class AccountStore(Protocol):
    """What this service uses of the calendar store."""

    def add_account(
        self,
        *,
        vendor_id: str,
        address: str,
        display_name: str,
        client_id: str,
        authority: str | None,
        registration_source: Literal["own", "builtin"],
        now: datetime,
        account_id: str | None = None,
    ) -> AccountRecord: ...

    def get_account(self, account_id: str) -> AccountRecord | None: ...

    def find_account(self, vendor_id: str, address: str) -> AccountRecord | None: ...

    def set_state(self, account_id: str, state: AccountState, now: datetime) -> None: ...

    def set_signed_in(
        self,
        account_id: str,
        *,
        client_id: str,
        authority: str | None,
        registration_source: Literal["own", "builtin"],
        now: datetime,
    ) -> None: ...


@dataclass(frozen=True)
class SignInSession:
    """A started sign-in. `url` is for the user to open by hand when `opened` is False; it
    holds the state and the PKCE challenge, so it is left out of `repr`.
    """

    id: str
    url: str = field(repr=False)
    opened: bool


@dataclass(frozen=True)
class SignInStatus:
    """How a sign-in stands. `failure` is the state a failure shows as (its text is
    `STATE_TEXT[failure]`); `code` is the API error code of a failure or cancel.
    """

    state: SignInState
    account: AccountRecord | None = field(default=None, repr=False)
    failure: AccountState | None = None
    code: str | None = None


@dataclass(frozen=True)
class MaskedRegistration:
    """An account's registration as it may be shown: the client secret is `SECRET_MASK` when
    one is stored, else None.
    """

    client_id: str
    authority: str | None
    client_secret: str | None


class UnknownSignIn(Exception):
    def __init__(self) -> None:
        super().__init__("This sign-in is not known. It may have ended a while ago.")


class UnknownAccount(Exception):
    def __init__(self) -> None:
        super().__init__("This calendar account is not connected.")


class _Failed(Exception):
    """Ends a sign-in as failed with `code` (and `failure`)."""

    def __init__(self, code: str, failure: AccountState | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.failure = failure


# Sign-in failures that say something about the account (its access, or the network); any
# other ends the sign-in as `sign_in_failed`, with no account state.
_ACCOUNT_PROBLEMS = frozenset(
    {
        VendorProblem.ADMIN_CONSENT_REQUIRED,
        VendorProblem.BLOCKED_BY_POLICY,
        VendorProblem.ACCESS_REVOKED,
        VendorProblem.UNREACHABLE,
    }
)

_WAITING = SignInStatus("waiting")
_CANCELLED = SignInStatus("cancelled", code="sign_in_cancelled")
_TIMED_OUT = SignInStatus("failed", code="sign_in_timeout")


@dataclass(eq=False)
class _Session:
    id: str
    vendor: VendorDeclaration
    source: Literal["own", "builtin"]
    registration: Registration = field(repr=False)
    provider: SignInProvider = field(repr=False)
    listener: RedirectListener = field(repr=False)
    verifier: str = field(repr=False)
    redirect_uri: str = field(repr=False)
    status: SignInStatus = _WAITING
    committing: bool = False
    """The account is being stored: a cancel no longer stops it."""
    finished_at: datetime | None = None


def _start_daemon(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="calendar-sign-in", daemon=True).start()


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
        self._listener_factory = listener_factory
        self._start_worker = start_worker or _start_daemon
        self._lock = threading.Lock()
        self._sessions: dict[str, _Session] = {}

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

        listener = self._listener_factory(SIGN_IN_TIMEOUT_S)
        session_id = token_urlsafe(32)
        try:
            redirect_uri = listener.start()
            request = provider.sign_in_request(registration, redirect_uri)
            listener.expect_state(request.state)
            session = _Session(
                id=session_id,
                vendor=vendor,
                source=source,
                registration=registration,
                provider=provider,
                listener=listener,
                verifier=request.verifier,
                redirect_uri=redirect_uri,
            )
            with self._lock:
                self._prune()
                evicted = self._oldest_waiting_beyond(MAX_WAITING - 1)
                self._sessions[session_id] = session
            for old in evicted:
                self._cancel(old)
            self._start_worker(lambda: self._run(session))
        except BaseException:
            with self._lock:
                self._sessions.pop(session_id, None)
            listener.close()
            raise
        _log.debug("Calendar sign-in %s started.", session_id)
        return SignInSession(id=session_id, url=request.url, opened=self._open(request.url))

    def sign_in_status(self, session_id: str) -> SignInStatus:
        """Raises `UnknownSignIn` for an id never given or one that ended too long ago."""
        with self._lock:
            self._prune()
            session = self._sessions.get(session_id)
            if session is None:
                raise UnknownSignIn
            return session.status

    def cancel_sign_in(self, session_id: str) -> None:
        """Stop a waiting sign-in and close its loopback address. One that ended stays as it
        ended. Raises `UnknownSignIn`.
        """
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                raise UnknownSignIn
        self._cancel(session)

    def close(self) -> None:
        """Cancel every waiting sign-in and close its listener (the core is stopping)."""
        with self._lock:
            waiting = [s for s in self._sessions.values() if s.status.state == "waiting"]
        for session in waiting:
            self._cancel(session)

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

    # --- Sessions. ---

    def _cancel(self, session: _Session) -> None:
        with self._lock:
            if session.status.state != "waiting" or session.committing:
                return
            self._end(session, _CANCELLED)
        session.listener.cancel()
        session.listener.close()
        _log.debug("Calendar sign-in %s cancelled.", session.id)

    def _end(self, session: _Session, status: SignInStatus) -> None:
        """Under the lock."""
        session.status = status
        session.finished_at = self._clock()

    def _finish(self, session: _Session, status: SignInStatus) -> bool:
        """End a sign-in unless it already ended (a cancel wins over a later result)."""
        with self._lock:
            if session.status.state != "waiting":
                return False
            self._end(session, status)
        _log.info("Calendar sign-in %s ended: %s.", session.id, status.code or status.state)
        return True

    def _prune(self) -> None:
        """Under the lock: drop ended sign-ins past `FINISHED_TTL`, then the oldest beyond
        `MAX_FINISHED`.
        """
        now = self._clock()
        ended = [s for s in self._sessions.values() if s.finished_at is not None]
        for session in ended:
            assert session.finished_at is not None
            if now - session.finished_at > FINISHED_TTL:
                del self._sessions[session.id]
        ended = [s for s in self._sessions.values() if s.finished_at is not None]
        for session in ended[: max(0, len(ended) - MAX_FINISHED)]:
            del self._sessions[session.id]

    def _oldest_waiting_beyond(self, limit: int) -> list[_Session]:
        """Under the lock."""
        waiting = [s for s in self._sessions.values() if s.status.state == "waiting"]
        return waiting[: max(0, len(waiting) - limit)]

    def _open(self, url: str) -> bool:
        try:
            self._opener.open(url)
        except OSError, ValueError:
            _log.info("The browser could not be opened for a calendar sign-in.")
            return False
        return True

    # --- The worker. ---

    def _run(self, session: _Session) -> None:
        """Wait for the redirect, then finish the sign-in. Never raises; always closes."""
        try:
            try:
                result = session.listener.wait()
            finally:
                session.listener.close()
            match result.outcome:
                case "code" if result.code:
                    self._complete(session, result.code)
                case "denied":
                    self._finish(session, _CANCELLED)
                case "timeout":
                    self._finish(session, _TIMED_OUT)
                case _:
                    self._finish(session, _CANCELLED)
        except BaseException as error:  # a thread must not print a traceback
            _log.warning("Calendar sign-in %s failed: %s.", session.id, type(error).__name__)
            self._finish(session, SignInStatus("failed", code="sign_in_failed"))

    def _complete(self, session: _Session, code: str) -> None:
        try:
            identity, tokens = session.provider.complete_sign_in(
                session.registration, code, session.verifier, session.redirect_uri
            )
        except (CredentialsRejected, VendorUnreachable, VendorFailed) as error:
            problem = error.problem or VendorProblem.OTHER
            if problem in _ACCOUNT_PROBLEMS:
                failure = state_for(problem)
                status = SignInStatus("failed", None, failure, FAILURE_CODE[failure])
            else:
                # Most often a client ID or secret the vendor does not accept: not a state of an
                # account, and not the network.
                status = SignInStatus("failed", code="sign_in_failed")
            self._finish(session, status)
            return
        with self._lock:
            if session.status.state != "waiting":
                return  # cancelled while the code was exchanged: nothing is stored
            session.committing = True
        try:
            account = self._connect(session, identity, tokens)
        except _Failed as failed:
            status = SignInStatus("failed", None, failed.failure, failed.code)
        except StoreError as error:
            status = SignInStatus("failed", code=_store_code(error))
        except DataUnavailable:
            status = SignInStatus("failed", code="data_unavailable")
        else:
            status = SignInStatus("done", account)
        with self._lock:
            self._end(session, status)
        _log.info("Calendar sign-in %s ended: %s.", session.id, status.code or status.state)
        if status.account is not None:
            self._announce(status.account.id)

    def _connect(
        self, session: _Session, identity: AccountIdentity, tokens: TokenResponse
    ) -> AccountRecord:
        address = identity.address.strip()
        if not address:
            raise _Failed("sign_in_failed")
        existing = self._store.find_account(session.vendor.id, address)
        if existing is None:
            added = self._add(session, address, identity.display_name.strip(), tokens)
            if added is not None:
                return added
            # Another sign-in added the same account meanwhile.
            existing = self._store.find_account(session.vendor.id, address)
            if existing is None:
                raise _Failed("sign_in_failed")
        return self._replace(session, existing, tokens)

    def _add(
        self, session: _Session, address: str, display_name: str, tokens: TokenResponse
    ) -> AccountRecord | None:
        """A new account: its secrets, then its row. Nothing is kept if either fails. None if
        the row exists already (the secrets are then removed again)."""
        account_id = uuid4().hex
        values = session.registration.values
        added: AccountRecord | None = None
        try:
            self._write_secrets(account_id, session.registration, tokens, tokens.refresh_token)
            try:
                added = self._store.add_account(
                    account_id=account_id,
                    vendor_id=session.vendor.id,
                    address=address,
                    display_name=display_name or address,
                    client_id=values[_CLIENT_ID],
                    authority=values.get(_AUTHORITY),
                    registration_source=session.source,
                    now=self._clock(),
                )
            except Exception:
                if self._store.find_account(session.vendor.id, address) is None:
                    raise
        finally:
            if added is None:
                self._discard(account_id)
        return added

    def _replace(
        self, session: _Session, existing: AccountRecord, tokens: TokenResponse
    ) -> AccountRecord:
        """The same account again: new secrets, then its new registration and state `working`
        in one write.

        If any step fails, the account's previous client secret and tokens are written back
        (its row is changed only by the last step, so it is as it was). If they cannot be, or
        there were none, the account is set to `needsReconnect`. The error is then raised.
        """
        previous_secret = self._secrets.client_secret(existing.id)
        previous = self._secrets.tokens(existing.id)
        refresh = tokens.refresh_token or (previous.refresh_token if previous else None)
        if not refresh:
            raise _Failed("sign_in_failed")
        values = session.registration.values
        try:
            self._write_secrets(existing.id, session.registration, tokens, refresh)
            self._store.set_signed_in(
                existing.id,
                client_id=values[_CLIENT_ID],
                authority=values.get(_AUTHORITY),
                registration_source=session.source,
                now=self._clock(),
            )
        except Exception as error:
            _log.warning(
                "Calendar sign-in %s could not update its account: %s.",
                session.id,
                type(error).__name__,
            )
            self._restore(session.id, existing.id, previous_secret, previous)
            raise
        account = self._store.get_account(existing.id)
        if account is None:  # removed meanwhile
            raise _Failed("sign_in_failed")
        return account

    def _restore(
        self,
        session_id: str,
        account_id: str,
        secret: str | None,
        tokens: StoredTokens | None,
    ) -> None:
        """Write back an account's previous secrets, else mark it `needsReconnect`. Never
        raises."""
        if tokens is not None:
            try:
                self._secrets.save_client_secret(account_id, secret)
                self._secrets.save_tokens(account_id, tokens)
                return
            except Exception as error:
                _log.warning(
                    "Calendar sign-in %s could not restore the account: %s.",
                    session_id,
                    type(error).__name__,
                )
        try:
            self._store.set_state(account_id, AccountState.NEEDS_RECONNECT, self._clock())
        except Exception as error:
            _log.warning(
                "Calendar sign-in %s could not mark the account: %s.",
                session_id,
                type(error).__name__,
            )

    def _write_secrets(
        self,
        account_id: str,
        registration: Registration,
        tokens: TokenResponse,
        refresh: str | None,
    ) -> None:
        """`refresh` is the refresh token to keep: the new one, else the account's old one."""
        if not refresh:
            # Without one the account would stop working within the hour.
            raise _Failed("sign_in_failed")
        self._secrets.save_client_secret(account_id, registration.values.get(_CLIENT_SECRET))
        self._secrets.save_tokens(
            account_id,
            StoredTokens(
                access_token=tokens.access_token,
                refresh_token=refresh,
                expires_at=tokens.expires_at,
            ),
        )

    def _discard(self, account_id: str) -> None:
        """Remove what an attempt wrote to the vault. Never raises."""
        try:
            self._secrets.remove_all(account_id)
        except Exception as error:
            _log.warning(
                "A calendar sign-in's stored values could not all be removed: %s.",
                type(error).__name__,
            )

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


def _store_code(error: StoreError) -> str:
    if isinstance(error, StoreLocked):
        return "store_locked"
    if isinstance(error, StoreUnavailable):
        return "store_unavailable"
    return "store_failed"
