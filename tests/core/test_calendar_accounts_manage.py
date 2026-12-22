"""Managing connected calendar accounts: reconnect, remove, calendars, watch (design D4).

Also Review Focus 3: an account removed while its sync runs gets nothing written back, and no
vault entry reappears. Sign-in workers run inline when the test calls `h.run()`.
"""

import logging
import threading
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest

from scribe.core.account_locks import ACCOUNT_LOCKS, AccountLocks
from scribe.core.calendar_accounts import (
    AccountView,
    CalendarAccountService,
    MaskedRegistration,
    SignInSession,
    SignInStatus,
    UnknownAccount,
)
from scribe.core.calendar_states import BUILTIN_MISSING_TEXT, STATE_TEXT, state_text
from scribe.core.calendar_types import (
    AccountState,
    ChangeSummary,
    Platform,
    SourceEvent,
    StoredTokens,
    Window,
)
from scribe.core.ports import (
    CredentialsRejected,
    DataBeingReplaced,
    DataUnavailable,
    StoreLocked,
)
from scribe.core.registry import BuiltinRegistrationUnavailable
from scribe.providers.calendar.base import CalendarProvider
from scribe.secrets.account_secrets import secret_names
from scribe.storage.database import Database
from tests.core.test_calendar_accounts_signin import (
    ACCESS,
    FAKE,
    NOW,
    REFRESH,
    VALUES,
    WITH_SECRET,
    GoogleHarness,
    Harness,
    Vendor,
    assert_clean_logs,
    sign_in,
    state_of,
)
from tests.fakes.builtins import FAKE_MS_CLIENT_ID, fake_builtins
from tests.fakes.calendar_vendor import FAKE_VENDOR_TEXT, fake_calendar_declaration
from tests.storage.helpers import opened

WINDOW = Window(start=NOW, end=NOW + timedelta(days=14))
EVENT_START = NOW + timedelta(hours=3)


# --- Fakes. ---


