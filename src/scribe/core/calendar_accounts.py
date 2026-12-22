"""Connecting calendar accounts: sign-in in the system browser with a loopback redirect (D4).

`begin_sign_in` checks the registration, starts the loopback listener, builds the vendor's
address and asks the browser to open it; a worker thread then waits for the redirect,
exchanges the code, and stores the account: its tokens (and client secret) in the vault first,
then its row. If anything of that fails, nothing from the attempt is kept. The same vendor and
address again is the same account: its tokens and registration are replaced and its state is
cleared to `working`.

`reconnect` signs in to a connected account again with its own registration; it completes only
for the same address, else it ends as `different_account` with nothing changed. `remove` marks
the account `removing`, deletes its three vault entries, then its rows (its watched calendars,
its sources and the meetings only it supplied); if any step fails the account stays listed and
`removing`, and removing it again (or `finish_removals` at startup) finishes the job.
`calendars` reads an account's calendars from the vendor and keeps the stored list in step;
`watch` chooses which are synced.

Reconnecting, removing and writing an account's calendars take the account's lock, which token
refreshes take too (`account_locks`), so that they never interleave: a removal waits for a
refresh under way, and an account whose removal began is refreshed no more. The order of locks is
in `ProviderService.paused`.

The sign-ins themselves are in `calendar_sign_in`, and storing an account in
`calendar_account_writes`; this module is the service the server uses.

Reading or writing a secret can wait for the user to unlock the keyring, so nothing here may be
called from the event loop. Logs hold the sign-in id and a code name only: never a token, a
secret, an address, a URL or vendor text.
"""

import logging
import threading
from collections.abc import Callable, Collection, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol

from scribe.core.account_locks import ACCOUNT_LOCKS, AccountLocks
from scribe.core.builtin_registrations import BuiltinRegistrations
from scribe.core.calendar_account_writes import (
    AUTHORITY,
    CLIENT_ID,
    CLIENT_SECRET,
    AccountStore,
    AccountWriter,
)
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
from scribe.core.calendar_states import state_for, state_text
from scribe.core.calendar_types import (
    AccountIdentity,
    AccountRecord,
    AccountState,
    CalendarInfo,
    TokenResponse,
    VendorProblem,
    WatchedCalendar,
)
from scribe.core.ports import (
    AccountVault,
    ChangeArea,
    ChangeNotifier,
    CredentialsRejected,
    DataBeingReplaced,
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
    InvalidRegistration,
    MissingRegistration,
    ProviderKind,
    ProviderRegistry,
    UnknownVendor,
    VendorDeclaration,
    registration_for,
)
from scribe.core.text_checks import has_hidden_characters as _hidden

__all__ = [
    "FINISHED_TTL",
    "MAX_FINISHED",
    "MAX_WAITING",
    "SECRET_MASK",
    "SIGN_IN_TIMEOUT_S",
    "AccountStore",
    "AccountView",
    "CalendarAccountProvider",
    "CalendarAccountService",
    "ManagedAccountStore",
    "MaskedRegistration",
    "SignInProvider",
    "SignInSession",
    "SignInState",
    "SignInStatus",
    "SignInUnavailable",
    "UnknownAccount",
    "UnknownSignIn",
    "mask_client_secret",
]

_log = logging.getLogger(__name__)

SECRET_MASK = "•" * 8
"""What `masked_registration` shows for a stored client secret too short to show any of."""
_SHOWN_FROM = 12
"""A client secret at least this long shows its last 4 characters (as the vault's mask)."""

MAX_REGISTRATION_VALUES = 16
MAX_REGISTRATION_KEY = 64
MAX_REGISTRATION_VALUE = 2048
_TOO_MANY = "Too many app registration values were sent."
_VALUES_WITH_BUILTIN = (
    "Values were sent with the built-in registration. Choose your own app registration to use them."
)
_UNUSABLE = "An app registration value is too long or holds characters that cannot be used."


def mask_client_secret(secret: str) -> str:
    """A client secret as it may be shown: `••••` and its last 4 characters, or `SECRET_MASK`
    when it is shorter than 12 (so that a short secret is never shown in large part) or its
    last 4 hold a character that is invisible or reorders text."""
    tail = secret[-4:]
    if len(secret) >= _SHOWN_FROM and not _hidden(tail):
        return "•" * 4 + tail
    return SECRET_MASK


