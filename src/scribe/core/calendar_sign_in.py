"""Calendar sign-ins waiting for the browser's redirect (design D4).

`SignIns` keeps each started sign-in in memory, by a random id, while it waits and for
`FINISHED_TTL` after it ends, so that the UI can read how it ended; at most `MAX_WAITING` wait at
once and at most `MAX_FINISHED` ended ones are kept. A worker per sign-in waits for the redirect,
exchanges the code, and hands the result to the `commit` it was given, which stores the account.

Logs hold the sign-in id and a code name only: never a token, a secret, an address, a URL or
vendor text.
"""

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from secrets import token_urlsafe
from typing import Literal, Protocol

from scribe.core.calendar_states import FAILURE_CODE, state_for
from scribe.core.calendar_types import (
    AccountIdentity,
    AccountRecord,
    AccountState,
    TokenResponse,
    VendorProblem,
)
from scribe.core.ports import (
    CredentialsRejected,
    DataBeingReplaced,
    DataUnavailable,
    RedirectListener,
    StoreError,
    StoreLocked,
    StoreUnavailable,
    VendorFailed,
    VendorUnreachable,
)
from scribe.core.registry import Registration, VendorDeclaration

_log = logging.getLogger(__name__)

SIGN_IN_TIMEOUT_S = 600.0
"""The loopback address is open for at most 10 minutes."""
FINISHED_TTL = timedelta(minutes=10)
"""How long an ended sign-in can still be read."""
MAX_FINISHED = 32
MAX_WAITING = 8
"""A further sign-in cancels the oldest one still waiting."""

type SignInState = Literal["waiting", "done", "failed", "cancelled"]


class SignInRequestLike(Protocol):
    @property
    def url(self) -> str: ...

    @property
    def verifier(self) -> str: ...

    @property
    def state(self) -> str: ...