class Gate:
    """Blocks a vendor request until released: `entered` is set when one arrives."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()

    def pass_through(self) -> None:
        self.entered.set()
        assert self.release.wait(5), "the gate was never released"


class CalVendor(Vendor):
    """The sign-in fake vendor, plus calendars and one page of events per calendar."""

    def __init__(self) -> None:
        super().__init__()
        self.calendars: list[dict[str, Any]] = [
            {"id": "cal-1", "name": "Work", "primary": True},
            {"id": "cal-2", "name": "Team"},
        ]
        self.calendar_error: tuple[int, str] | None = None
        self.token_gate: Gate | None = None
        self.events_gate: Gate | None = None

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if path == "/token" and self.token_gate is not None:
            self.token_gate.pass_through()
        if path == "/calendars":
            self.requests.append(request)
            if self.calendar_error is not None:
                status, code = self.calendar_error
                return httpx2.Response(
                    status, json={"error": code, "error_description": FAKE_VENDOR_TEXT}
                )
            return httpx2.Response(200, json={"value": self.calendars})
        if path.startswith("/calendars/") and path.endswith("/events"):
            self.requests.append(request)
            if self.events_gate is not None:
                self.events_gate.pass_through()
            calendar_id = path.split("/")[2]
            item = {
                "id": f"{calendar_id}-e1",
                "title": "Synthetic meeting",
                "start": EVENT_START.isoformat(),
                "end": (EVENT_START + timedelta(minutes=30)).isoformat(),
                "ical_uid": f"{calendar_id}-uid",
            }
            body = {"items": [item], "removed": [], "next": None, "position": None}
            return httpx2.Response(200, json=body)
        return super().__call__(request)


class FailingRemove:
    """A vault whose `remove` of names ending in `suffix` raises `StoreLocked` `times` times."""

    def __init__(self, vault: Any, suffix: str | None = None, times: int = 1) -> None:
        self._vault = vault
        self.suffix = suffix
        self.times = times

    def __getattr__(self, name: str) -> Any:
        return getattr(self._vault, name)

    def remove(self, name: str) -> None:
        if self.suffix is not None and name.endswith(self.suffix) and self.times > 0:
            self.times -= 1
            raise StoreLocked("The keyring is locked.")
        self._vault.remove(name)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = opened(tmp_path)
    yield database
    database.close()


def harness(db: Database, vault: Any = None) -> Harness:
    h = Harness(db, vault=vault)
    h.vendor = CalVendor()
    return h


@pytest.fixture
def h(db: Database) -> Harness:
    return harness(db)


def vendor(h: Harness) -> CalVendor:
    assert isinstance(h.vendor, CalVendor)
    return h.vendor


def connect(
    h: Harness,
    service: CalendarAccountService,
    address: str = "person@example.com",
    values: dict[str, str] = VALUES,
) -> str:
    """Sign in `address` and read its calendars (the primary one is watched)."""
    h.vendor.address = address
    _, status = sign_in(h, service, values=values)
    assert status.state == "done" and status.account is not None
    service.calendars(status.account.id)
    return status.account.id


def event(account_id: str, calendar_id: str, event_id: str, key: str) -> SourceEvent:
    return SourceEvent(
        account_id=account_id,
        calendar_id=calendar_id,
        event_id=event_id,
        etag=None,
        ical_uid=key,
        series_key=key,
        dedupe_key=key,
        title="Synthetic meeting",
        start=EVENT_START,
        end=EVENT_START + timedelta(hours=1),
        organiser_name="Org",
        organiser_address="org@example.com",
        platform=Platform.NONE,
        join_url=None,
    )


def put(h: Harness, account_id: str, calendar_id: str, *keys: str) -> None:
    events = [event(account_id, calendar_id, f"{calendar_id}-{k}", k) for k in keys]
    h.store.apply_events(account_id, calendar_id, events, [], replace_all=False)


def meeting_keys(h: Harness) -> set[str]:
    meetings = h.store.list_meetings(NOW - timedelta(days=1), NOW + timedelta(days=15))
    return {m.dedupe_key for m in meetings}


def vault_names(h: Harness, account_id: str) -> list[str | None]:
    return [h.base_vault.read(name) for name in secret_names(account_id)]


def no_calendar_names(h: Harness) -> bool:
    return not any(
        "calendar/" in key or "calendar/" in value for key, value in h.backend.items.items()
    )


def reconnect(
    h: Harness, service: CalendarAccountService, account_id: str, code: str = "code-2"
) -> tuple[SignInSession, SignInStatus]:
    session = service.reconnect(account_id)
    assert h.listeners[-1].callback(state_of(session.url), code=code)
    h.run()
    return session, service.sign_in_status(session.id)


# --- Reconnect. ---


def test_reconnect_with_the_same_address_works_and_starts_a_sync(h: Harness) -> None:
    service = h.service()
    account_id = connect(h, service)
    service.watch(account_id, ["cal-1", "cal-2"])
    put(h, account_id, "cal-1", "k1")
    h.store.set_state(account_id, AccountState.NEEDS_RECONNECT, NOW)
    h.vendor.refresh = "refresh-2"
    h.vendor.address = "PERSON@example.com"
    h.notifier.areas.clear()
    h.synced.clear()

    session, status = reconnect(h, service, account_id)

    assert status.state == "done" and status.account is not None
    assert status.account.id == account_id
    assert status.account.state is AccountState.WORKING
    assert h.synced == [account_id]
    assert h.notifier.areas == ["accounts"]
    tokens = h.secrets.tokens(account_id)
    assert tokens is not None and tokens.refresh_token == "refresh-2"
    # Watched calendars and meetings are kept.
    assert [c.watched for c in h.store.list_calendars(account_id)] == [True, True]
    assert meeting_keys(h) == {"k1"}
    assert len(h.store.list_accounts()) == 1
    assert session.opened


def test_reconnect_uses_the_accounts_own_registration(h: Harness) -> None:
    service = h.service()
    account_id = connect(h, service, values=WITH_SECRET)
    h.vendor.requests.clear()
    session, status = reconnect(h, service, account_id)
    assert status.state == "done"
    assert parse_qs(urlsplit(session.url).query)["client_id"] == ["the-client-id"]
    (token_post,) = [r for r in h.vendor.requests if r.url.path == "/token"]
    body = parse_qs(token_post.content.decode())
    assert body["client_secret"] == ["the-client-secret-value"]
    assert body["client_id"] == ["the-client-id"]


@pytest.mark.parametrize("other", ["someone@example.com", "second@example.com"])
def test_reconnect_as_a_different_address_changes_nothing(
    h: Harness, caplog: pytest.LogCaptureFixture, other: str
) -> None:
    caplog.set_level(logging.DEBUG)
    service = h.service()
    account_id = connect(h, service, values=WITH_SECRET)
    connect(h, service, address="second@example.com")
    put(h, account_id, "cal-1", "k1")
    h.store.set_state(account_id, AccountState.NEEDS_RECONNECT, NOW)
    before_rows = h.store.list_accounts()
    before_calendars = h.store.list_calendars(account_id)
    before_vault = dict(h.backend.items)
    h.notifier.areas.clear()
    h.synced.clear()
    h.vendor.address = other
    h.vendor.refresh = "refresh-other"

    session, status = reconnect(h, service, account_id)

    assert status == SignInStatus("failed", None, None, "different_account")
    assert h.store.list_accounts() == before_rows
    assert h.store.list_calendars(account_id) == before_calendars
    assert h.backend.items == before_vault
    assert meeting_keys(h) == {"k1"}
    assert h.notifier.areas == [] and h.synced == []
    assert_clean_logs(caplog, session, other, "refresh-other")


def test_reconnect_of_an_unknown_or_removing_account_is_refused(h: Harness) -> None:
    service = h.service()
    with pytest.raises(UnknownAccount):
        service.reconnect("f" * 32)
    account_id = connect(h, service)
    h.store.set_removing(account_id)
    listeners = len(h.listeners)
    with pytest.raises(UnknownAccount):
        service.reconnect(account_id)
    assert len(h.listeners) == listeners and h.workers == []


def test_reconnect_of_an_account_that_starts_being_removed_writes_nothing(h: Harness) -> None:
    service = h.service()
    account_id = connect(h, service, values=WITH_SECRET)
    before_vault = dict(h.backend.items)
    session = service.reconnect(account_id)
    h.store.set_removing(account_id)
    assert h.listeners[-1].callback(state_of(session.url), code="code-2")
    h.run()
    assert service.sign_in_status(session.id) == SignInStatus(
        "failed", None, None, "sign_in_failed"
    )
    assert h.backend.items == before_vault


def test_a_new_sign_in_to_a_removing_account_writes_nothing(h: Harness) -> None:
    service = h.service()
    account_id = connect(h, service, values=WITH_SECRET)
    h.store.set_removing(account_id)
    before_vault = dict(h.backend.items)
    _, status = sign_in(h, service, values={"client_id": "client-2"})
    assert status == SignInStatus("failed", None, None, "sign_in_failed")
    assert h.backend.items == before_vault
    account = h.store.get_account(account_id)
    assert account is not None and account.client_id == "the-client-id"


def test_an_account_removed_while_it_signs_in_again_keeps_no_new_vault_entry(
    h: Harness,
) -> None:
    service = h.service()
    account_id = connect(h, service)
    real = h.store.set_signed_in

    def removed_meanwhile(*args: Any, **kwargs: Any) -> None:
        real(*args, **kwargs)
        h.store.delete_account(account_id)

    h.store.set_signed_in = removed_meanwhile  # type: ignore[method-assign]
    _, status = sign_in(h, service)
    assert status.state == "failed" and status.code == "sign_in_failed"
    assert vault_names(h, account_id) == [None, None, None]


def test_a_failed_reconnect_without_old_tokens_removes_the_new_ones(db: Database) -> None:
    from tests.core.test_calendar_accounts_signin import LockedOn

    h = harness(db, vault=lambda vault: LockedOn(vault, None, 1))
    service = h.service()
    account_id = connect(h, service, values=WITH_SECRET)
    h.base_vault.remove(secret_names(account_id)[1])  # no refresh token: no tokens to restore
    h.base_vault.remove(secret_names(account_id)[2])
    vault = h.vault
    assert isinstance(vault, LockedOn)
    vault.suffix = "access_token"
    h.vendor.refresh = "refresh-2"

    _, status = reconnect(h, service, account_id)

    assert status.code == "store_locked"
    account = h.store.get_account(account_id)
    assert account is not None and account.state is AccountState.NEEDS_RECONNECT
    assert h.secrets.tokens(account_id) is None
    assert h.base_vault.read(secret_names(account_id)[1]) is None
    # The account's own client secret is kept, so that a reconnect can use it.
    assert h.secrets.client_secret(account_id) == "the-client-secret-value"


# --- Reconnect of built-in and own registrations (with the Microsoft vendor). ---

MS_OWN = {"client_id": "ms-own-client", "authority": "contoso.onmicrosoft.com"}


class MsVendor(CalVendor):
    """The fake vendor, also answering Microsoft's token and identity addresses."""

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if path.endswith("/oauth2/v2.0/token"):
            self.requests.append(request)
            body = {"access_token": ACCESS, "refresh_token": self.refresh, "expires_in": 3600}
            return httpx2.Response(200, json=body)
        if path == "/v1.0/me":
            self.requests.append(request)
            return httpx2.Response(200, json={"mail": self.address, "displayName": self.name})
        return super().__call__(request)