def checked_registration_values(values: Mapping[str, str]) -> dict[str, str]:
    """The values with surrounding whitespace removed and blank ones dropped. Raises
    `InvalidRegistration` (a fixed message, never a value) for more than 16 values, a key over
    64 or a value over 2048 characters, or one holding a control, format or separator
    character (a newline, a bidi override, a zero-width space)."""
    if len(values) > MAX_REGISTRATION_VALUES:
        raise InvalidRegistration(_TOO_MANY)
    cleaned: dict[str, str] = {}
    for key, raw in values.items():
        value = raw.strip()
        if (
            len(key) > MAX_REGISTRATION_KEY
            or len(value) > MAX_REGISTRATION_VALUE
            or _hidden(key)
            or _hidden(value)
        ):
            raise InvalidRegistration(_UNUSABLE)
        if value:
            cleaned[key] = value
    return cleaned


# Used only to check a registration before a listener is started; never opened.
_PROBE_REDIRECT = "http://127.0.0.1/"
_GATE_POLL_S = 0.05
"""How often a write waiting for the gate looks whether a pause was asked for meanwhile."""


@dataclass(frozen=True)
class MaskedRegistration:
    """An account's registration as it may be shown: the client secret masked by
    `mask_client_secret` when one is stored, else None.
    """

    client_id: str
    authority: str | None
    client_secret: str | None


_BLANK_REGISTRATION = MaskedRegistration(client_id="", authority=None, client_secret=None)


class SignInUnavailable(Exception):
    """A sign-in could not be started on this computer (its loopback address could not be
    opened, or the vendor's address could not be built). Nothing was started or opened. The
    message is fixed and safe to show."""

    def __init__(self) -> None:
        super().__init__("Sign-in could not be started. Try again.")


class UnknownAccount(Exception):
    def __init__(self) -> None:
        super().__init__("This calendar account is not connected.")


@dataclass(frozen=True)
class AccountView:
    """A connected account as the UI lists it. `calendars_unreachable`: its calendars could not
    be read from the vendor the last time they were asked for (the stored ones were shown).
    `missing_calendars`: names of watched calendars the vendor no longer has, dropped since the
    user last chose calendars. The address, name and calendar names are the user's data: they
    are left out of `repr` so that they cannot reach a log.
    """

    id: str
    vendor_id: str
    address: str = field(repr=False)
    display_name: str = field(repr=False)
    state: AccountState
    state_text: str = field(repr=False)
    last_sync_at: datetime | None
    removing: bool
    registration_source: Literal["own", "builtin"]
    calendars_unreachable: bool = False
    missing_calendars: tuple[str, ...] = field(default=(), repr=False)


class CalendarAccountProvider(SignInProvider, Protocol):
    """What this service uses of a `CalendarProvider`."""

    def list_calendars(self, account: AccountRecord) -> list[CalendarInfo]: ...


class ManagedAccountStore(AccountStore, Protocol):
    """What this service uses of the calendar store."""

    def list_accounts(self) -> list[AccountRecord]: ...

    def set_removing(self, account_id: str) -> None: ...

    def delete_account(self, account_id: str) -> list[str]: ...

    def replace_calendars(self, account_id: str, found: Sequence[CalendarInfo]) -> list[str]: ...

    def list_calendars(self, account_id: str) -> list[WatchedCalendar]: ...

    def set_watched(self, account_id: str, watched_ids: Collection[str]) -> list[str]: ...


@dataclass(frozen=True)
class _Notes:
    """What the account view reports beyond the stored row (kept in memory)."""

    unreachable: bool = False
    missing: tuple[str, ...] = ()


