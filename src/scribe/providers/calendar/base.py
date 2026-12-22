"""The base class of every calendar vendor (design D2).

A vendor is a subclass that implements the abstract hooks and declares `capabilities` and
`scopes`. Everything shared lives here, in the public methods vendors never override: PKCE and
state, token refresh (saved to the vault before use, one refresh per account at a time),
timeouts, retries with backoff and `Retry-After`, mapping problems to the core's exceptions,
paging with a cap, dropping events the agenda leaves out, join links and dedupe keys, and the
guard that lets no request but GET (and the token POST) leave the machine.

Nothing here logs a token, a secret, a title, an address, a link, a position or vendor text:
entries hold counts and problem names only, at DEBUG.
"""

import abc
import contextlib
import contextvars
import dataclasses
import logging
import time
from collections.abc import Callable, Generator, Mapping
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import ClassVar, cast, final
from urllib.parse import parse_qs, urlsplit

import httpx2

from scribe.core.account_locks import ACCOUNT_LOCKS, AccountLocks
from scribe.core.calendar_types import (
    AccountIdentity,
    AccountRecord,
    AuthorizationCodeGrant,
    CalendarEvent,
    CalendarInfo,
    EventStatus,
    Grant,
    ProviderProblem,
    RawCalendar,
    RawChanges,
    RefreshGrant,
    ResponseStatus,
    SignInRequest,
    SourceEvent,
    StoredTokens,
    SyncResult,
    TokenResponse,
    VendorProblem,
    WatchedCalendar,
    Window,
)
from scribe.core.ports import (
    AccountSecrets,
    BuiltinRegistrationMissing,
    CredentialsRejected,
    NotSupported,
    StoreError,
    VendorFailed,
    VendorUnreachable,
)
from scribe.core.registry import (
    BuiltinSource,
    CredentialField,
    Registration,
    UnknownVendor,
    VendorDeclaration,
)
from scribe.core.text_checks import without_lone_surrogates
from scribe.providers._common.join_links import extract_join
from scribe.providers._common.merge_keys import dedupe_key
from scribe.providers._common.oauth import new_pkce, new_state

_log = logging.getLogger(__name__)

MAX_PAGES = 50
"""Pages read from one calendar in one sync, at most."""
MAX_TRIES = 3
"""Tries of one vendor call when the vendor is rate limiting or cannot be reached."""
TIMEOUT_S = 20.0
REFRESH_SKEW = timedelta(seconds=30)
"""An access token this close to expiry is refreshed first."""
_BACKOFF_S = 1.0
_MAX_WAIT_S = 30.0
"""A longer `Retry-After` is not waited for: the call fails and the next sync tries again."""

# The keys of the `Registration` a token refresh uses (the account's own, from its row and the
# vault, or the built-in one). A vendor's registration fields use these ids.
CLIENT_ID = "client_id"
AUTHORITY = "authority"
CLIENT_SECRET = "client_secret"

_REJECTED = frozenset(
    {
        VendorProblem.ADMIN_CONSENT_REQUIRED,
        VendorProblem.BLOCKED_BY_POLICY,
        VendorProblem.ACCESS_REVOKED,
    }
)
_RETRIED = frozenset({VendorProblem.RATE_LIMITED, VendorProblem.UNREACHABLE})
_REGISTRATION_REJECTED = frozenset({"invalid_client", "unauthorized_client"})
"""OAuth token errors (RFC 6749, 5.2) that say the app registration itself is not accepted."""
_PUBLIC = (
    "sign_in_request",
    "complete_sign_in",
    "list_calendars",
    "sync",
    "check_capability",
    "redirect_problem",
    "account_locks",
)

_BY_VENDOR: dict[str, type[CalendarProvider]] = {}
"""Each vendor's provider class, by the id of its declaration (`vendor=` in its class line)."""