def connect_microsoft(
    h: Harness, service: CalendarAccountService, values: dict[str, str] | None = None
) -> str:
    """Connect a Microsoft account, needing a reconnect: with `values` as the user's own
    registration, else the built-in one."""
    h.vendor = MsVendor()
    session = service.begin_sign_in(
        "microsoft", values or {}, use_own_registration=values is not None
    )
    assert h.listeners[-1].callback(state_of(session.url), code="the-code")
    h.run()
    status = service.sign_in_status(session.id)
    assert status.account is not None
    account_id = status.account.id
    h.store.set_state(account_id, AccountState.NEEDS_RECONNECT, NOW)
    h.vendor.requests.clear()
    h.synced.clear()
    return account_id


@pytest.mark.parametrize("how", ["exchange", "redirect", "commit", "crash"])
def test_a_failed_builtin_sign_in_carries_its_source(
    h: Harness, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    h.vendor = CalVendor() if how == "exchange" else MsVendor()
    service = h.service()
    session = service.begin_sign_in("microsoft", {}, use_own_registration=False)
    listener = h.listeners[-1]
    if how == "redirect":
        assert listener.callback(state_of(session.url), error="server_error", denied=True)
    else:
        assert listener.callback(state_of(session.url), code="c")
    if how == "exchange":
        h.vendor.error = (401, "invalid_client")
    elif how == "commit":
        h.vendor.refresh = None
    elif how == "crash":

        def crash() -> object:
            raise RuntimeError("boom")

        monkeypatch.setattr(listener, "wait", crash)
    h.run()
    status = service.sign_in_status(session.id)
    assert (status.state, status.code, status.source) == ("failed", "sign_in_failed", "builtin")


def token_form(h: Harness) -> dict[str, list[str]]:
    (post,) = [r for r in h.vendor.requests if r.url.path.endswith("/token")]
    return parse_qs(post.content.decode())


def test_reconnect_of_a_builtin_account_asks_for_nothing_and_succeeds(h: Harness) -> None:
    service = h.service()
    account_id = connect_microsoft(h, service)
    h.vendor.refresh = "refresh-2"

    session, status = reconnect(h, service, account_id)

    assert parse_qs(urlsplit(session.url).query)["client_id"] == [FAKE_MS_CLIENT_ID]
    assert status.state == "done" and status.account is not None
    assert status.account.id == account_id
    assert status.account.state is AccountState.WORKING
    assert status.account.registration_source == "builtin"
    assert status.account.client_id == "" and status.account.authority is None
    assert h.secrets.client_secret(account_id) is None
    assert token_form(h)["client_id"] == [FAKE_MS_CLIENT_ID]
    tokens = h.secrets.tokens(account_id)
    assert tokens is not None and tokens.refresh_token == "refresh-2"
    assert h.synced == [account_id]


def test_reconnect_without_a_builtin_value_changes_nothing(h: Harness) -> None:
    account_id = connect_microsoft(h, h.service())
    h.builtins = fake_builtins({})
    service = h.service()
    before_rows = h.store.list_accounts()
    before_vault = dict(h.backend.items)
    listeners, urls = len(h.listeners), list(h.opener.urls)
    h.notifier.areas.clear()

    with pytest.raises(BuiltinRegistrationUnavailable):
        service.reconnect(account_id)

    assert len(h.listeners) == listeners and h.opener.urls == urls and h.workers == []
    assert h.store.list_accounts() == before_rows
    assert h.backend.items == before_vault
    assert h.vendor.requests == []
    assert h.notifier.areas == [] and h.synced == []


def test_reconnect_of_a_builtin_account_as_another_address_changes_nothing(h: Harness) -> None:
    service = h.service()
    account_id = connect_microsoft(h, service)
    before_rows = h.store.list_accounts()
    before_vault = dict(h.backend.items)
    h.notifier.areas.clear()
    h.vendor.address = "someone@example.com"
    h.vendor.refresh = "refresh-other"

    _, status = reconnect(h, service, account_id)

    assert status == SignInStatus("failed", None, None, "different_account", "builtin")
    assert h.store.list_accounts() == before_rows
    assert h.backend.items == before_vault
    assert h.notifier.areas == [] and h.synced == []


def test_reconnect_of_an_own_account_uses_its_stored_values_even_with_builtins(
    h: Harness,
) -> None:
    service = h.service()
    account_id = connect_microsoft(h, service, values=MS_OWN)

    session, status = reconnect(h, service, account_id)

    url = urlsplit(session.url)
    assert url.path.startswith("/contoso.onmicrosoft.com/")
    assert parse_qs(url.query)["client_id"] == ["ms-own-client"]
    assert token_form(h)["client_id"] == ["ms-own-client"]
    assert status.account is not None
    assert status.account.registration_source == "own"
    assert status.account.client_id == "ms-own-client"


# --- Paused. ---


def test_paused_refuses_sign_ins_reconnects_removals_and_watching(h: Harness) -> None:
    service = h.service()
    account_id = connect(h, service)
    with service.paused():
        with pytest.raises(DataBeingReplaced):
            service.begin_sign_in(FAKE, VALUES)
        with pytest.raises(DataBeingReplaced):
            service.reconnect(account_id)
        with pytest.raises(DataBeingReplaced):
            service.remove(account_id)
        with pytest.raises(DataBeingReplaced):
            service.watch(account_id, ["cal-2"])
        # The delete-all path runs inside the block.
        service.remove_all()
    assert h.store.list_accounts() == []
    assert no_calendar_names(h)


def test_a_sign_in_that_ends_while_paused_stores_nothing(h: Harness) -> None:
    service = h.service()
    session = service.begin_sign_in(FAKE, WITH_SECRET)
    assert h.listeners[-1].callback(state_of(session.url), code="c")
    with service.paused():
        h.run()
    status = service.sign_in_status(session.id)
    assert status.state == "failed" and status.code == "data_unavailable"
    assert h.store.list_accounts() == []
    assert no_calendar_names(h)


def test_a_removal_asked_for_during_a_pause_is_refused(h: Harness) -> None:
    service = h.service()
    account_id = connect(h, service)
    inside = threading.Event()
    leave = threading.Event()

    def pause() -> None:
        with service.paused():
            inside.set()
            leave.wait(5)

    pauser = start(pause)
    assert inside.wait(5)
    try:
        with pytest.raises(DataBeingReplaced):
            service.remove(account_id)
    finally:
        leave.set()
        pauser.join(5)
    assert h.store.get_account(account_id) is not None


class SignallingLock:
    """A lock that says when a caller is about to wait for it."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.waiting = threading.Event()

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        self.waiting.set()
        return self.lock.acquire(blocking, timeout)

    def release(self) -> None:
        self.lock.release()

    def __enter__(self) -> None:
        self.acquire()

    def __exit__(self, *_: object) -> None:
        self.release()


def test_a_removal_that_waited_while_a_pause_came_and_went_is_refused(h: Harness) -> None:
    service = h.service()
    account_id = connect(h, service)
    gate = SignallingLock()
    service._gate = gate  # type: ignore[assignment]  # pyright: ignore[reportPrivateUsage]
    errors: list[BaseException] = []

    def remove() -> None:
        try:
            service.remove(account_id)
        except BaseException as error:
            errors.append(error)

    gate.lock.acquire()  # a pause begins: the remover has read the count and waits
    remover = start(remove)
    assert gate.waiting.wait(5)
    service._pauses += 2  # pyright: ignore[reportPrivateUsage]  # the pause ends
    gate.lock.release()
    remover.join(5)
    assert len(errors) == 1 and isinstance(errors[0], DataBeingReplaced)
    assert h.store.get_account(account_id) is not None


def _record_state(service: CalendarAccountService, account_id: str, h: Harness) -> bool:
    account = h.store.get_account(account_id)
    assert account is not None
    return service.record_sync_state(account_id, AccountState.UNREACHABLE, account.state_changed_at)


def test_a_write_asked_for_while_a_pause_waits_for_the_gate_is_refused_at_once(
    h: Harness,
) -> None:
    """A pause asked for while an account operation holds the gate: a sync recording a state
    meanwhile is refused at once, instead of queueing behind the pause (which waits for jobs
    to stop, and would wait for that sync until it timed out)."""
    service = h.service()
    account_id = connect(h, service)
    gate = SignallingLock()
    service._gate = gate  # type: ignore[assignment]  # pyright: ignore[reportPrivateUsage]
    gate.lock.acquire()  # an account operation under way
    pause_done = threading.Event()

    def pause() -> None:
        with service.paused():
            pause_done.set()

    pauser = start(pause)
    deadline = time.monotonic() + 5
    while service._pauses % 2 == 0 and time.monotonic() < deadline:  # pyright: ignore[reportPrivateUsage]
        time.sleep(0.001)
    began = time.monotonic()
    assert _record_state(service, account_id, h) is False
    assert time.monotonic() - began < 1.0
    assert not pause_done.is_set()  # the gate is still held: the pause still waits
    gate.lock.release()
    pauser.join(5)
    assert pause_done.is_set()
    account = h.store.get_account(account_id)
    assert account is not None and account.state is AccountState.WORKING


def test_a_write_waiting_for_the_gate_gives_way_to_a_pause_asked_for_meanwhile(
    h: Harness,
) -> None:
    service = h.service()
    account_id = connect(h, service)
    gate = SignallingLock()
    service._gate = gate  # type: ignore[assignment]  # pyright: ignore[reportPrivateUsage]
    gate.lock.acquire()  # an account operation under way
    results: list[bool] = []
    syncing = start(lambda: results.append(_record_state(service, account_id, h)))
    assert gate.waiting.wait(5)  # the sync waits for the gate
    pause_done = threading.Event()

    def pause() -> None:
        with service.paused():
            pause_done.set()

    pauser = start(pause)
    syncing.join(1.0)
    assert not syncing.is_alive() and results == [False]  # it did not wait for the pause
    gate.lock.release()
    pauser.join(5)
    assert pause_done.is_set()


# --- Remove. ---


def test_remove_deletes_the_account_its_secrets_and_meetings_only_it_supplied(
    h: Harness,
) -> None:
    service = h.service()
    one = connect(h, service, values=WITH_SECRET)
    two = connect(h, service, address="second@example.com")
    put(h, one, "cal-1", "only-one", "shared")
    put(h, two, "cal-1", "shared", "only-two")
    h.notifier.areas.clear()

    service.remove(one)

    assert [a.id for a in h.store.list_accounts()] == [two]
    assert h.store.get_account(one) is None
    assert h.store.list_calendars(one) == []
    assert vault_names(h, one) == [None, None, None]
    assert all(v is not None for v in vault_names(h, two)[1:])
    assert meeting_keys(h) == {"shared", "only-two"}
    (shared,) = [
        m for m in h.store.list_meetings(NOW, NOW + timedelta(days=1)) if m.dedupe_key == "shared"
    ]
    assert {s.account_id for s in shared.sources} == {two}
    assert h.notifier.areas == ["accounts", "agenda"]


def test_remove_of_an_unknown_account(h: Harness) -> None:
    with pytest.raises(UnknownAccount):
        h.service().remove("f" * 32)


def test_a_removal_that_finds_the_account_already_removed_returns(h: Harness) -> None:
    service = h.service()
    account_id = connect(h, service)
    real = h.store.get_account
    calls = {"n": 0}

    def get_account(wanted: str) -> Any:
        found = real(wanted)
        calls["n"] += 1
        if calls["n"] == 1:  # another removal finishes while this one waits for the lock
            h.store.delete_account(account_id)
        return found

    h.store.get_account = get_account  # type: ignore[method-assign]
    h.notifier.areas.clear()
    service.remove(account_id)
    assert h.store.list_accounts() == []
    assert h.notifier.areas == []


@pytest.mark.parametrize("suffix", ["client_secret", "refresh_token", "access_token"])
def test_a_vault_failure_leaves_the_account_listed_and_removing_and_a_retry_finishes(
    db: Database, caplog: pytest.LogCaptureFixture, suffix: str
) -> None:
    caplog.set_level(logging.DEBUG)
    h = harness(db, vault=lambda vault: FailingRemove(vault))
    service = h.service()
    account_id = connect(h, service, values=WITH_SECRET)
    put(h, account_id, "cal-1", "k1")
    vault = h.vault
    assert isinstance(vault, FailingRemove)
    vault.suffix = suffix
    h.notifier.areas.clear()

    with pytest.raises(StoreLocked):
        service.remove(account_id)

    (view,) = service.accounts()
    assert view.id == account_id and view.removing
    account = h.store.get_account(account_id)
    assert account is not None and account.removing
    assert meeting_keys(h) == {"k1"}
    assert "agenda" not in h.notifier.areas

    service.remove(account_id)
    assert h.store.list_accounts() == []
    assert vault_names(h, account_id) == [None, None, None]
    assert meeting_keys(h) == set()
    assert h.notifier.areas[-2:] == ["accounts", "agenda"]
    assert_clean_logs(caplog, None)


def test_a_database_failure_leaves_the_account_removing_and_a_retry_finishes(
    h: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    service = h.service()
    account_id = connect(h, service)
    real = h.store.delete_account
    h.store.delete_account = lambda _id: (_ for _ in ()).throw(  # type: ignore[method-assign]
        DataUnavailable("The database cannot be used: " + FAKE_VENDOR_TEXT)
    )
    with pytest.raises(DataUnavailable):
        service.remove(account_id)
    account = h.store.get_account(account_id)
    assert account is not None and account.removing
    assert vault_names(h, account_id) == [None, None, None]

    h.store.delete_account = real  # type: ignore[method-assign]
    service.remove(account_id)
    assert h.store.list_accounts() == []
    assert_clean_logs(caplog, None)


def test_a_failure_to_mark_the_account_deletes_nothing(h: Harness) -> None:
    service = h.service()
    account_id = connect(h, service)

    def broken(_id: str) -> None:
        raise DataUnavailable("The database cannot be used.")

    h.store.set_removing = broken  # type: ignore[method-assign]
    with pytest.raises(DataUnavailable):
        service.remove(account_id)
    account = h.store.get_account(account_id)
    assert account is not None and not account.removing
    assert all(v is not None for v in vault_names(h, account_id)[1:])
    assert not ACCOUNT_LOCKS.is_retired(account_id)


def test_finish_removals_after_a_restart_finishes_half_removed_accounts(db: Database) -> None:
    h = harness(db, vault=lambda vault: FailingRemove(vault, "refresh_token"))
    service = h.service()
    gone = connect(h, service)
    kept = connect(h, service, address="second@example.com")
    put(h, gone, "cal-1", "k1")
    with pytest.raises(StoreLocked):
        service.remove(gone)
    assert h.base_vault.read(secret_names(gone)[1]) == REFRESH

    # A restart: a new service over the same database and credential store.
    again = h.service()
    h.notifier.areas.clear()
    again.finish_removals()

    assert [a.id for a in h.store.list_accounts()] == [kept]
    assert vault_names(h, gone) == [None, None, None]
    assert meeting_keys(h) == set()
    assert h.notifier.areas == ["accounts", "agenda"]


def test_finish_removals_with_nothing_to_finish_tells_no_one(h: Harness) -> None:
    service = h.service()
    connect(h, service)
    h.notifier.areas.clear()
    service.finish_removals()
    assert len(h.store.list_accounts()) == 1 and h.notifier.areas == []


def test_finish_removals_never_raises(db: Database, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    h = harness(db, vault=lambda vault: FailingRemove(vault, "refresh_token", times=5))
    service = h.service()
    account_id = connect(h, service)
    h.store.set_removing(account_id)
    service.finish_removals()
    account = h.store.get_account(account_id)
    assert account is not None and account.removing
    assert "StoreLocked" in caplog.text
    assert_clean_logs(caplog, None)


def test_remove_all_leaves_no_account_and_no_calendar_vault_name(h: Harness) -> None:
    service = h.service()
    one = connect(h, service, values=WITH_SECRET)
    connect(h, service, address="second@example.com")
    h.store.set_removing(one)
    put(h, one, "cal-1", "k1")
    service.remove_all()
    assert h.store.list_accounts() == []
    assert meeting_keys(h) == set()
    assert no_calendar_names(h)


def test_remove_all_tries_every_account_then_raises(db: Database) -> None:
    h = harness(db, vault=lambda vault: FailingRemove(vault))
    service = h.service()
    one = connect(h, service)
    two = connect(h, service, address="second@example.com")
    vault = h.vault
    assert isinstance(vault, FailingRemove)
    vault.suffix = f"{one}/refresh_token"
    with pytest.raises(StoreLocked):
        service.remove_all()
    assert [a.id for a in h.store.list_accounts()] == [one]
    assert vault_names(h, two) == [None, None, None]
    service.remove_all()
    assert h.store.list_accounts() == [] and no_calendar_names(h)


# --- Removal while a sync holds the account (Review Focus 3). ---


def sync_once(h: Harness, account_id: str, out: list[object]) -> None:
    """What a sync of the account's watched calendar does: read, then write what it read."""
    account = h.store.get_account(account_id)
    assert account is not None
    (calendar,) = [c for c in h.store.list_calendars(account_id) if c.watched]
    provider = h.make_provider(fake_calendar_declaration())
    try:
        result = provider.sync(account, calendar, None, WINDOW)
        out.append(
            h.store.apply_events(
                account_id,
                calendar.calendar_id,
                result.events,
                result.removed_event_ids,
                replace_all=result.full,
                window_start=WINDOW.start,
            )
        )
    except Exception as error:
        out.append(error)


def start(work: Callable[[], object]) -> threading.Thread:
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return thread


def test_removal_while_a_sync_refreshes_waits_and_nothing_comes_back(h: Harness) -> None:
    service = h.service()
    account_id = connect(h, service)
    h.now = NOW + timedelta(hours=2)  # the access token has expired: the sync refreshes it
    v = vendor(h)
    v.token_gate = Gate()
    v.events_gate = Gate()
    out: list[object] = []
    syncer = start(lambda: sync_once(h, account_id, out))
    assert v.token_gate.entered.wait(5)  # the refresh holds the account

    removed: list[object] = []
    remover = start(lambda: removed.append(service.remove(account_id)))
    remover.join(0.2)
    assert remover.is_alive()  # waits for the refresh to end
    account = h.store.get_account(account_id)
    assert account is not None and not account.removing

    v.token_gate.release.set()  # the refreshed token is saved, then the removal runs
    assert v.events_gate.entered.wait(5)
    remover.join(5)
    assert removed == [None]
    v.events_gate.release.set()  # the sync writes what it read
    syncer.join(5)

    assert out == [ChangeSummary()]
    assert meeting_keys(h) == set()
    assert h.store.list_accounts() == [] and h.store.list_calendars(account_id) == []
    assert vault_names(h, account_id) == [None, None, None]


def test_removal_while_a_sync_reads_events_writes_nothing_back(h: Harness) -> None:
    service = h.service()
    account_id = connect(h, service)
    v = vendor(h)
    v.events_gate = Gate()
    out: list[object] = []
    syncer = start(lambda: sync_once(h, account_id, out))
    assert v.events_gate.entered.wait(5)

    service.remove(account_id)  # the read holds no lock: nothing waits
    v.events_gate.release.set()
    syncer.join(5)

    assert out == [ChangeSummary()]
    assert meeting_keys(h) == set()
    assert vault_names(h, account_id) == [None, None, None]


def test_a_refresh_after_a_removal_began_saves_nothing(db: Database) -> None:
    h = harness(db, vault=lambda vault: FailingRemove(vault, "refresh_token", times=5))
    service = h.service()
    account_id = connect(h, service)
    with pytest.raises(StoreLocked):
        service.remove(account_id)
    assert h.base_vault.read(secret_names(account_id)[1]) == REFRESH  # still there
    h.now = NOW + timedelta(hours=2)
    h.vendor.requests.clear()

    out: list[object] = []
    sync_once(h, account_id, out)

    assert len(out) == 1 and isinstance(out[0], CredentialsRejected)
    assert not any(r.url.path == "/token" for r in h.vendor.requests)
    assert h.base_vault.read(secret_names(account_id)[2]) is None
    assert meeting_keys(h) == set()


def test_the_service_and_the_providers_share_one_lock_per_account(h: Harness) -> None:
    service = h.service()
    account_id = connect(h, service)
    assert service.locks is ACCOUNT_LOCKS
    provider = h.make_provider(fake_calendar_declaration())
    assert isinstance(provider, CalendarProvider)
    h.now = NOW + timedelta(hours=2)
    account = h.store.get_account(account_id)
    assert account is not None

    with ACCOUNT_LOCKS.lock_for(account_id):
        h.vendor.requests.clear()
        lister = start(lambda: provider.list_calendars(account))
        lister.join(0.2)
        assert lister.is_alive()  # its refresh waits for the account's lock
        assert not any(r.url.path == "/token" for r in h.vendor.requests)
    lister.join(5)
    assert any(r.url.path == "/token" for r in h.vendor.requests)


def test_account_locks_are_one_per_account_and_retiring_is_remembered() -> None:
    locks = AccountLocks()
    assert locks.lock_for("a" * 32) is locks.lock_for("a" * 32)
    assert locks.lock_for("a" * 32) is not locks.lock_for("b" * 32)
    assert not locks.is_retired("a" * 32)
    locks.retire("a" * 32)
    assert locks.is_retired("a" * 32) and not locks.is_retired("b" * 32)
    assert "a" * 32 not in repr(locks)


# --- Accounts and calendars. ---


def test_accounts_lists_each_account_with_its_state(h: Harness) -> None:
    service = h.service()
    assert service.accounts() == []
    one = connect(h, service)
    two = connect(h, service, address="second@example.com")
    h.store.set_state(two, AccountState.BLOCKED, NOW)
    h.store.set_last_sync(one, NOW)

    first, second = service.accounts()

    assert isinstance(first, AccountView)
    assert (first.id, first.vendor_id, first.address) == (one, FAKE, "person@example.com")
    assert first.state is AccountState.WORKING and first.last_sync_at == NOW
    assert first.state_text == STATE_TEXT[AccountState.WORKING]
    assert not first.removing and not first.calendars_unreachable
    assert first.missing_calendars == ()
    assert second.state is AccountState.BLOCKED and second.last_sync_at is None
    assert second.state_text == STATE_TEXT[AccountState.BLOCKED]
    assert "person@example.com" not in repr(first) and "Example Person" not in repr(first)


def test_calendars_are_read_from_the_vendor_and_only_the_primary_is_watched(
    h: Harness,
) -> None:
    service = h.service()
    account_id = connect(h, service)
    calendars = service.calendars(account_id)
    assert [(c.calendar_id, c.name, c.watched) for c in calendars] == [
        ("cal-1", "Work", True),
        ("cal-2", "Team", False),
    ]
    vendor(h).calendars[1]["name"] = "Team renamed"
    assert service.calendars(account_id)[1].name == "Team renamed"


def test_calendars_of_an_unknown_account(h: Harness) -> None:
    with pytest.raises(UnknownAccount):
        h.service().calendars("f" * 32)


def test_an_unreachable_vendor_keeps_the_previous_choices_and_flags_the_view(
    h: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    service = h.service()
    account_id = connect(h, service)
    service.watch(account_id, ["cal-2"])
    before = h.store.list_calendars(account_id)
    vendor(h).calendar_error = (503, "unavailable")
    h.notifier.areas.clear()

    assert service.calendars(account_id) == before

    (view,) = service.accounts()
    assert view.calendars_unreachable
    assert view.state is AccountState.WORKING  # the account keeps its tokens and state
    assert h.notifier.areas == ["accounts"]
    service.calendars(account_id)
    assert h.notifier.areas == ["accounts"]  # told once

    vendor(h).calendar_error = None
    service.calendars(account_id)
    assert not service.accounts()[0].calendars_unreachable
    assert h.notifier.areas == ["accounts", "accounts"]
    assert_clean_logs(caplog, None)


def test_rejected_access_while_listing_calendars_sets_the_account_state(
    h: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    service = h.service()
    account_id = connect(h, service)
    before = h.store.list_calendars(account_id)
    vendor(h).calendar_error = (400, "invalid_grant")
    assert service.calendars(account_id) == before
    (view,) = service.accounts()
    assert view.state is AccountState.NEEDS_RECONNECT
    assert_clean_logs(caplog, None)


def test_a_rejection_read_before_a_reconnect_finished_does_not_undo_it(h: Harness) -> None:
    """The vendor refuses the old token while a reconnect stores new ones: the account's state
    changed after the listing began, so the stale rejection is not shown."""
    service = h.service()
    account_id = connect(h, service)
    cal_vendor = vendor(h)
    cal_vendor.calendar_error = (400, "invalid_grant")
    answer = CalVendor.__call__

    def reconnect_meanwhile(self: CalVendor, request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/calendars":
            h.store.set_signed_in(
                account_id,
                client_id="the-client-id",
                authority=None,
                registration_source="own",
                now=NOW + timedelta(minutes=1),
            )
        return answer(self, request)

    cal_vendor.__class__ = type("Reconnecting", (CalVendor,), {"__call__": reconnect_meanwhile})
    h.notifier.areas.clear()

    service.calendars(account_id)

    (view,) = service.accounts()
    assert view.state is AccountState.WORKING
    assert h.notifier.areas == []


def test_a_watched_calendar_deleted_at_the_vendor_is_dropped_and_reported(h: Harness) -> None:
    service = h.service()
    account_id = connect(h, service)
    service.watch(account_id, ["cal-1", "cal-2"])
    put(h, account_id, "cal-1", "k1")
    put(h, account_id, "cal-2", "k2")
    vendor(h).calendars = [{"id": "cal-1", "name": "Work", "primary": True}]
    h.notifier.areas.clear()

    calendars = service.calendars(account_id)

    assert [c.calendar_id for c in calendars] == ["cal-1"]
    (view,) = service.accounts()
    assert view.missing_calendars == ("Team",)
    assert "Team" not in repr(view)
    assert meeting_keys(h) == {"k1"}
    assert sorted(h.notifier.areas) == ["accounts", "agenda"]
    # Choosing calendars again clears the report.
    service.watch(account_id, ["cal-1"])
    assert service.accounts()[0].missing_calendars == ()


def test_calendars_of_a_removing_account_are_not_read_from_the_vendor(h: Harness) -> None:
    service = h.service()
    account_id = connect(h, service)
    h.store.set_removing(account_id)
    h.vendor.requests.clear()
    assert [c.calendar_id for c in service.calendars(account_id)] == ["cal-1", "cal-2"]
    assert h.vendor.requests == []


# --- Watch. ---


def test_a_rewatched_calendar_is_read_in_full_again(h: Harness) -> None:
    service = h.service()
    account_id = connect(h, service)
    service.watch(account_id, ["cal-1", "cal-2"])
    h.store.set_position(account_id, "cal-2", "https://fake.test/delta?pos=9", "delta", NOW)
    service.watch(account_id, ["cal-1"])
    h.synced.clear()
    service.watch(account_id, ["cal-1", "cal-2"])
    assert h.synced == [account_id]

    (calendar,) = [c for c in h.store.list_calendars(account_id) if c.calendar_id == "cal-2"]
    assert calendar.position is None
    account = h.store.get_account(account_id)
    assert account is not None
    h.vendor.requests.clear()
    provider = h.make_provider(fake_calendar_declaration())
    result = provider.sync(account, calendar, calendar.position, WINDOW)
    assert result.full
    assert [r.url.path for r in h.vendor.requests] == ["/calendars/cal-2/events"]


def test_watching_another_calendar_starts_a_sync(h: Harness) -> None:
    service = h.service()
    account_id = connect(h, service)
    h.synced.clear()
    h.notifier.areas.clear()
    service.watch(account_id, ["cal-1", "cal-2"])
    assert [c.watched for c in h.store.list_calendars(account_id)] == [True, True]
    assert h.synced == [account_id]
    assert h.notifier.areas == ["accounts"]


def test_unwatching_removes_only_meetings_no_other_watched_calendar_supplies(
    h: Harness,
) -> None:
    service = h.service()
    account_id = connect(h, service)
    service.watch(account_id, ["cal-1", "cal-2"])
    put(h, account_id, "cal-1", "shared", "only-1")
    put(h, account_id, "cal-2", "shared", "only-2")
    h.notifier.areas.clear()

    service.watch(account_id, ["cal-1"])

    assert meeting_keys(h) == {"shared", "only-1"}
    assert h.notifier.areas == ["accounts", "agenda"]


def test_watch_of_an_unknown_or_removing_account(h: Harness) -> None:
    service = h.service()
    with pytest.raises(UnknownAccount):
        service.watch("f" * 32, ["cal-1"])
    account_id = connect(h, service)
    h.store.set_removing(account_id)
    h.synced.clear()
    with pytest.raises(UnknownAccount):
        service.watch(account_id, ["cal-2"])
    assert h.synced == []


def test_a_raising_notifier_or_trigger_does_not_undo_a_removal_or_a_choice(
    h: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    service = h.service()
    one = connect(h, service)
    two = connect(h, service, address="second@example.com")
    h.notifier.error = RuntimeError(FAKE_VENDOR_TEXT)
    h.trigger_error = RuntimeError(FAKE_VENDOR_TEXT)
    service.watch(two, ["cal-1", "cal-2"])
    service.remove(one)
    assert [a.id for a in h.store.list_accounts()] == [two]
    assert [c.watched for c in h.store.list_calendars(two)] == [True, True]
    assert_clean_logs(caplog, None)


def test_tokens_of_other_accounts_are_untouched_by_a_removal(h: Harness) -> None:
    service = h.service()
    one = connect(h, service)
    two = connect(h, service, address="second@example.com")
    before = h.secrets.tokens(two)
    service.remove(one)
    assert (
        h.secrets.tokens(two) == before == StoredTokens(ACCESS, REFRESH, NOW + timedelta(hours=1))
    )


# --- After a backup was restored (item 2.4). ---


def test_restored_drops_the_vault_entries_of_accounts_the_backup_does_not_hold(h: Harness) -> None:
    service = h.service()
    gone = connect(h, service, values=WITH_SECRET)
    kept = connect(h, service, address="second@example.com")
    previous = [a.id for a in service.accounts()]
    h.store.delete_account(gone)  # the restored data does not hold it
    h.notifier.areas.clear()
    with service.paused():
        service.restored(previous)
    assert vault_names(h, gone) == [None, None, None]
    assert ACCOUNT_LOCKS.is_retired(gone)
    assert vault_names(h, kept)[1] is not None  # its refresh token stays
    assert not ACCOUNT_LOCKS.is_retired(kept)
    assert h.notifier.areas == []  # restore tells every area once, itself


def test_restored_drops_a_stale_unreachable_note(h: Harness) -> None:
    service = h.service()
    account_id = connect(h, service)
    vendor(h).calendar_error = (503, "unavailable")
    service.calendars(account_id)
    assert service.accounts()[0].calendars_unreachable
    with service.paused():
        service.restored([account_id])
    assert not service.accounts()[0].calendars_unreachable


def restored_row(h: Harness, vendor_id: str, source: str, address: str = "a@example.com") -> str:
    """An account row as a backup brings it back."""
    own = source == "own"
    return h.store.add_account(
        vendor_id=vendor_id,
        address=address,
        display_name="Example Person",
        client_id="the-client-id" if own else "",
        authority=None,
        registration_source="own" if own else "builtin",
        now=NOW,
    ).id


@pytest.mark.parametrize(
    ("source", "secret", "expected"),
    [
        ("builtin", "fake-own-secret", AccountState.NEEDS_RECONNECT),
        ("builtin", None, AccountState.WORKING),
        ("own", None, AccountState.NEEDS_RECONNECT),
        ("own", "fake-own-secret", AccountState.WORKING),
    ],
)
def test_restored_marks_an_account_whose_row_and_vault_disagree(
    db: Database, source: str, secret: str | None, expected: AccountState
) -> None:
    h = GoogleHarness(db)  # Google declares a required client secret
    account_id = restored_row(h, "google", source)
    h.secrets.save_client_secret(account_id, secret)
    h.secrets.save_tokens(account_id, StoredTokens(ACCESS, REFRESH, NOW))
    service = h.service()
    with service.paused():
        service.restored([account_id])
    account = h.store.get_account(account_id)
    assert account is not None and account.state is expected
    assert h.secrets.client_secret(account_id) == secret  # nothing is removed
    assert h.secrets.tokens(account_id) is not None
    assert h.notifier.areas == []


def test_restored_leaves_an_own_account_whose_vendor_needs_no_secret(h: Harness) -> None:
    service = h.service()
    account_id = restored_row(h, "microsoft", "own")
    with service.paused():
        service.restored([account_id])
    account = h.store.get_account(account_id)
    assert account is not None and account.state is AccountState.WORKING


def test_an_account_left_unchecked_by_a_locked_restore_is_found_at_its_next_refresh(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = GoogleHarness(db)
    account_id = restored_row(h, "google", "own")
    h.secrets.save_tokens(account_id, StoredTokens(ACCESS, REFRESH, NOW))
    service = h.service()
    read = h.secrets.client_secret

    def locked(_account_id: str) -> str | None:
        raise StoreLocked("The keyring is locked.")

    monkeypatch.setattr(h.secrets, "client_secret", locked)
    with service.paused():
        service.restored([account_id])
    account = h.store.get_account(account_id)
    assert account is not None and account.state is AccountState.WORKING

    # Still locked at the refresh: as before, the state is not touched.
    with pytest.raises(StoreLocked):
        service.calendars(account_id)
    account = h.store.get_account(account_id)
    assert account is not None and account.state is AccountState.WORKING

    monkeypatch.setattr(h.secrets, "client_secret", read)  # unlocked
    service.calendars(account_id)

    account = h.store.get_account(account_id)
    assert account is not None and account.state is AccountState.NEEDS_RECONNECT
    assert h.vendor.requests == []
    assert h.secrets.tokens(account_id) is not None


def test_restored_with_a_locked_store_asks_once_and_never_raises(
    db: Database, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    h = GoogleHarness(db)
    ids = [restored_row(h, "google", "own", f"{n}@example.com") for n in ("a", "b")]
    asked: list[str] = []

    def locked(account_id: str) -> str | None:
        asked.append(account_id)
        raise StoreLocked("The keyring is locked.")

    monkeypatch.setattr(h.secrets, "client_secret", locked)
    service = h.service()
    with service.paused():
        service.restored(ids)
    assert len(asked) == 1
    assert "StoreLocked" in caplog.text
    assert_clean_logs(caplog, None)


def test_remove_all_leaves_telling_the_ui_to_its_caller(h: Harness) -> None:
    service = h.service()
    connect(h, service)
    h.notifier.areas.clear()
    with service.paused():
        service.remove_all()
    assert h.store.list_accounts() == [] and h.notifier.areas == []


def test_restored_brings_back_an_account_removed_earlier_in_this_run(h: Harness) -> None:
    service = h.service()
    account_id = connect(h, service)
    account = h.store.get_account(account_id)
    assert account is not None
    service.remove(account_id)
    assert ACCOUNT_LOCKS.is_retired(account_id)
    h.store.add_account(  # the backup held it
        account_id=account_id,
        vendor_id=account.vendor_id,
        address=account.address,
        display_name=account.display_name,
        client_id=account.client_id,
        authority=account.authority,
        registration_source="own",
        now=NOW,
    )
    with service.paused():
        service.restored([])
    assert not ACCOUNT_LOCKS.is_retired(account_id)


def test_restored_never_raises_and_logs_only_the_error_type(
    db: Database, caplog: pytest.LogCaptureFixture
) -> None:
    h = harness(db, vault=lambda vault: FailingRemove(vault, times=99))
    service = h.service()
    gone = connect(h, service)
    vault = h.vault
    assert isinstance(vault, FailingRemove)
    vault.suffix = f"{gone}/refresh_token"
    h.store.delete_account(gone)
    with service.paused():
        service.restored([gone])
    assert "StoreLocked" in caplog.text
    assert_clean_logs(caplog, None)


def test_restored_with_unreadable_data_never_raises(
    h: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    service = h.service()
    h.store._db.close()  # pyright: ignore[reportPrivateUsage]
    with service.paused():
        service.restored(["0" * 32])
    assert "were not tidied" in caplog.text


@pytest.mark.parametrize(
    ("env_empty", "expected"),
    [(True, BUILTIN_MISSING_TEXT), (False, state_text(AccountState.NEEDS_RECONNECT, "builtin"))],
    ids=["no-builtin", "builtin"],
)
def test_a_builtin_account_to_reconnect_says_when_the_build_has_no_registration(
    db: Database, env_empty: bool, expected: str
) -> None:
    h = Harness(db, builtins=fake_builtins({}) if env_empty else fake_builtins())
    account = h.store.add_account(
        vendor_id="microsoft",
        address="person@example.com",
        display_name="Example Person",
        client_id="",
        authority=None,
        registration_source="builtin",
        now=NOW,
    )
    h.store.set_state(account.id, AccountState.NEEDS_RECONNECT, NOW)
    (view,) = h.service().accounts()
    assert view.state_text == expected


def test_a_builtin_account_is_shown_blank_and_its_vault_secret_is_never_read(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = harness(db)
    account_id = connect_microsoft(h, h.service())
    h.secrets.save_client_secret(account_id, "fake-leftover-secret")

    def refuse(_account_id: str) -> str | None:
        raise AssertionError("the vault must not be read for a built-in account")

    monkeypatch.setattr(h.secrets, "client_secret", refuse)
    service = h.service()

    blank = MaskedRegistration(client_id="", authority=None, client_secret=None)
    assert service.masked_registrations()[account_id] == blank
    assert service.masked_registration(account_id) == blank