class CalendarAccountService:
    """Calendar accounts: sign-in, reconnect, remove, and the choice of calendars."""

    def __init__(
        self,
        registry: ProviderRegistry,
        store: ManagedAccountStore,
        secrets: AccountVault,
        vault: Vault,
        opener: UrlOpener,
        make_provider: Callable[[VendorDeclaration], CalendarAccountProvider],
        notifier: ChangeNotifier,
        clock: Callable[[], datetime],
        trigger_sync: Callable[[str | None], None],
        *,
        listener_factory: Callable[[float], RedirectListener],
        start_worker: Callable[[Callable[[], None]], None] | None = None,
        account_locks: AccountLocks = ACCOUNT_LOCKS,
        builtins: BuiltinRegistrations | None = None,
    ) -> None:
        """`listener_factory(timeout_s)` makes an unstarted loopback listener. `start_worker`
        runs a sign-in's worker; by default on a daemon thread (tests may queue it instead).
        `account_locks` must be the ones the providers `make_provider` builds use.
        `builtins` are Meet Scribe's own registrations; by default there are none.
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
        self._locks = account_locks
        self._builtins = BuiltinRegistrations() if builtins is None else builtins
        self._writer = AccountWriter(store, secrets, clock)
        # Held by `paused` for its whole block, and by every write that `paused` keeps out.
        self._gate = threading.Lock()
        # Raised (under `_count_lock`) when `paused` is asked for, before it waits for the
        # gate, and again when it ends: odd while a pause is waiting or in force. Pauses never
        # overlap (`ProviderService.paused`, taken first, serialises them).
        self._pauses = 0
        self._count_lock = threading.Lock()
        self._notes_lock = threading.Lock()
        self._notes: dict[str, _Notes] = {}
        self._sign_ins = SignIns(
            clock,
            listener_factory,
            start_worker or start_daemon,
            self._connect,
            self._announce,
        )

    @property
    def locks(self) -> AccountLocks:
        """The account locks this service takes: the providers `make_provider` builds must use
        the same ones (the wiring checks it)."""
        return self._locks

    @property
    def _sessions(self) -> dict[str, PendingSignIn]:
        """The sign-ins kept in memory (for tests)."""
        return self._sign_ins.sessions

    # --- Sign-in. ---

    def begin_sign_in(
        self,
        vendor_id: str,
        values: Mapping[str, str],
        *,
        use_own_registration: bool = True,
    ) -> SignInSession:
        """Start a sign-in and ask the browser to open the vendor's page.

        `values` are the user's own registration; with `use_own_registration` False the
        built-in one is used and no value may be given.

        Raises `UnknownVendor`, `MissingFields`, `InvalidRegistration` (a value out of
        bounds, see `checked_registration_values`, one the vendor refuses, or any with the
        built-in registration), `BuiltinRegistrationUnavailable`, `StoreError` (no
        usable credential store) or `SignInUnavailable` (the loopback address or the vendor's
        address could not be made), each with nothing started or opened. A browser that does
        not open is not an error: `opened` is then False.
        """
        vendor = self._calendar_vendor(vendor_id)
        own = checked_registration_values(values)
        if own and not use_own_registration:
            raise InvalidRegistration(_VALUES_WITH_BUILTIN)
        return self._begin(vendor, own, None, use_own=use_own_registration)

    def reconnect(self, account_id: str) -> SignInSession:
        """Sign in to a connected account again, with the registration it was connected with:
        the built-in one, or its stored values.

        It completes only for the account's own address (compared as the store does); another
        address ends as failed with code `different_account`, and nothing is changed. On
        success the account keeps its watched calendars, rules and meetings, is `working`, and
        a sync of it starts. Raises `UnknownAccount` (also for one being removed),
        `UnknownVendor`, `MissingFields`, `BuiltinRegistrationUnavailable`, `StoreError` or
        `DataBeingReplaced`, each before anything is started.
        """
        account = self._store.get_account(account_id)
        if account is None or account.removing:
            raise UnknownAccount
        vendor = self._calendar_vendor(account.vendor_id)
        values: dict[str, str] = {}
        own = account.registration_source == "own"
        if own:
            values[CLIENT_ID] = account.client_id
            if account.authority:
                values[AUTHORITY] = account.authority
            if secret := self._secrets.client_secret(account.id):
                values[CLIENT_SECRET] = secret
        return self._begin(vendor, values, account.id, use_own=own)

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
        """The account's client ID and authority as stored; whether it has a client secret.
        Blank for a built-in account, whose secrets are not read (design D4).
        """
        account = self._store.get_account(account_id)
        if account is None:
            raise UnknownAccount
        if account.registration_source == "builtin":
            return _BLANK_REGISTRATION
        stored = self._secrets.client_secret(account.id)
        return MaskedRegistration(
            client_id=account.client_id,
            authority=account.authority,
            client_secret=mask_client_secret(stored) if stored else None,
        )

    def masked_registrations(self) -> dict[str, MaskedRegistration]:
        """`masked_registration` of every connected account, by id, for a listing. A client
        secret that cannot be read just now is None; once the store says it is locked or
        missing it is not asked again, so that the user is not prompted once per account.
        """
        masked: dict[str, MaskedRegistration] = {}
        closed = False
        for account in self._store.list_accounts():
            if account.registration_source == "builtin":
                masked[account.id] = _BLANK_REGISTRATION
                continue
            stored: str | None = None
            if not closed:
                try:
                    stored = self._secrets.client_secret(account.id)
                except StoreError as error:
                    closed = isinstance(error, StoreLocked | StoreUnavailable)
            masked[account.id] = MaskedRegistration(
                client_id=account.client_id,
                authority=account.authority,
                client_secret=mask_client_secret(stored) if stored else None,
            )
        return masked

    # --- Accounts. ---

    def accounts(self) -> list[AccountView]:
        """Every connected account, those being removed included, in the order they were
        added."""
        views: list[AccountView] = []
        for account in self._store.list_accounts():
            with self._notes_lock:
                notes = self._notes.get(account.id, _Notes())
            views.append(
                AccountView(
                    id=account.id,
                    vendor_id=account.vendor_id,
                    address=account.address,
                    display_name=account.display_name,
                    state=account.state,
                    state_text=state_text(
                        account.state,
                        account.registration_source,
                        builtin_missing=self._builtins.for_vendor(account.vendor_id) is None,
                    ),
                    last_sync_at=account.last_sync_at,
                    removing=account.removing,
                    registration_source="builtin"
                    if account.registration_source == "builtin"
                    else "own",
                    calendars_unreachable=notes.unreachable,
                    missing_calendars=notes.missing,
                )
            )
        return views

    def remove(self, account_id: str) -> None:
        """Remove the account: mark it `removing`, delete its vault entries, then its rows and
        the meetings only it supplied (a meeting another account supplies stays).

        Raises `UnknownAccount` for an account not connected, `DataBeingReplaced` (nothing
        changed), or what the credential store or database raised: the account is then still
        listed, `removing`, and removing it again finishes the job. If another removal of the
        same account finishes while this one waits for it, this one returns as done.
        """
        if self._store.get_account(account_id) is None:
            raise UnknownAccount
        try:
            with self._unpaused():
                removed = self._remove(account_id)
        except DataBeingReplaced:
            raise
        except Exception:
            self._tell("accounts")  # it is shown as being removed now
            raise
        if removed:
            self._tell("accounts", "agenda")

    def finish_removals(self) -> None:
        """Finish every removal that did not (called at startup). Never raises."""
        finished = False
        try:
            with self._unpaused():
                for account in self._store.list_accounts():
                    if not account.removing:
                        continue
                    try:
                        finished = self._remove(account.id) or finished
                    except Exception as error:
                        _log.warning(
                            "Removing calendar account %s did not finish: %s.",
                            account.id,
                            type(error).__name__,
                        )
        except Exception as error:
            _log.warning("Calendar removals were not finished: %s.", type(error).__name__)
        if finished:
            self._tell("accounts", "agenda")

    def remove_all(self) -> None:
        """Remove every account, its vault entries and its rows (delete-all). Call it inside
        `paused`. Tries each account, then raises the first error. Does not tell the UI:
        delete-all tells every area once, when everything is gone.
        """
        first: Exception | None = None
        for account in self._store.list_accounts():
            try:
                self._remove(account.id)
            except Exception as error:
                first = first or error
        if first is not None:
            raise first

    def restored(self, previous: Collection[str]) -> None:
        """The stored data was replaced by a backup (call it inside `paused`, after the swap).

        Accounts of `previous` (the ids held before) that the restored data does not hold lose
        their vault entries, and are retired first so that no refresh saves a token of them
        again. Accounts it holds that were removed earlier in this run are reinstated: their
        tokens may be saved again (they need a reconnect if their vault entries are gone). An
        account whose row and vault disagree about its registration is set to `needsReconnect`:
        a built-in one with a client secret, or an own one without the secret its vendor
        requires. What is kept in memory about accounts (stale "unreachable" and missing-calendar
        notes) is dropped. Does not tell the UI: restore tells every area once. Never raises: what
        fails is logged by type, and the next restore or delete-all tries again.
        """
        try:
            accounts = self._store.list_accounts()
            now_held = {account.id for account in accounts}
        except Exception as error:
            _log.warning(
                "Calendar secrets were not tidied after a restore: %s.", type(error).__name__
            )
            return
        for account_id in now_held:
            with self._locks.lock_for(account_id):
                self._locks.reinstate(account_id)
        for account_id in sorted(set(previous) - now_held):
            with self._locks.lock_for(account_id):
                self._locks.retire(account_id)
                try:
                    self._secrets.remove_all(account_id)
                except Exception as error:
                    _log.warning(
                        "Calendar account %s kept vault entries after a restore: %s.",
                        account_id,
                        type(error).__name__,
                    )
        self._check_restored_registrations(accounts)
        with self._notes_lock:
            self._notes.clear()

    def _check_restored_registrations(self, accounts: Sequence[AccountRecord]) -> None:
        """Set restored accounts whose sign-in cannot work to `needsReconnect`. Their tokens,
        secrets and meetings are kept. Never raises; a store that is locked or missing is asked
        once. An own account left unchecked that lacks a required value is found at its next
        token refresh; a built-in one with a stale secret only if the vendor then refuses it."""
        for account in accounts:
            if account.removing:
                continue
            try:
                with self._locks.lock_for(account.id):
                    if self._registration_disagrees(account):
                        self._store.set_state(
                            account.id, AccountState.NEEDS_RECONNECT, self._clock()
                        )
            except Exception as error:
                _log.warning(
                    "Calendar account %s was not checked after a restore: %s.",
                    account.id,
                    type(error).__name__,
                )
                if isinstance(error, StoreLocked | StoreUnavailable):
                    return

    def _registration_disagrees(self, account: AccountRecord) -> bool:
        """Whether the vault's client secret does not fit the row's registration."""
        if account.registration_source == "builtin":
            return self._secrets.client_secret(account.id) is not None
        vendor = self._registry.get(account.vendor_id)
        if vendor is None or vendor.sign_in is None:
            return False
        required = any(f.id == CLIENT_SECRET and f.required for f in vendor.sign_in.registration)
        return required and not self._secrets.client_secret(account.id)

    @contextmanager
    def paused(self) -> Generator[None]:
        """Keeps sign-ins, reconnects, removals and calendar choices out while the stored data
        is deleted or replaced. Waits for those under way; one asked for before the block ends
        is refused with `DataBeingReplaced`, and a sign-in that ends meanwhile stores nothing.
        `remove_all` (delete-all) and `restored` (restore) are for use inside it.

        Lock order: `ProviderService.paused` (see there), then this, then `JobRunner.paused`;
        within it an account's lock, then the database. The pause is announced before it waits
        for the gate, so that from then on a write (a sync recording an account state, say) is
        refused at once instead of queueing behind the pause and keeping a job from stopping.
        """
        with self._count_lock:
            self._pauses += 1
        try:
            with self._gate:
                yield
        finally:
            with self._count_lock:
                self._pauses += 1

    def record_sync_state(self, account_id: str, state: AccountState, since: datetime) -> bool:
        """Show what a sync found in the account's state: `since` is the account's
        `state_changed_at` when the sync read it. Nothing is changed if the state changed since
        (a reconnect meanwhile wins over what the old sign-in saw), the account is gone or being
        removed, already in `state`, or the stored data is being replaced. True if it changed.
        Does not announce it: the caller does. Takes the account's lock, never across a vendor
        call.
        """
        try:
            with self._unpaused(), self._locks.lock_for(account_id):
                account = self._store.get_account(account_id)
                if (
                    account is None
                    or account.removing
                    or account.state is state
                    or account.state_changed_at != since
                ):
                    return False
                self._store.set_state(account_id, state, self._clock())
        except DataBeingReplaced:
            return False
        return True

    # --- Calendars. ---

    def calendars(self, account_id: str) -> list[WatchedCalendar]:
        """The account's calendars, read from the vendor first: new ones are added (only a
        primary one watched), vanished ones dropped with what they supplied, and the choices
        kept. If the vendor cannot be reached, the stored list is returned and the account's
        view says so; if it rejects the account's access, the account's state says so.

        Raises `UnknownAccount`, `DataBeingReplaced`, or `StoreError` when the account's tokens
        cannot be read.
        """
        account = self._store.get_account(account_id)
        if account is None:
            raise UnknownAccount
        if account.removing:
            return self._store.list_calendars(account_id)
        before = self._store.list_calendars(account_id)
        vendor = self._registry.get(account.vendor_id)
        if vendor is None:  # no longer known to this version: as if it could not be reached
            if self._note(account_id, unreachable=True):
                self._tell("accounts")
            return before
        try:
            found = self._make_provider(vendor).list_calendars(account)
        except (VendorUnreachable, VendorFailed) as error:
            _log.info("Calendars of account %s could not be read: %s.", account_id, _code(error))
            if self._note(account_id, unreachable=True):
                self._tell("accounts")
            return before
        except CredentialsRejected as error:
            _log.info("Calendars of account %s could not be read: %s.", account_id, _code(error))
            problem = error.problem or VendorProblem.ACCESS_REVOKED
            self._rejected(account_id, problem, account.state_changed_at)
            return before
        with self._unpaused(), self._locks.lock_for(account_id):
            current = self._store.get_account(account_id)
            if current is None:
                raise UnknownAccount
            if current.removing:
                return self._store.list_calendars(account_id)
            dropped = set(self._store.replace_calendars(account_id, found))
            after = self._store.list_calendars(account_id)
        lost = tuple(c.name for c in before if c.watched and c.calendar_id in dropped)
        changed = self._note(account_id, unreachable=False, missing=lost)
        if lost:
            _log.info("Account %s: %d watched calendars are gone.", account_id, len(lost))
            self._tell("accounts", "agenda")
        elif changed:
            self._tell("accounts")
        return after

    def watch(self, account_id: str, calendar_ids: Collection[str]) -> None:
        """Watch exactly these of the account's calendars (unknown ids are ignored), then start
        a sync of it. Meetings that no watched calendar supplies any more leave the agenda.

        Raises `UnknownAccount` (also for one being removed) or `DataBeingReplaced`.
        """
        chosen = set(calendar_ids)
        with self._unpaused(), self._locks.lock_for(account_id):
            account = self._store.get_account(account_id)
            if account is None or account.removing:
                raise UnknownAccount
            before = {c.calendar_id: c.watched for c in self._store.list_calendars(account_id)}
            deleted = self._store.set_watched(account_id, chosen)
        changed = any(watched != (cid in chosen) for cid, watched in before.items())
        cleared = self._clear_missing(account_id)
        areas: list[ChangeArea] = ["accounts"] if changed or cleared else []
        if deleted:
            areas.append("agenda")
        self._tell(*areas)
        try:
            self._trigger_sync(account_id)
        except Exception as error:
            _log.warning(
                "A sync was not started after a calendar choice: %s.", type(error).__name__
            )

    # --- Helpers. ---

    def _calendar_vendor(self, vendor_id: str) -> VendorDeclaration:
        vendor = self._registry.get(vendor_id)
        if vendor is None or vendor.kind is not ProviderKind.CALENDAR or vendor.sign_in is None:
            raise UnknownVendor
        return vendor

    def _begin(
        self,
        vendor: VendorDeclaration,
        values: Mapping[str, str],
        account_id: str | None,
        *,
        use_own: bool,
    ) -> SignInSession:
        """Start a sign-in (a reconnect of `account_id`, if given) and open the browser."""
        if self._pauses % 2:
            raise DataBeingReplaced
        try:
            registration, source = registration_for(
                vendor, values, use_own=use_own, builtin=self._builtins
            )
        except MissingRegistration as missing:
            raise MissingFields(missing.fields) from None
        problem = self._vault.problem()
        if problem is not None:
            raise StoreUnavailable(problem)
        provider = self._make_provider(vendor)
        try:
            # The vendor checks the registration while building its address: done once here,
            # so that a value it refuses is reported before a port is opened.
            provider.sign_in_request(registration, _PROBE_REDIRECT)
            session_id, request = self._sign_ins.start(
                vendor, source, registration, provider, account_id
            )
        except InvalidRegistration:
            raise
        except Exception as error:
            # `start` has closed the listener. The error's text (an errno message, say) is not
            # for the user, nor for the log.
            _log.warning("A calendar sign-in could not be started: %s.", type(error).__name__)
            raise SignInUnavailable from None
        return SignInSession(id=session_id, url=request.url, opened=self._open(request.url))

    @contextmanager
    def _unpaused(self) -> Generator[None]:
        """The gate of writes `paused` keeps out. Raises `DataBeingReplaced` inside a pause or
        while one waits for the gate, including one asked for while this waits (the wait is
        polled, so it never queues behind a pause), and if one began and ended meanwhile."""
        pauses = self._pauses
        if pauses % 2:
            raise DataBeingReplaced
        while not self._gate.acquire(timeout=_GATE_POLL_S):
            if pauses != self._pauses:
                raise DataBeingReplaced
        try:
            if pauses != self._pauses:
                raise DataBeingReplaced
            yield
        finally:
            self._gate.release()

    def _remove(self, account_id: str) -> bool:
        """Under the gate (or inside `paused`). False if the account was gone already."""
        with self._locks.lock_for(account_id):
            account = self._store.get_account(account_id)
            if account is None:
                return False
            try:
                if not account.removing:
                    self._store.set_removing(account_id)
                # From here no token of it is saved again, even if a step below fails.
                self._locks.retire(account_id)
                self._secrets.remove_all(account_id)
                self._store.delete_account(account_id)
            except Exception as error:
                _log.warning(
                    "Removing calendar account %s failed: %s.", account_id, type(error).__name__
                )
                raise
        with self._notes_lock:
            self._notes.pop(account_id, None)
        _log.info("Calendar account %s removed.", account_id)
        return True

    def _rejected(self, account_id: str, problem: VendorProblem, since: datetime) -> None:
        """The vendor refused the account's access: show it in the account's state, unless
        that state changed `since` it was read (a reconnect meanwhile wins over the old token).
        """
        state = state_for(problem)
        with self._unpaused(), self._locks.lock_for(account_id):
            account = self._store.get_account(account_id)
            if (
                account is None
                or account.removing
                or account.state is state
                or account.state_changed_at != since
            ):
                return
            self._store.set_state(account_id, state, self._clock())
        self._tell("accounts")

    def _note(self, account_id: str, *, unreachable: bool, missing: tuple[str, ...] = ()) -> bool:
        """Record what the account's view reports; `missing` adds to what it reports already.
        True if that changed."""
        with self._notes_lock:
            old = self._notes.get(account_id, _Notes())
            new = _Notes(unreachable, old.missing + missing)
            self._notes[account_id] = new
        return new != old

    def _clear_missing(self, account_id: str) -> bool:
        with self._notes_lock:
            old = self._notes.get(account_id, _Notes())
            if not old.missing:
                return False
            self._notes[account_id] = _Notes(old.unreachable)
        return True

    def _tell(self, *areas: ChangeArea) -> None:
        """Tell the UI what changed. Never raises: what changed stays changed."""
        for area in areas:
            try:
                self._notifier.notify(area)
            except Exception as error:
                _log.warning("A calendar change was not announced: %s.", type(error).__name__)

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
        with self._unpaused():
            if session.account_id is not None:
                return self._reconnected(session, address, tokens)
            existing = self._store.find_account(session.vendor.id, address)
            if existing is None:
                added = self._writer.add(session, address, identity.display_name.strip(), tokens)
                if added is not None:
                    return added
                # Another sign-in added the same account meanwhile.
                existing = self._store.find_account(session.vendor.id, address)
                if existing is None:
                    raise SignInFailed("sign_in_failed")
            return self._signed_in_again(session, existing.id, tokens)

    def _reconnected(
        self, session: PendingSignIn, address: str, tokens: TokenResponse
    ) -> AccountRecord:
        """A reconnect: only the account's own address replaces its tokens."""
        assert session.account_id is not None
        account = self._store.get_account(session.account_id)
        if account is None:
            raise SignInFailed("sign_in_failed")
        found = self._store.find_account(account.vendor_id, address)
        if found is None or found.id != account.id:
            raise SignInFailed("different_account")
        return self._signed_in_again(session, account.id, tokens)

    def _signed_in_again(
        self, session: PendingSignIn, account_id: str, tokens: TokenResponse
    ) -> AccountRecord:
        """Replace a connected account's secrets and registration, under its lock. One being
        removed is refused with nothing written."""
        with self._locks.lock_for(account_id):
            account = self._store.get_account(account_id)
            if account is None or account.removing:
                raise SignInFailed("sign_in_failed")
            return self._writer.replace(session, account, tokens)

    def _announce(self, account_id: str) -> None:
        """Tell the UI and start a sync. Their failures do not undo the account."""
        self._tell("accounts")
        try:
            self._trigger_sync(account_id)
        except Exception as error:
            _log.warning("A sync was not started after sign-in: %s.", type(error).__name__)


def _code(error: CredentialsRejected | VendorUnreachable | VendorFailed) -> str:
    """A vendor failure as a code name for logs: never the vendor's text."""
    return error.problem.value if error.problem is not None else type(error).__name__