class SignInProvider(Protocol):
    """What a sign-in uses of a `CalendarProvider` (the core never imports one: the shell
    passes `make_provider`)."""

    def sign_in_request(
        self, registration: Registration, redirect_uri: str
    ) -> SignInRequestLike: ...

    def complete_sign_in(
        self, registration: Registration, code: str, verifier: str, redirect_uri: str
    ) -> tuple[AccountIdentity, TokenResponse]: ...

    def redirect_problem(
        self, error: str | None, subcode: str | None, description: str | None = None
    ) -> VendorProblem | None:
        """None: the user cancelled at the vendor."""
        ...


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
    `state_text(failure, source)`, `source` being the registration signed in with; a
    `sign_in_failed` reads differently by it too); `code` is the API error code of a failure or
    cancel.
    """

    state: SignInState
    account: AccountRecord | None = field(default=None, repr=False)
    failure: AccountState | None = None
    code: str | None = None
    source: Literal["own", "builtin"] = "own"


class UnknownSignIn(Exception):
    def __init__(self) -> None:
        super().__init__("This sign-in is not known. It may have ended a while ago.")


class SignInFailed(Exception):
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
class PendingSignIn:
    """A sign-in in memory. `account_id` is the account a reconnect is for (None: any)."""

    id: str
    vendor: VendorDeclaration
    source: Literal["own", "builtin"]
    registration: Registration = field(repr=False)
    provider: SignInProvider = field(repr=False)
    listener: RedirectListener = field(repr=False)
    verifier: str = field(repr=False)
    redirect_uri: str = field(repr=False)
    account_id: str | None = None
    status: SignInStatus = _WAITING
    committing: bool = False
    """The account is being stored: a cancel no longer stops it."""
    finished_at: datetime | None = None


type Commit = Callable[[PendingSignIn, AccountIdentity, TokenResponse], AccountRecord]
"""Store a signed-in account. Raises `SignInFailed`, `StoreError`, `DataUnavailable` or
`DataBeingReplaced`."""


def start_daemon(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="calendar-sign-in", daemon=True).start()


class SignIns:
    """The sign-ins of one `CalendarAccountService`."""

    def __init__(
        self,
        clock: Callable[[], datetime],
        listener_factory: Callable[[float], RedirectListener],
        start_worker: Callable[[Callable[[], None]], None],
        commit: Commit,
        announce: Callable[[str], None],
    ) -> None:
        """`commit` stores the account of a sign-in that succeeded at the vendor; `announce`
        is then called with its id, outside every lock.
        """
        self._clock = clock
        self._listener_factory = listener_factory
        self._start_worker = start_worker
        self._commit = commit
        self._announce = announce
        self._lock = threading.Lock()
        self.sessions: dict[str, PendingSignIn] = {}

    def start(
        self,
        vendor: VendorDeclaration,
        source: Literal["own", "builtin"],
        registration: Registration,
        provider: SignInProvider,
        account_id: str | None = None,
    ) -> tuple[str, SignInRequestLike]:
        """Start the listener and the worker. Returns the sign-in id and the vendor's request."""
        listener = self._listener_factory(SIGN_IN_TIMEOUT_S)
        session_id = token_urlsafe(32)
        try:
            redirect_uri = listener.start()
            request = provider.sign_in_request(registration, redirect_uri)
            listener.expect_state(request.state)
            session = PendingSignIn(
                id=session_id,
                vendor=vendor,
                source=source,
                registration=registration,
                provider=provider,
                listener=listener,
                verifier=request.verifier,
                redirect_uri=redirect_uri,
                account_id=account_id,
            )
            with self._lock:
                self._prune()
                evicted = self._oldest_waiting_beyond(MAX_WAITING - 1)
                self.sessions[session_id] = session
            for old in evicted:
                self._cancel(old)
            self._start_worker(lambda: self._run(session))
        except BaseException:
            with self._lock:
                self.sessions.pop(session_id, None)
            listener.close()
            raise
        _log.debug("Calendar sign-in %s started.", session_id)
        return session_id, request

    def status(self, session_id: str) -> SignInStatus:
        """Raises `UnknownSignIn` for an id never given or one that ended too long ago."""
        with self._lock:
            self._prune()
            session = self.sessions.get(session_id)
            if session is None:
                raise UnknownSignIn
            return session.status

    def cancel(self, session_id: str) -> None:
        """Stop a waiting sign-in and close its loopback address. Raises `UnknownSignIn`."""
        with self._lock:
            session = self.sessions.get(session_id)
            if session is None:
                raise UnknownSignIn
        self._cancel(session)

    def close(self) -> None:
        """Cancel every waiting sign-in and close its listener."""
        with self._lock:
            waiting = [s for s in self.sessions.values() if s.status.state == "waiting"]
        for session in waiting:
            self._cancel(session)

    # --- Sessions. ---

    def _cancel(self, session: PendingSignIn) -> None:
        with self._lock:
            if session.status.state != "waiting" or session.committing:
                return
            self._end(session, _CANCELLED)
        session.listener.cancel()
        session.listener.close()
        _log.debug("Calendar sign-in %s cancelled.", session.id)

    def _end(self, session: PendingSignIn, status: SignInStatus) -> None:
        """Under the lock."""
        session.status = status
        session.finished_at = self._clock()

    def _finish(self, session: PendingSignIn, status: SignInStatus) -> bool:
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
        ended = [s for s in self.sessions.values() if s.finished_at is not None]
        for session in ended:
            assert session.finished_at is not None
            if now - session.finished_at > FINISHED_TTL:
                del self.sessions[session.id]
        ended = [s for s in self.sessions.values() if s.finished_at is not None]
        for session in ended[: max(0, len(ended) - MAX_FINISHED)]:
            del self.sessions[session.id]

    def _oldest_waiting_beyond(self, limit: int) -> list[PendingSignIn]:
        """Under the lock."""
        waiting = [s for s in self.sessions.values() if s.status.state == "waiting"]
        return waiting[: max(0, len(waiting) - limit)]

    # --- The worker. ---

    def _run(self, session: PendingSignIn) -> None:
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
                    problem = session.provider.redirect_problem(
                        result.error, result.error_subcode, result.error_description
                    )
                    self._finish(
                        session, _CANCELLED if problem is None else _failed(problem, session.source)
                    )
                case "timeout":
                    self._finish(session, _TIMED_OUT)
                case _:
                    self._finish(session, _CANCELLED)
        except BaseException as error:  # a thread must not print a traceback
            _log.warning("Calendar sign-in %s failed: %s.", session.id, type(error).__name__)
            self._finish(
                session, SignInStatus("failed", code="sign_in_failed", source=session.source)
            )

    def _complete(self, session: PendingSignIn, code: str) -> None:
        try:
            identity, tokens = session.provider.complete_sign_in(
                session.registration, code, session.verifier, session.redirect_uri
            )
        except (CredentialsRejected, VendorUnreachable, VendorFailed) as error:
            problem = error.problem or VendorProblem.OTHER
            self._finish(session, _failed(problem, session.source))
            return
        with self._lock:
            if session.status.state != "waiting":
                return  # cancelled while the code was exchanged: nothing is stored
            session.committing = True
        try:
            account = self._commit(session, identity, tokens)
        except SignInFailed as failed:
            status = SignInStatus("failed", None, failed.failure, failed.code, session.source)
        except StoreError as error:
            status = SignInStatus("failed", code=store_code(error))
        except DataUnavailable, DataBeingReplaced:
            # Being replaced: what was signed in to must not be written into the new data.
            status = SignInStatus("failed", code="data_unavailable")
        else:
            status = SignInStatus("done", account)
        with self._lock:
            self._end(session, status)
        _log.info("Calendar sign-in %s ended: %s.", session.id, status.code or status.state)
        if status.account is not None:
            self._announce(status.account.id)


def _failed(problem: VendorProblem, source: Literal["own", "builtin"]) -> SignInStatus:
    """A sign-in the vendor ended with `problem` (at the code exchange or on the redirect)."""
    if problem in _ACCOUNT_PROBLEMS:
        failure = state_for(problem)
        return SignInStatus("failed", None, failure, FAILURE_CODE[failure], source)
    if problem is VendorProblem.USER_CAP_REACHED and source == "builtin":
        return SignInStatus("failed", code="registration_full", source=source)
    # Most often a client ID or secret the vendor does not accept: not a state of an account,
    # and not the network.
    return SignInStatus("failed", code="sign_in_failed", source=source)


def store_code(error: StoreError) -> str:
    """The API error code of a credential store failure."""
    if isinstance(error, StoreLocked):
        return "store_locked"
    if isinstance(error, StoreUnavailable):
        return "store_unavailable"
    return "store_failed"