# The provider whose own `_token_request` call is running in this thread (context), if any:
# `_post_token` is refused anywhere else. A context variable, so other threads never see it.
_token_request_by: contextvars.ContextVar[object | None] = contextvars.ContextVar(
    "calendar_token_request_by", default=None
)
_TOKEN_GRANTS = frozenset({"authorization_code", "refresh_token"})


class WriteRefused(AssertionError):
    """A request that could write was about to leave the machine; it was not sent."""

    def __init__(self) -> None:
        super().__init__("no writes")


class ReadOnlyHttp:
    """The HTTP client vendor hooks use. It sends GET requests only: anything else raises
    `WriteRefused("no writes")` before it is sent. An answer that is not a success raises
    `ProviderProblem`, classified by the vendor's `_classify_error`.
    """

    def __init__(
        self, client: httpx2.Client, exchange: Callable[[httpx2.Request], httpx2.Response]
    ) -> None:
        self.__client = client
        self.__exchange = exchange

    def get(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx2.Response:
        return self.request("GET", url, params=params, headers=headers)

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx2.Response:
        request = self.__client.build_request(
            method, url, params=params, headers=headers, timeout=TIMEOUT_S
        )
        return self.send(request)

    def send(self, request: httpx2.Request) -> httpx2.Response:
        if request.method != "GET":
            raise WriteRefused
        return self.__exchange(request)


class CalendarProvider(abc.ABC):
    """One vendor's calendars. Callers use only the public methods; vendors implement the hooks.

    `capabilities` may hold `delta-sync` (positions; without it every read is full),
    `multiple-calendars`, `join-link-data` (the event's structured join link is trusted) and
    `response-status`. `scopes` are exactly the permissions the sign-in asks for;
    `registration` is the declaration's registration fields.
    """

    capabilities: ClassVar[frozenset[str]]
    scopes: ClassVar[tuple[str, ...]]
    registration: ClassVar[tuple[CredentialField, ...]]

    def __init_subclass__(cls, vendor: str | None = None, **kwargs: object) -> None:
        """`vendor`: the id of the declaration this class serves, so that `provider_for` can
        build it from the declaration alone (only the vendor's own class names it)."""
        super().__init_subclass__(**kwargs)
        overridden = [name for name in _PUBLIC if name in vars(cls)]
        if overridden:
            raise TypeError(f"{cls.__name__} overrides public methods: {', '.join(overridden)}")
        if vendor is not None:
            if vendor in _BY_VENDOR:
                raise TypeError(f"Vendor {vendor!r} already has a provider class")
            _BY_VENDOR[vendor] = cls

    def __init__(
        self,
        http: httpx2.Client,
        secrets: AccountSecrets,
        clock: Callable[[], datetime],
        *,
        sleep: Callable[[float], None] = time.sleep,
        account_locks: AccountLocks = ACCOUNT_LOCKS,
        builtins: BuiltinSource | None = None,
    ) -> None:
        """`builtins` holds the app's own registrations, asked when a built-in account's token
        is refreshed; without it there are none. `account_locks` are the locks the account
        service also takes (providers are built per call, so refreshes of one account are
        serialised across instances through them).
        """
        self.__client = http
        self.__secrets = secrets
        self.__clock = clock
        self.__sleep = sleep
        self.__locks = account_locks
        self.__builtins = builtins
        self.__http = ReadOnlyHttp(http, self.__exchange)

    # --- Public: callers use only these. Never overridden. ---

    @property
    def account_locks(self) -> AccountLocks:
        """The account locks this provider's token refreshes take (the wiring checks that they
        are the account service's)."""
        return self.__locks

    @final
    def sign_in_request(self, registration: Registration, redirect_uri: str) -> SignInRequest:
        """A browser address asking for exactly `scopes`, with a fresh PKCE pair and state.

        Raises `ValueError` if the vendor's address does not carry them as required.
        """
        pkce = new_pkce()
        state = new_state()
        url = self._authorize_url(registration, pkce.challenge, state, redirect_uri)
        self.__check_authorize_url(url, pkce.challenge, state, redirect_uri)
        return SignInRequest(url=url, verifier=pkce.verifier, state=state)

    @final
    def complete_sign_in(
        self, registration: Registration, code: str, verifier: str, redirect_uri: str
    ) -> tuple[AccountIdentity, TokenResponse]:
        """Exchange the code for tokens and read who signed in. The caller stores the tokens.

        Raises `CredentialsRejected`, `VendorUnreachable` or `VendorFailed`, with `problem` set.
        """
        grant = AuthorizationCodeGrant(code=code, verifier=verifier, redirect_uri=redirect_uri)
        with self.__public():
            # A code is used once: only a rate-limited exchange (never processed) is repeated.
            tokens = self.__call(
                lambda: self.__request_tokens(registration, grant),
                retry=frozenset({VendorProblem.RATE_LIMITED}),
            )
            identity = self.__call(lambda: self._identity(tokens))
        identity = AccountIdentity(
            address=without_lone_surrogates(identity.address),
            display_name=without_lone_surrogates(identity.display_name),
        )
        return identity, tokens

    @final
    def list_calendars(self, account: AccountRecord) -> list[CalendarInfo]:
        """The account's calendars, without blank or repeated ids."""
        with self.__public():
            token = self.__access_token(account)
            found = self.__call(lambda: self._fetch_calendars(self.__http, token))
        calendars: list[CalendarInfo] = []
        seen: set[str] = set()
        for raw in found:
            calendar_id = without_lone_surrogates(raw.id)
            if not calendar_id.strip() or calendar_id in seen:
                continue
            seen.add(calendar_id)
            name = without_lone_surrogates(raw.name)
            calendars.append(CalendarInfo(id=calendar_id, name=name, is_primary=raw.is_primary))
        return calendars

    @final
    def sync(
        self,
        account: AccountRecord,
        calendar: WatchedCalendar,
        position: str | None,
        window: Window,
    ) -> SyncResult:
        """Read what changed since `position` (None: the whole `window`).

        A position the vendor no longer accepts is dropped for a full read (`full=True`).
        Declined, all-day and cancelled events are not in `events`; their ids are in
        `removed_event_ids`. Raises `CredentialsRejected`, `VendorUnreachable` or
        `VendorFailed`, with `problem` set; nothing is returned from a read that failed.
        """
        if "delta-sync" not in self.capabilities:
            position = None
        with self.__public():
            token = self.__access_token(account)
            if position is not None:
                try:
                    return self.__read(account.id, calendar.calendar_id, token, position, window)
                except ProviderProblem as problem:
                    if problem.problem is not VendorProblem.POSITION_INVALID:
                        raise
                    _log.debug("A calendar position is no longer valid; reading the window.")
            return self.__read(account.id, calendar.calendar_id, token, None, window)

    @final
    def check_capability(self, name: str) -> None:
        """Raise `NotSupported` unless the vendor declares `name`."""
        if name not in self.capabilities:
            raise NotSupported

    @final
    def redirect_problem(
        self, error: str | None, subcode: str | None, description: str | None = None
    ) -> VendorProblem | None:
        """What an error on the sign-in redirect means: None when the user cancelled, else the
        problem (`OTHER` when nothing more is known). `error` is the redirect's OAuth error code,
        `subcode` a vendor detail code from its description and `description` that description
        (vendor text: read by the hook, never logged or kept); any may be None. Never raises,
        sends nothing, and logs the problem name only.
        """
        try:
            # A vendor's hook is not trusted to answer with a problem (or to answer at all).
            found = cast(object, self._classify_redirect_error(error, subcode, description))
        except Exception:
            found = VendorProblem.OTHER
        problem: VendorProblem | None
        if found is None or isinstance(found, VendorProblem):
            problem = found
        else:
            problem = VendorProblem.OTHER
        _log.debug(
            "A calendar sign-in redirect carried an error: %s.",
            problem.value if problem is not None else "cancelled",
        )
        return problem

    # --- Abstract hooks: the whole of a vendor. ---

    @abc.abstractmethod
    def _authorize_url(
        self, registration: Registration, challenge: str, state: str, redirect_uri: str
    ) -> str:
        """The vendor's authorize address: `response_type=code`, `scope` (the `scopes`, joined
        by spaces), `state`, `redirect_uri`, `code_challenge` and `code_challenge_method=S256`.
        """

    @abc.abstractmethod
    def _token_request(self, registration: Registration, grant: Grant) -> TokenResponse:
        """Send the code or refresh grant with `_post_token` and read the answer."""

    @abc.abstractmethod
    def _identity(self, tokens: TokenResponse) -> AccountIdentity:
        """The signed-in address and display name (from the ID token or `_read_only_http`)."""

    @abc.abstractmethod
    def _fetch_calendars(self, http: ReadOnlyHttp, token: str) -> list[RawCalendar]: ...

    @abc.abstractmethod
    def _fetch_changes(
        self,
        http: ReadOnlyHttp,
        token: str,
        calendar_id: str,
        position: str | None,
        window: Window,
    ) -> RawChanges:
        """One page. `position` is None (first page of a full read of `window`), a delta
        position from an earlier sync, or a `next_page` cursor this hook returned. Events the
        vendor reports deleted, or cancelled without their details, go in `removed_ids`.
        """

    @abc.abstractmethod
    def _to_event(self, raw: object) -> CalendarEvent | None:
        """One raw item as an event, or None for an item that is not an event.

        Report all-day, declined and cancelled events (rather than None) so that an event that
        became one of these is removed. An item that raises is skipped.
        """

    @abc.abstractmethod
    def _classify_error(self, response: httpx2.Response) -> VendorProblem:
        """The problem an answer that is not a success means. Connection failures and timeouts
        are `UNREACHABLE` without asking; `Retry-After` is read by the base.
        """

    # --- Hooks with a default: a vendor overrides them only to know more. ---

    def _classify_redirect_error(
        self, error: str | None, subcode: str | None, description: str | None
    ) -> VendorProblem | None:
        """An error on the sign-in redirect: `access_denied` (the user said no) is a cancel
        (None); anything else is `OTHER`. A vendor whose redirect carries codes that say more
        (an administrator must approve, a policy blocks) maps them first and defers to this.
        `description` is ignored here; a vendor that reads it keeps nothing of it.
        """
        return None if error == "access_denied" else VendorProblem.OTHER

    # --- Protected helpers for vendors. ---

    @property
    def _read_only_http(self) -> ReadOnlyHttp:
        return self.__http

    def _now(self) -> datetime:
        return self.__clock()

    def _post_token(self, url: str, data: Mapping[str, str]) -> httpx2.Response:
        """POST a form to the vendor's token endpoint: the only request that is not a GET.

        Only from `_token_request` while the base runs it, and only for a code or refresh
        grant; anything else raises `WriteRefused` and sends nothing.
        """
        if _token_request_by.get() is not self or data.get("grant_type") not in _TOKEN_GRANTS:
            raise WriteRefused
        request = self.__client.build_request(
            "POST", url, data=dict(data), headers={"Accept": "application/json"}, timeout=TIMEOUT_S
        )
        refresh = data.get("grant_type") == "refresh_token"
        return self.__exchange(request, follow_redirects=False, refresh=refresh)

    # --- Internals. ---

    def __request_tokens(self, registration: Registration, grant: Grant) -> TokenResponse:
        """Run `_token_request` with the token POST allowed for its duration, in this context."""
        allowed = _token_request_by.set(self)
        try:
            return self._token_request(registration, grant)
        finally:
            _token_request_by.reset(allowed)

    def __exchange(
        self,
        request: httpx2.Request,
        follow_redirects: bool | None = None,
        *,
        refresh: bool = False,
    ) -> httpx2.Response:
        try:
            if follow_redirects is None:
                response = self.__client.send(request)
            else:
                response = self.__client.send(request, follow_redirects=follow_redirects)
        except httpx2.TransportError:
            raise ProviderProblem(VendorProblem.UNREACHABLE) from None
        except httpx2.HTTPError:
            raise ProviderProblem(VendorProblem.OTHER) from None
        if response.is_success:
            return response
        try:
            problem = self._classify_error(response)
        except Exception:
            problem = VendorProblem.OTHER
        # The account cannot go on with this sign-in: the user reconnects. A code exchange
        # stays a plain failure, as no account depends on it yet.
        if refresh and problem is VendorProblem.OTHER and _rejects_registration(response):
            problem = VendorProblem.ACCESS_REVOKED
        retry_after = self.__retry_after(response) if problem in _RETRIED else None
        _log.debug("A calendar vendor answered %d: %s.", response.status_code, problem.value)
        raise ProviderProblem(problem, retry_after) from None

    def __retry_after(self, response: httpx2.Response) -> float | None:
        value = response.headers.get("Retry-After")
        if value is None:
            return None
        try:
            return max(0.0, float(value))
        except ValueError:
            pass
        try:
            when = parsedate_to_datetime(value)
        except TypeError, ValueError:
            return None
        if when.tzinfo is None:
            return None
        return max(0.0, (when - self.__clock()).total_seconds())

    def __call[T](self, hook: Callable[[], T], retry: frozenset[VendorProblem] = _RETRIED) -> T:
        """Run a hook, trying again (at most `MAX_TRIES` in all) when the problem is in `retry`.

        Anything else a hook raises, a vendor's own `AssertionError` included, becomes
        `ProviderProblem(OTHER)`, except the no-writes guard and vault errors, which are not
        the vendor's.
        """
        attempt = 1
        while True:
            try:
                return hook()
            except ProviderProblem as problem:
                if problem.problem not in retry or attempt >= MAX_TRIES:
                    raise
                wait = problem.retry_after
                if wait is None:
                    wait = _BACKOFF_S * 2 ** (attempt - 1)
                if wait > _MAX_WAIT_S:
                    raise
                _log.debug("Calendar vendor %s; trying again in %.1f s.", problem.problem, wait)
                self.__sleep(wait)
                attempt += 1
            except WriteRefused, StoreError, NotSupported:
                raise
            except Exception as error:
                _log.debug("A calendar vendor hook failed: %s.", type(error).__name__)
                raise ProviderProblem(VendorProblem.OTHER) from None

    @contextlib.contextmanager
    def __public(self) -> Generator[None]:
        """Turn a `ProviderProblem` into the core's exception, without the vendor's text."""
        try:
            yield
        except ProviderProblem as problem:
            raise _core_error(problem) from None

    def __access_token(self, account: AccountRecord) -> str:
        """A usable access token, refreshed (and saved to the vault first) when needed.

        The refresh holds the account's lock, shared with the account service, for its token
        request and the save: a removal waits for it, and an account whose removal began
        (retired) is not refreshed, so that no token of it is saved again.
        """
        tokens = self.__secrets.tokens(account.id)
        if tokens is not None and self.__usable(tokens):
            return _access(tokens)
        with self.__locks.lock_for(account.id):
            if self.__locks.is_retired(account.id):
                raise ProviderProblem(VendorProblem.ACCESS_REVOKED)
            # Another caller may have refreshed while this one waited.
            tokens = self.__secrets.tokens(account.id)
            if tokens is None:
                raise ProviderProblem(VendorProblem.ACCESS_REVOKED)
            if self.__usable(tokens):
                return _access(tokens)
            registration = self.__registration(account)
            grant = RefreshGrant(refresh_token=tokens.refresh_token)
            fresh = self.__call(lambda: self.__request_tokens(registration, grant))
            self.__secrets.save_tokens(
                account.id,
                StoredTokens(
                    access_token=fresh.access_token,
                    refresh_token=fresh.refresh_token or tokens.refresh_token,
                    expires_at=fresh.expires_at,
                ),
            )
            _log.debug("A calendar account's access token was refreshed.")
            return fresh.access_token

    def __usable(self, tokens: StoredTokens) -> bool:
        return (
            bool(tokens.access_token)
            and tokens.expires_at is not None
            and tokens.expires_at - REFRESH_SKEW > self.__clock()
        )

    def __registration(self, account: AccountRecord) -> Registration:
        """The account's app registration. A built-in account takes the holder's values as they
        are now (raising `BuiltinRegistrationMissing` if there are none): its row and the vault
        hold none. Otherwise client ID and authority come from the row and the client secret
        (if any) from the vault. Passed to `_token_request` only; never logged. An own one
        lacking a required value cannot be used: `ACCESS_REVOKED` (reconnect), with nothing
        sent. A vault that cannot be read raises `StoreError` instead.
        """
        if account.registration_source == "builtin":
            builtins = self.__builtins
            found = None if builtins is None else builtins.for_vendor(account.vendor_id)
            if found is None:
                raise BuiltinRegistrationMissing
            return found
        values = {CLIENT_ID: account.client_id}
        if account.authority:
            values[AUTHORITY] = account.authority
        secret = self.__secrets.client_secret(account.id)
        if secret:
            values[CLIENT_SECRET] = secret
        if any(field.required and not values.get(field.id) for field in self.registration):
            raise ProviderProblem(VendorProblem.ACCESS_REVOKED)
        return Registration(values)

    def __read(
        self,
        account_id: str,
        calendar_id: str,
        token: str,
        position: str | None,
        window: Window,
    ) -> SyncResult:
        full = position is None
        events: list[SourceEvent] = []
        removed: list[str] = []
        skipped = 0
        cursor = position
        for pages in range(1, MAX_PAGES + 1):
            page = self.__call(
                lambda at=cursor: self._fetch_changes(self.__http, token, calendar_id, at, window)
            )
            for item in page.items:
                event = self.__event(item)
                if event is None:
                    skipped += 1
                elif _left_out(event):
                    removed.append(event.event_id)
                else:
                    events.append(self.__source(account_id, calendar_id, event))
            removed.extend(without_lone_surrogates(i) for i in page.removed_ids)
            if page.next_page is None:
                _log.debug(
                    "Calendar read: %d events, %d removed, %d skipped, %d pages, full=%s.",
                    len(events),
                    len(removed),
                    skipped,
                    pages,
                    full,
                )
                return SyncResult(events, removed, _clean(page.position), full)
            cursor = page.next_page
        # A vendor whose pages never end: what was read is only upserted (never `full`, so the
        # caller deletes nothing), and no position is kept, as one would skip the unread pages;
        # the next sync starts over with a full read.
        _log.warning("A calendar read stopped after %d pages.", MAX_PAGES)
        return SyncResult(events, removed, None, full=False)

    def __event(self, raw: object) -> CalendarEvent | None:
        """The hook's event if it is usable: an id, aware times, an end not before its start."""
        try:
            event = self._to_event(raw)
            if event is not None:
                event = _storable(event)
        except Exception:
            return None
        if event is None or not event.event_id:
            return None
        if event.start.utcoffset() is None or event.end.utcoffset() is None:
            return None
        if event.end < event.start:
            return None
        return event

    def __source(self, account_id: str, calendar_id: str, event: CalendarEvent) -> SourceEvent:
        structured = event.join_url if "join-link-data" in self.capabilities else None
        join = extract_join(structured, event.location, event.description)
        ical_uid = event.ical_uid or None
        return SourceEvent(
            account_id=account_id,
            calendar_id=calendar_id,
            event_id=event.event_id,
            etag=event.etag,
            ical_uid=ical_uid,
            series_key=event.series_key or ical_uid,
            dedupe_key=dedupe_key(ical_uid, join.url, account_id, event.event_id),
            title=event.title,
            start=event.start.astimezone(UTC),
            end=event.end.astimezone(UTC),
            organiser_name=event.organiser_name,
            organiser_address=event.organiser_address,
            platform=join.platform,
            join_url=join.url,
        )

    def __check_authorize_url(
        self, url: str, challenge: str, state: str, redirect_uri: str
    ) -> None:
        """The vendor's address must be https and ask for exactly `scopes`, with S256 PKCE."""
        parts = urlsplit(url)
        query = parse_qs(parts.query, keep_blank_values=True)
        expected = {
            "response_type": ["code"],
            "state": [state],
            "redirect_uri": [redirect_uri],
            "code_challenge": [challenge],
            "code_challenge_method": ["S256"],
        }
        scope = query.get("scope", [])
        if (
            parts.scheme != "https"
            or any(query.get(name) != value for name, value in expected.items())
            or len(scope) != 1
            or sorted(scope[0].split()) != sorted(self.scopes)
        ):
            raise ValueError("The vendor's sign-in address does not follow the rules.")


_EVENT_TEXT = (
    "event_id",
    "title",
    "ical_uid",
    "series_key",
    "etag",
    "organiser_name",
    "organiser_address",
    "join_url",
    "location",
    "description",
)


def _clean(text: str | None) -> str | None:
    return None if text is None else without_lone_surrogates(text)


def _storable(event: CalendarEvent) -> CalendarEvent:
    """The event with every lone surrogate in its text replaced by U+FFFD: the database cannot
    store one (UTF-8 has no encoding for it), and one event must not stop its account's sync.
    Done before the join link and keys are derived, so they are clean too."""
    changes = {
        name: _clean(value)
        for name in _EVENT_TEXT
        if isinstance(value := getattr(event, name), str)
    }
    return dataclasses.replace(event, **changes)


def _left_out(event: CalendarEvent) -> bool:
    return (
        event.all_day
        or event.status is EventStatus.CANCELLED
        or event.response is ResponseStatus.DECLINED
    )


def _rejects_registration(response: httpx2.Response) -> bool:
    try:
        body = cast(object, response.json())
    except ValueError:
        return False
    if not isinstance(body, dict):
        return False
    error = cast("dict[str, object]", body).get("error")
    return isinstance(error, str) and error in _REGISTRATION_REJECTED


def _access(tokens: StoredTokens) -> str:
    assert tokens.access_token is not None  # checked by `__usable`
    return tokens.access_token


def _core_error(problem: ProviderProblem) -> Exception:
    error: CredentialsRejected | VendorUnreachable | VendorFailed
    if problem.problem in _REJECTED:
        error = CredentialsRejected("The vendor did not accept this account's sign-in.")
    elif problem.problem in _RETRIED:
        error = VendorUnreachable("The vendor could not be reached.")
        error.retry_after = problem.retry_after
    else:
        error = VendorFailed("The vendor answered with an error.")
    error.problem = problem.problem
    return error


def provider_for(
    vendor: VendorDeclaration,
    http: httpx2.Client,
    secrets: AccountSecrets,
    clock: Callable[[], datetime],
    *,
    account_locks: AccountLocks = ACCOUNT_LOCKS,
    builtins: BuiltinSource | None = None,
) -> CalendarProvider:
    """The provider of `vendor`, built from its declaration: the app's way to build one without
    importing a vendor module. Raises `UnknownVendor` if no class serves the declaration's id.
    """
    cls = _BY_VENDOR.get(vendor.id)
    if cls is None:
        raise UnknownVendor
    return cls(http, secrets, clock, account_locks=account_locks, builtins=builtins)
