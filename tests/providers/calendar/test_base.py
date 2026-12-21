"""The calendar provider base class (design D2), exercised through the fake vendor."""

import json
import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest

from scribe.core.calendar_types import (
    AccountRecord,
    AccountState,
    Grant,
    Platform,
    ProviderProblem,
    RawCalendar,
    RawChanges,
    StoredTokens,
    TokenResponse,
    VendorProblem,
    WatchedCalendar,
    Window,
)
from scribe.core.ports import (
    CredentialsRejected,
    NotSupported,
    VendorFailed,
    VendorUnreachable,
)
from scribe.core.registry import Registration
from scribe.providers.calendar.base import MAX_PAGES, ReadOnlyHttp, WriteRefused
from tests.fakes.calendar_vendor import (
    FAKE_BASE,
    FakeAccountSecrets,
    FakeCalendarProvider,
)

NOW = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)
WINDOW = Window(start=NOW, end=NOW + timedelta(days=14))
REDIRECT = "http://127.0.0.1:53123/"
REGISTRATION = Registration({"client_id": "client-1"})
ACCOUNT_ID = "acc-1"
EVENTS_PATH = "/calendars/cal-1/events"

Handler = Callable[[httpx2.Request], httpx2.Response]


def _account(account_id: str = ACCOUNT_ID) -> AccountRecord:
    return AccountRecord(
        id=account_id,
        vendor_id="fake-calendar",
        address="someone@example.test",
        display_name="Someone",
        client_id="client-1",
        authority=None,
        registration_source="own",
        state=AccountState.WORKING,
        state_changed_at=NOW,
        last_sync_at=None,
        removing=False,
    )


def _calendar(position: str | None = None) -> WatchedCalendar:
    return WatchedCalendar(
        account_id=ACCOUNT_ID,
        calendar_id="cal-1",
        name="Calendar",
        is_primary=True,
        watched=True,
        position=position,
        position_kind=None,
        synced_through=None,
    )


def _json(
    body: object, status: int = 200, headers: dict[str, str] | None = None
) -> httpx2.Response:
    return httpx2.Response(status, content=json.dumps(body).encode(), headers=headers)


def _event(event_id: str = "e1", **fields: Any) -> dict[str, Any]:
    start = NOW + timedelta(hours=1)
    item: dict[str, Any] = {
        "id": event_id,
        "start": start.isoformat(),
        "end": (start + timedelta(minutes=30)).isoformat(),
        "title": f"Title {event_id}",
    }
    item.update(fields)
    return item


def _page(
    items: list[dict[str, Any]] | None = None,
    *,
    removed: list[str] | None = None,
    next_page: str | None = None,
    position: str | None = "https://fake.test/delta?pos=next",
) -> dict[str, Any]:
    return {
        "items": items or [],
        "removed": removed or [],
        "next": next_page,
        "position": None if next_page else position,
    }


def _token_body(
    access: str = "fresh-access", refresh: str | None = "fresh-refresh"
) -> dict[str, Any]:
    body: dict[str, Any] = {"access_token": access, "expires_in": 3600}
    if refresh is not None:
        body["refresh_token"] = refresh
    return body


class Server:
    """A scripted vendor: routes by method and path, records every request."""

    def __init__(self, log: list[str] | None = None) -> None:
        self.routes: dict[tuple[str, str], Handler] = {}
        self.requests: list[httpx2.Request] = []
        self.log = log if log is not None else []
        self._lock = threading.Lock()

    def on(self, method: str, path: str, handler: Handler) -> None:
        self.routes[(method, path)] = handler

    def on_json(self, method: str, path: str, *bodies: object) -> None:
        """Answer with `bodies` in turn, repeating the last one."""
        remaining = list(bodies)

        def handler(_: httpx2.Request) -> httpx2.Response:
            body = remaining.pop(0) if len(remaining) > 1 else remaining[0]
            return body if isinstance(body, httpx2.Response) else _json(body)

        self.on(method, path, handler)

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        with self._lock:
            self.requests.append(request)
            self.log.append(f"{request.method} {request.url.path}")
        handler = self.routes.get((request.method, request.url.path))
        if handler is None:
            return _json({"error": "not_found"}, 404)
        return handler(request)

    def paths(self, method: str = "GET") -> list[str]:
        return [r.url.path for r in self.requests if r.method == method]


class Sleeper:
    def __init__(self) -> None:
        self.waits: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)


def _provider(
    server: Server,
    secrets: FakeAccountSecrets,
    *,
    cls: type[FakeCalendarProvider] = FakeCalendarProvider,
    sleeper: Sleeper | None = None,
) -> FakeCalendarProvider:
    http = httpx2.Client(transport=httpx2.MockTransport(server))
    return cls(http, secrets, lambda: NOW, sleep=sleeper or Sleeper())


def _valid_tokens(access: str = "stored-access") -> StoredTokens:
    return StoredTokens(
        access_token=access, refresh_token="stored-refresh", expires_at=NOW + timedelta(hours=1)
    )


def _expired_tokens() -> StoredTokens:
    return StoredTokens(
        access_token="old-access", refresh_token="stored-refresh", expires_at=NOW - timedelta(1)
    )


@pytest.fixture
def secrets() -> FakeAccountSecrets:
    store = FakeAccountSecrets()
    store.stored[ACCOUNT_ID] = _valid_tokens()
    return store


def _sync(
    provider: FakeCalendarProvider, position: str | None = None, account_id: str = ACCOUNT_ID
):
    return provider.sync(_account(account_id), _calendar(position), position, WINDOW)


# --- Sign-in ---


def test_sign_in_request_has_pkce_s256_the_declared_scopes_and_a_state() -> None:
    provider = _provider(Server(), FakeAccountSecrets())
    request = provider.sign_in_request(REGISTRATION, REDIRECT)
    query = parse_qs(urlsplit(request.url).query)
    assert query["code_challenge_method"] == ["S256"]
    assert query["scope"][0].split(" ") == ["read"]
    assert query["state"] == [request.state]
    assert len(request.state) >= 32
    assert query["redirect_uri"] == [REDIRECT]
    # The challenge is the S256 of the verifier the caller keeps.
    import base64
    import hashlib

    digest = hashlib.sha256(request.verifier.encode("ascii")).digest()
    assert query["code_challenge"] == [base64.urlsafe_b64encode(digest).decode().rstrip("=")]
    second = provider.sign_in_request(REGISTRATION, REDIRECT)
    assert second.state != request.state and second.verifier != request.verifier


class _WidensScopes(FakeCalendarProvider):
    def _authorize_url(
        self, registration: Registration, challenge: str, state: str, redirect_uri: str
    ) -> str:
        url = super()._authorize_url(registration, challenge, state, redirect_uri)
        return url.replace("scope=read", "scope=read+write")


class _PlainChallenge(FakeCalendarProvider):
    def _authorize_url(
        self, registration: Registration, challenge: str, state: str, redirect_uri: str
    ) -> str:
        url = super()._authorize_url(registration, challenge, state, redirect_uri)
        return url.replace("code_challenge_method=S256", "code_challenge_method=plain")


@pytest.mark.parametrize("cls", [_WidensScopes, _PlainChallenge])
def test_a_sign_in_url_that_breaks_the_rules_is_refused(cls: type[FakeCalendarProvider]) -> None:
    provider = _provider(Server(), FakeAccountSecrets(), cls=cls)
    with pytest.raises(ValueError):
        provider.sign_in_request(REGISTRATION, REDIRECT)


def test_complete_sign_in_exchanges_the_code_and_reads_the_identity() -> None:
    server = Server()
    server.on_json("POST", "/token", _token_body())
    server.on_json("GET", "/me", {"address": "me@example.test", "name": "Me"})
    provider = _provider(server, FakeAccountSecrets())

    identity, tokens = provider.complete_sign_in(REGISTRATION, "the-code", "the-verifier", REDIRECT)

    assert (identity.address, identity.display_name) == ("me@example.test", "Me")
    assert tokens.access_token == "fresh-access"
    assert tokens.refresh_token == "fresh-refresh"
    assert tokens.expires_at == NOW + timedelta(hours=1)
    form = parse_qs(server.requests[0].content.decode())
    assert form["grant_type"] == ["authorization_code"]
    assert form["code"] == ["the-code"]
    assert form["code_verifier"] == ["the-verifier"]
    me = server.requests[1]
    assert me.headers["Authorization"] == "Bearer fresh-access"


def test_a_code_exchange_is_not_repeated_after_a_failed_connection() -> None:
    server = Server()
    server.on("POST", "/token", lambda _: _json({}, 503))
    sleeper = Sleeper()
    provider = _provider(server, FakeAccountSecrets(), sleeper=sleeper)
    with pytest.raises(VendorUnreachable):
        provider.complete_sign_in(REGISTRATION, "code", "verifier", REDIRECT)
    assert server.paths("POST") == ["/token"]
    assert sleeper.waits == []


@pytest.mark.parametrize(
    ("code", "problem"),
    [
        ("admin_consent", VendorProblem.ADMIN_CONSENT_REQUIRED),
        ("blocked", VendorProblem.BLOCKED_BY_POLICY),
        ("invalid_grant", VendorProblem.ACCESS_REVOKED),
    ],
)
def test_sign_in_rejections_carry_the_problem(code: str, problem: VendorProblem) -> None:
    server = Server()
    server.on_json(
        "POST", "/token", _json({"error": code, "error_description": "SECRET-VENDOR-TEXT"}, 400)
    )
    provider = _provider(server, FakeAccountSecrets())
    with pytest.raises(CredentialsRejected) as caught:
        provider.complete_sign_in(REGISTRATION, "code", "verifier", REDIRECT)
    assert caught.value.problem is problem
    assert caught.value.__cause__ is None and caught.value.__suppress_context__
    assert "SECRET" not in str(caught.value)


# --- Tokens ---


def _server_with_events(log: list[str] | None = None) -> Server:
    server = Server(log)
    server.on_json("POST", "/token", _token_body())
    server.on_json("GET", EVENTS_PATH, _page([_event()]))
    return server


def test_a_valid_stored_token_is_used_without_a_refresh(secrets: FakeAccountSecrets) -> None:
    server = _server_with_events()
    _sync(_provider(server, secrets))
    assert server.paths("POST") == []
    assert server.requests[0].headers["Authorization"] == "Bearer stored-access"


def test_a_token_about_to_expire_is_refreshed(secrets: FakeAccountSecrets) -> None:
    secrets.stored[ACCOUNT_ID] = StoredTokens(
        access_token="old", refresh_token="r", expires_at=NOW + timedelta(seconds=20)
    )
    server = _server_with_events()
    _sync(_provider(server, secrets))
    assert server.paths("POST") == ["/token"]


def test_an_expired_token_is_refreshed_once_and_saved_before_it_is_used() -> None:
    log: list[str] = []
    secrets = FakeAccountSecrets(log)
    secrets.stored[ACCOUNT_ID] = _expired_tokens()
    server = _server_with_events(log)

    _sync(_provider(server, secrets))

    assert log == ["POST /token", f"save_tokens {ACCOUNT_ID}", f"GET {EVENTS_PATH}"]
    saved = secrets.stored[ACCOUNT_ID]
    assert saved.access_token == "fresh-access"
    assert saved.refresh_token == "fresh-refresh"
    assert saved.expires_at == NOW + timedelta(hours=1)
    form = parse_qs(server.requests[0].content.decode())
    assert form["grant_type"] == ["refresh_token"]
    assert form["refresh_token"] == ["stored-refresh"]
    assert server.requests[1].headers["Authorization"] == "Bearer fresh-access"


def test_a_refresh_without_a_new_refresh_token_keeps_the_old_one() -> None:
    secrets = FakeAccountSecrets()
    secrets.stored[ACCOUNT_ID] = _expired_tokens()
    server = Server()
    server.on_json("POST", "/token", _token_body(refresh=None))
    server.on_json("GET", EVENTS_PATH, _page())
    _sync(_provider(server, secrets))
    assert secrets.stored[ACCOUNT_ID].refresh_token == "stored-refresh"


def test_a_refresh_sends_the_client_secret_from_the_vault() -> None:
    secrets = FakeAccountSecrets()
    secrets.stored[ACCOUNT_ID] = _expired_tokens()
    secrets.secrets[ACCOUNT_ID] = "the-client-secret"
    server = _server_with_events()
    _sync(_provider(server, secrets))
    form = parse_qs(server.requests[0].content.decode())
    assert form["client_secret"] == ["the-client-secret"]
    assert form["client_id"] == ["client-1"]


def test_two_syncs_of_one_account_refresh_once() -> None:
    """Review Focus 2: the second caller waits for the first refresh and reuses it."""
    secrets = FakeAccountSecrets()
    secrets.stored[ACCOUNT_ID] = _expired_tokens()
    server = Server()

    def slow_token(_: httpx2.Request) -> httpx2.Response:
        time.sleep(0.2)
        return _json(_token_body())

    server.on("POST", "/token", slow_token)
    server.on_json("GET", EVENTS_PATH, _page())
    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def run() -> None:
        provider = _provider(server, secrets)  # one provider per call, as the service builds them
        barrier.wait()
        try:
            _sync(provider)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert errors == []
    assert server.paths("POST") == ["/token"]
    assert [r.headers["Authorization"] for r in server.requests if r.method == "GET"] == [
        "Bearer fresh-access",
        "Bearer fresh-access",
    ]


def test_an_account_without_tokens_needs_a_reconnect() -> None:
    server = _server_with_events()
    with pytest.raises(CredentialsRejected) as caught:
        _sync(_provider(server, FakeAccountSecrets()))
    assert caught.value.problem is VendorProblem.ACCESS_REVOKED
    assert server.requests == []


def test_a_revoked_refresh_token_is_rejected_and_nothing_is_saved() -> None:
    secrets = FakeAccountSecrets()
    secrets.stored[ACCOUNT_ID] = _expired_tokens()
    server = Server()
    server.on_json(
        "POST",
        "/token",
        _json({"error": "invalid_grant", "error_description": "SECRET-VENDOR-TEXT"}, 400),
    )
    with pytest.raises(CredentialsRejected) as caught:
        _sync(_provider(server, secrets))
    assert caught.value.problem is VendorProblem.ACCESS_REVOKED
    assert secrets.log == []
    assert server.paths("GET") == []


# --- Retries and error mapping ---


def test_rate_limited_waits_for_retry_after_then_succeeds(secrets: FakeAccountSecrets) -> None:
    server = Server()
    server.on_json("GET", EVENTS_PATH, _json({}, 429, {"Retry-After": "2"}), _page([_event()]))
    sleeper = Sleeper()
    result = _sync(_provider(server, secrets, sleeper=sleeper))
    assert len(result.events) == 1
    assert len(sleeper.waits) == 1 and sleeper.waits[0] >= 2


class _RaisesRateLimited(FakeCalendarProvider):
    calls = 0

    def _fetch_changes(
        self, http: ReadOnlyHttp, token: str, calendar_id: str, position: str | None, window: Window
    ) -> RawChanges:
        type(self).calls += 1
        if type(self).calls == 1:
            raise ProviderProblem(VendorProblem.RATE_LIMITED, retry_after=2)
        return super()._fetch_changes(http, token, calendar_id, position, window)


def test_a_hook_raising_rate_limited_is_retried_after_its_wait(
    secrets: FakeAccountSecrets,
) -> None:
    server = _server_with_events()
    sleeper = Sleeper()
    result = _sync(_provider(server, secrets, cls=_RaisesRateLimited, sleeper=sleeper))
    assert len(result.events) == 1
    assert sleeper.waits == [2]


def test_unreachable_three_times_raises_vendor_unreachable(secrets: FakeAccountSecrets) -> None:
    server = Server()
    server.on("GET", EVENTS_PATH, lambda _: _json({"error_description": "SECRET-VENDOR-TEXT"}, 503))
    sleeper = Sleeper()
    with pytest.raises(VendorUnreachable) as caught:
        _sync(_provider(server, secrets, sleeper=sleeper))
    assert caught.value.problem is VendorProblem.UNREACHABLE
    assert len(server.paths()) == 3
    assert len(sleeper.waits) == 2
    assert all(wait > 0 for wait in sleeper.waits)
    assert "SECRET" not in str(caught.value)


def test_a_connection_error_is_unreachable(secrets: FakeAccountSecrets) -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("SECRET-VENDOR-TEXT", request=request)

    server = Server()
    server.on("GET", EVENTS_PATH, refuse)
    with pytest.raises(VendorUnreachable) as caught:
        _sync(_provider(server, secrets))
    assert len(server.paths()) == 3
    assert "SECRET" not in str(caught.value)


def test_still_rate_limited_after_three_tries_is_unreachable_with_retry_after(
    secrets: FakeAccountSecrets,
) -> None:
    server = Server()
    server.on("GET", EVENTS_PATH, lambda _: _json({}, 429, {"Retry-After": "3"}))
    with pytest.raises(VendorUnreachable) as caught:
        _sync(_provider(server, secrets))
    assert caught.value.problem is VendorProblem.RATE_LIMITED
    assert caught.value.retry_after == 3


def test_a_retry_after_too_long_to_wait_is_not_waited_for(secrets: FakeAccountSecrets) -> None:
    server = Server()
    server.on("GET", EVENTS_PATH, lambda _: _json({}, 429, {"Retry-After": "3600"}))
    sleeper = Sleeper()
    with pytest.raises(VendorUnreachable) as caught:
        _sync(_provider(server, secrets, sleeper=sleeper))
    assert sleeper.waits == []
    assert len(server.paths()) == 1
    assert caught.value.retry_after == 3600


@pytest.mark.parametrize(
    ("response", "exception", "problem"),
    [
        (_json({"error": "invalid_grant"}, 401), CredentialsRejected, VendorProblem.ACCESS_REVOKED),
        (
            _json({"error": "admin_consent"}, 403),
            CredentialsRejected,
            VendorProblem.ADMIN_CONSENT_REQUIRED,
        ),
        (_json({"error": "blocked"}, 403), CredentialsRejected, VendorProblem.BLOCKED_BY_POLICY),
        (_json({"error": "strange"}, 400), VendorFailed, VendorProblem.OTHER),
        (httpx2.Response(200, content=b"not json"), VendorFailed, VendorProblem.OTHER),
    ],
)
def test_vendor_problems_map_to_the_core_exceptions(
    secrets: FakeAccountSecrets,
    response: httpx2.Response,
    exception: type[CredentialsRejected | VendorFailed],
    problem: VendorProblem,
) -> None:
    server = Server()
    server.on("GET", EVENTS_PATH, lambda _: response)
    with pytest.raises(exception) as caught:
        _sync(_provider(server, secrets))
    assert caught.value.problem is problem
    assert caught.value.__cause__ is None and caught.value.__suppress_context__
    assert len(server.paths()) == 1


# --- Reading changes ---


def test_a_full_read_returns_events_and_the_new_position(secrets: FakeAccountSecrets) -> None:
    server = Server()
    server.on_json("GET", EVENTS_PATH, _page([_event("e1"), _event("e2")]))
    result = _sync(_provider(server, secrets))
    assert result.full is True
    assert [e.event_id for e in result.events] == ["e1", "e2"]
    assert result.position == "https://fake.test/delta?pos=next"
    query = parse_qs(server.requests[0].url.query.decode())
    assert query["start"] == [WINDOW.start.isoformat()]
    assert query["end"] == [WINDOW.end.isoformat()]


def test_an_incremental_read_uses_the_position(secrets: FakeAccountSecrets) -> None:
    server = Server()
    server.on_json("GET", "/delta", _page([_event("e1")], removed=["gone"]))
    result = _sync(_provider(server, secrets), position=f"{FAKE_BASE}/delta?pos=old")
    assert result.full is False
    assert [e.event_id for e in result.events] == ["e1"]
    assert result.removed_event_ids == ["gone"]
    assert server.requests[0].url.params["pos"] == "old"


def test_an_invalid_position_is_dropped_for_a_full_read(secrets: FakeAccountSecrets) -> None:
    server = Server()
    server.on_json("GET", "/delta", _json({"error": "sync_state_gone"}, 410))
    server.on_json("GET", EVENTS_PATH, _page([_event("e1")]))
    result = _sync(_provider(server, secrets), position=f"{FAKE_BASE}/delta?pos=old")
    assert server.paths() == ["/delta", EVENTS_PATH]
    assert "pos" not in server.requests[1].url.params
    assert result.full is True
    assert [e.event_id for e in result.events] == ["e1"]


class _NoDelta(FakeCalendarProvider):
    capabilities: ClassVar[frozenset[str]] = frozenset({"multiple-calendars"})


def test_a_vendor_without_delta_sync_is_read_fully(secrets: FakeAccountSecrets) -> None:
    server = Server()
    server.on_json("GET", EVENTS_PATH, _page([_event()]))
    result = _sync(_provider(server, secrets, cls=_NoDelta), position=f"{FAKE_BASE}/delta?x=1")
    assert server.paths() == [EVENTS_PATH]
    assert result.full is True


def test_pages_are_followed(secrets: FakeAccountSecrets) -> None:
    server = Server()
    server.on_json("GET", EVENTS_PATH, _page([_event("e1")], next_page=f"{FAKE_BASE}/page?n=2"))
    server.on_json("GET", "/page", _page([_event("e2")], position="pos-final"))
    result = _sync(_provider(server, secrets))
    assert [e.event_id for e in result.events] == ["e1", "e2"]
    assert result.position == "pos-final"


def test_a_next_link_that_never_ends_stops_at_the_page_cap(
    secrets: FakeAccountSecrets, caplog: pytest.LogCaptureFixture
) -> None:
    """Review Focus 1: the read stops, keeps what it read, keeps no position, and is not
    `full` (the caller must not replace the calendar with a partial read)."""
    server = Server()
    server.on_json("GET", EVENTS_PATH, _page([_event("e0")], next_page=f"{FAKE_BASE}/page"))
    counter = iter(range(1, 1000))

    def forever(_: httpx2.Request) -> httpx2.Response:
        return _json(_page([_event(f"e{next(counter)}")], next_page=f"{FAKE_BASE}/page"))

    server.on("GET", "/page", forever)
    caplog.set_level(logging.DEBUG)
    result = _sync(_provider(server, secrets))
    assert MAX_PAGES == 50
    assert len(server.paths()) == 50
    assert len(result.events) == 50
    assert result.position is None
    assert result.full is False
    assert any(r.levelno == logging.WARNING for r in caplog.records)


def test_a_capped_incremental_read_keeps_no_position(secrets: FakeAccountSecrets) -> None:
    server = Server()

    def forever(_: httpx2.Request) -> httpx2.Response:
        # Every page also offers a position: none may be kept, as it would skip unread pages.
        body = _page([_event()], next_page=f"{FAKE_BASE}/delta?pos=more")
        body["position"] = "https://fake.test/delta?pos=skips-pages"
        return _json(body)

    server.on("GET", "/delta", forever)
    result = _sync(_provider(server, secrets), position=f"{FAKE_BASE}/delta?pos=old")
    assert len(server.paths()) == MAX_PAGES
    assert result.position is None
    assert result.full is False


def test_bad_events_are_skipped_and_the_rest_kept(secrets: FakeAccountSecrets) -> None:
    """Review Focus 1: no start, no id, not an object, or one the hook drops."""
    no_start = _event("bad1")
    del no_start["start"]
    no_id = _event("bad2")
    del no_id["id"]
    naive = _event("bad3", start="2026-12-17T10:00:00", end="2026-12-17T11:00:00")
    backwards = _event("bad4", end=NOW.isoformat())
    items: list[Any] = [
        _event("ok1"),
        no_start,
        no_id,
        naive,
        backwards,
        "not an event",
        _event("ignored", ignore=True),
        _event("ok2"),
    ]
    server = Server()
    server.on_json("GET", EVENTS_PATH, {"items": items, "position": "p"})
    result = _sync(_provider(server, secrets))
    assert [e.event_id for e in result.events] == ["ok1", "ok2"]


def test_declined_all_day_and_cancelled_are_left_out_and_reported_removed(
    secrets: FakeAccountSecrets,
) -> None:
    items = [
        _event("declined", response="declined"),
        _event("all-day", all_day=True),
        _event("cancelled", status="cancelled"),
        _event("tentative-answer", response="tentative"),
        _event("tentative-status", status="tentative"),
        _event("unanswered", response="not_answered"),
        _event("unknown"),
        _event("accepted", response="accepted"),
    ]
    server = Server()
    server.on_json("GET", EVENTS_PATH, _page(items))
    result = _sync(_provider(server, secrets))
    assert [e.event_id for e in result.events] == [
        "tentative-answer",
        "tentative-status",
        "unanswered",
        "unknown",
        "accepted",
    ]
    assert result.removed_event_ids == ["declined", "all-day", "cancelled"]


def test_events_become_source_events(secrets: FakeAccountSecrets) -> None:
    item = _event(
        "e1",
        start="2026-12-17T12:00:00+02:00",
        end="2026-12-17T12:30:00+02:00",
        title="Planning",
        etag="tag-1",
        organiser_name="Org",
        organiser_address="org@example.test",
        join_url="https://teams.microsoft.com/l/meetup-join/abc",
    )
    server = Server()
    server.on_json("GET", EVENTS_PATH, _page([item]))
    [event] = _sync(_provider(server, secrets)).events
    assert event.account_id == ACCOUNT_ID
    assert event.calendar_id == "cal-1"
    assert event.event_id == "e1"
    assert event.etag == "tag-1"
    assert event.title == "Planning"
    assert event.start == datetime(2026, 12, 17, 10, 0, tzinfo=UTC)
    assert event.start.tzinfo is UTC and event.end.tzinfo is UTC
    assert event.end == datetime(2026, 12, 17, 10, 30, tzinfo=UTC)
    assert event.organiser_name == "Org"
    assert event.organiser_address == "org@example.test"
    assert event.platform is Platform.TEAMS
    assert event.join_url == "https://teams.microsoft.com/l/meetup-join/abc"


@pytest.mark.parametrize(
    ("fields", "dedupe_key", "series_key"),
    [
        ({"ical_uid": "UID-1"}, "UID-1|", "UID-1"),
        ({"ical_uid": "UID-1", "series_key": "S-1"}, "UID-1|", "S-1"),
        (
            {"location": "https://zoom.us/j/123?pwd=x"},
            "join:https://zoom.us/j/123",
            None,
        ),
        ({}, f"src:{ACCOUNT_ID}:e1", None),
    ],
)
def test_dedupe_and_series_keys(
    secrets: FakeAccountSecrets, fields: dict[str, Any], dedupe_key: str, series_key: str | None
) -> None:
    server = Server()
    server.on_json("GET", EVENTS_PATH, _page([_event("e1", **fields)]))
    [event] = _sync(_provider(server, secrets)).events
    assert event.dedupe_key == dedupe_key
    assert event.series_key == series_key


class _NoJoinData(FakeCalendarProvider):
    capabilities: ClassVar[frozenset[str]] = frozenset({"delta-sync", "response-status"})


def test_structured_join_links_are_used_only_when_declared(secrets: FakeAccountSecrets) -> None:
    item = _event(
        "e1",
        join_url="https://teams.microsoft.com/l/meetup-join/abc",
        description="Join at https://meet.google.com/abc-defg-hij",
    )
    server = Server()
    server.on_json("GET", EVENTS_PATH, _page([item]))
    [declared] = _sync(_provider(server, secrets)).events
    [undeclared] = _sync(_provider(server, secrets, cls=_NoJoinData)).events
    assert declared.platform is Platform.TEAMS
    assert undeclared.platform is Platform.MEET


def test_list_calendars(secrets: FakeAccountSecrets) -> None:
    server = Server()
    server.on_json(
        "GET",
        "/calendars",
        {
            "value": [
                {"id": "cal-1", "name": "Work", "primary": True},
                {"id": "cal-2", "name": "Team"},
                {"id": "", "name": "No id"},
                {"id": "cal-2", "name": "Again"},
            ]
        },
    )
    calendars = _provider(server, secrets).list_calendars(_account())
    assert [(c.id, c.name, c.is_primary) for c in calendars] == [
        ("cal-1", "Work", True),
        ("cal-2", "Team", False),
    ]
    assert server.requests[0].headers["Authorization"] == "Bearer stored-access"


# --- No writes ---


class _Writes(FakeCalendarProvider):
    def _fetch_changes(
        self, http: ReadOnlyHttp, token: str, calendar_id: str, position: str | None, window: Window
    ) -> RawChanges:
        http.request("POST", f"{FAKE_BASE}/calendars/{calendar_id}/events/e1/accept")
        return RawChanges()


class _SendsDelete(FakeCalendarProvider):
    def _fetch_changes(
        self, http: ReadOnlyHttp, token: str, calendar_id: str, position: str | None, window: Window
    ) -> RawChanges:
        http.send(httpx2.Request("DELETE", f"{FAKE_BASE}/calendars/{calendar_id}/events/e1"))
        return RawChanges()


@pytest.mark.parametrize("cls", [_Writes, _SendsDelete])
def test_a_write_request_is_never_sent(
    secrets: FakeAccountSecrets, cls: type[FakeCalendarProvider]
) -> None:
    server = _server_with_events()
    with pytest.raises(WriteRefused, match="no writes"):
        _sync(_provider(server, secrets, cls=cls))
    assert server.requests == []


def test_get_through_send_is_allowed(secrets: FakeAccountSecrets) -> None:
    server = _server_with_events()
    response = _provider(server, secrets)._read_only_http.send(
        httpx2.Request("GET", f"{FAKE_BASE}{EVENTS_PATH}")
    )
    assert response.status_code == 200


# --- Capabilities ---


def test_check_capability() -> None:
    _provider(Server(), FakeAccountSecrets()).check_capability("delta-sync")
    with pytest.raises(NotSupported):
        _provider(Server(), FakeAccountSecrets(), cls=_NoDelta).check_capability("delta-sync")


# --- Nothing sensitive in logs or exception text ---


def test_logs_and_errors_hold_no_titles_links_tokens_or_vendor_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    secrets = FakeAccountSecrets()
    secrets.stored[ACCOUNT_ID] = _expired_tokens()
    secrets.secrets[ACCOUNT_ID] = "SECRET-CLIENT-SECRET"
    secret_event = _event(
        "e1",
        title="SECRET-TITLE",
        organiser_address="SECRET-ADDRESS@example.test",
        join_url="https://zoom.us/j/SECRET-JOIN",
    )
    no_start = _event("e2", title="SECRET-TITLE-2")
    del no_start["start"]
    server = Server()
    server.on_json("POST", "/token", _token_body(access="SECRET-TOKEN", refresh="SECRET-REFRESH"))
    server.on_json(
        "GET",
        EVENTS_PATH,
        _page([secret_event, no_start], next_page=f"{FAKE_BASE}/page?pos=SECRET-POSITION"),
    )
    server.on_json(
        "GET",
        "/page",
        _json({"error": "strange", "error_description": "SECRET-VENDOR-TEXT"}, 400),
    )
    with pytest.raises(VendorFailed) as caught:
        _sync(_provider(server, secrets))

    def scrub(text: str) -> None:
        assert "SECRET" not in text, text

    scrub(str(caught.value))
    scrub(repr(caught.value))
    # Our own entries hold none of it at any level. httpx2's request line (INFO, with the URL)
    # is quieted app-wide by `setup_logging` (tests/logs/test_setup.py).
    ours = [r for r in caplog.records if r.name.startswith("scribe")]
    assert ours
    for record in ours:
        scrub(record.getMessage())
    for record in caplog.records:
        if record.levelno >= logging.INFO and record.name != "httpx2":
            scrub(record.getMessage())


def test_a_vendor_cannot_override_a_public_method() -> None:
    with pytest.raises(TypeError, match="sync"):

        class _Overrides(FakeCalendarProvider):  # pyright: ignore[reportUnusedClass]
            def sync(self, *args: Any, **kwargs: Any) -> Any:  # pyright: ignore
                return None


def test_retry_after_as_a_date_is_honoured(secrets: FakeAccountSecrets) -> None:
    server = Server()
    server.on_json(
        "GET",
        EVENTS_PATH,
        _json({}, 503, {"Retry-After": "Thu, 17 Dec 2026 09:00:05 GMT"}),
        _page([_event()]),
    )
    sleeper = Sleeper()
    _sync(_provider(server, secrets, sleeper=sleeper))
    assert sleeper.waits == [5]


# --- The token POST is only for token requests ---


class _PostsFromChanges(FakeCalendarProvider):
    def _fetch_changes(
        self, http: ReadOnlyHttp, token: str, calendar_id: str, position: str | None, window: Window
    ) -> RawChanges:
        self._post_token(
            f"{FAKE_BASE}/calendars/{calendar_id}/events/e1/accept", {"grant_type": "refresh_token"}
        )
        return RawChanges()


class _PostsFromCalendars(FakeCalendarProvider):
    def _fetch_calendars(self, http: ReadOnlyHttp, token: str) -> list[RawCalendar]:
        self._post_token(f"{FAKE_BASE}/calendars", {"name": "new"})
        return []


def test_a_data_hook_cannot_use_the_token_post(secrets: FakeAccountSecrets) -> None:
    server = _server_with_events()
    with pytest.raises(WriteRefused, match="no writes"):
        _sync(_provider(server, secrets, cls=_PostsFromChanges))
    with pytest.raises(WriteRefused, match="no writes"):
        _provider(server, secrets, cls=_PostsFromCalendars).list_calendars(_account())
    assert server.requests == []


def test_the_token_post_is_refused_outside_the_base(secrets: FakeAccountSecrets) -> None:
    server = _server_with_events()
    provider = _provider(server, secrets)
    with pytest.raises(WriteRefused, match="no writes"):
        provider._post_token(f"{FAKE_BASE}/token", {"grant_type": "refresh_token"})
    assert server.requests == []


class _OtherGrant(FakeCalendarProvider):
    def _token_request(self, registration: Registration, grant: Grant) -> TokenResponse:
        self._post_token(f"{FAKE_BASE}/token", {"grant_type": "client_credentials"})
        raise AssertionError("not reached")


def test_the_token_post_needs_a_code_or_refresh_grant() -> None:
    server = _server_with_events()
    provider = _provider(server, FakeAccountSecrets(), cls=_OtherGrant)
    with pytest.raises(WriteRefused, match="no writes"):
        provider.complete_sign_in(REGISTRATION, "code", "verifier", REDIRECT)
    assert server.requests == []


def test_the_token_permission_does_not_leak_to_another_thread() -> None:
    """While one thread is inside a token request, another thread's hook is still refused."""
    inside = threading.Event()
    release = threading.Event()

    class _Waits(FakeCalendarProvider):
        def _token_request(self, registration: Registration, grant: Grant) -> TokenResponse:
            inside.set()
            release.wait(5)
            return super()._token_request(registration, grant)

    server = _server_with_events()
    server.on_json("GET", "/me", {"address": "a@example.test", "name": "A"})
    provider = _provider(server, FakeAccountSecrets(), cls=_Waits)
    signer = threading.Thread(
        target=lambda: provider.complete_sign_in(REGISTRATION, "c", "v", REDIRECT)
    )
    signer.start()
    assert inside.wait(5)
    try:
        with pytest.raises(WriteRefused):
            provider._post_token(f"{FAKE_BASE}/token", {"grant_type": "refresh_token"})
    finally:
        release.set()
        signer.join(5)
    assert server.paths("POST") == ["/token"]


class _VendorAsserts(FakeCalendarProvider):
    def _fetch_changes(
        self, http: ReadOnlyHttp, token: str, calendar_id: str, position: str | None, window: Window
    ) -> RawChanges:
        raise AssertionError("SECRET-VENDOR-TEXT")


def test_a_vendor_assertion_is_a_vendor_failure(secrets: FakeAccountSecrets) -> None:
    with pytest.raises(VendorFailed) as caught:
        _sync(_provider(_server_with_events(), secrets, cls=_VendorAsserts))
    assert caught.value.problem is VendorProblem.OTHER
    assert "SECRET" not in str(caught.value) and "SECRET" not in repr(caught.value)
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


# --- Text the database cannot store ---

LONE_HIGH, LONE_LOW = "\ud800", "\udfff"


def _storable(value: object) -> bool:
    if not isinstance(value, str):
        return True
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def test_lone_surrogates_in_every_event_text_are_replaced(secrets: FakeAccountSecrets) -> None:
    item = _event(
        f"e1{LONE_LOW}",
        title=f"Plan{LONE_HIGH}ning",
        etag=f"tag{LONE_HIGH}",
        ical_uid=f"uid{LONE_LOW}",
        series_key=f"series{LONE_HIGH}",
        organiser_name=f"Org{LONE_LOW}",
        organiser_address=f"org{LONE_HIGH}@example.test",
        location=f"Room {LONE_HIGH} https://zoom.us/j/123{LONE_LOW}",
        description=f"Notes {LONE_LOW}",
    )
    server = Server()
    server.on_json("GET", EVENTS_PATH, _page([item]))
    [event] = _sync(_provider(server, secrets)).events
    assert all(_storable(v) for v in vars(event).values())
    assert event.event_id == "e1\ufffd"
    assert event.title == "Plan\ufffdning"
    assert event.etag == "tag\ufffd"
    assert event.ical_uid == "uid\ufffd" and event.dedupe_key == "uid\ufffd|"
    assert event.series_key == "series\ufffd"
    assert event.organiser_name == "Org\ufffd"
    assert event.organiser_address == "org\ufffd@example.test"
    assert event.platform is Platform.ZOOM
    assert event.join_url == "https://zoom.us/j/123\ufffd"


def test_a_surrogate_pair_is_kept_and_lone_halves_in_ids_and_names_are_replaced(
    secrets: FakeAccountSecrets,
) -> None:
    server = Server()
    server.on_json(
        "GET",
        "/calendars",
        {"value": [{"id": f"cal{LONE_HIGH}", "name": f"Work \U0001f600{LONE_LOW}"}]},
    )
    [calendar] = _provider(server, secrets).list_calendars(_account())
    assert (calendar.id, calendar.name) == ("cal\ufffd", "Work \U0001f600\ufffd")


def test_lone_surrogates_in_the_signed_in_identity_are_replaced() -> None:
    server = Server()
    server.on_json("POST", "/token", _token_body())
    server.on_json("GET", "/me", {"address": f"me{LONE_LOW}@example.test", "name": f"M{LONE_HIGH}"})
    identity, _ = _provider(server, FakeAccountSecrets()).complete_sign_in(
        REGISTRATION, "the-code", "the-verifier", REDIRECT
    )
    assert (identity.address, identity.display_name) == ("me\ufffd@example.test", "M\ufffd")


# --- Errors on the sign-in redirect ---


class _RedirectHookRaises(FakeCalendarProvider):
    def _classify_redirect_error(
        self, error: str | None, subcode: str | None, description: str | None
    ) -> VendorProblem:
        raise RuntimeError("vendor bug")


class _RedirectHookAnswersNonsense(FakeCalendarProvider):
    def _classify_redirect_error(
        self, error: str | None, subcode: str | None, description: str | None
    ) -> Any:
        return "admin"


@pytest.mark.parametrize("cls", [_RedirectHookRaises, _RedirectHookAnswersNonsense])
def test_a_redirect_hook_that_fails_is_a_plain_problem(cls: type[FakeCalendarProvider]) -> None:
    provider = _provider(Server(), FakeAccountSecrets(), cls=cls)
    assert provider.redirect_problem("access_denied", "AADSTS65001") is VendorProblem.OTHER


def test_the_default_redirect_hook_reads_no_vendor_code() -> None:
    provider = _provider(Server(), FakeAccountSecrets())
    assert provider.redirect_problem("access_denied", "AADSTS65001") is None
    assert provider.redirect_problem("consent_required", "AADSTS65001") is VendorProblem.OTHER


def test_redirect_problem_cannot_be_overridden() -> None:
    with pytest.raises(TypeError, match="redirect_problem"):

        class _Overrides(FakeCalendarProvider):  # pyright: ignore[reportUnusedClass]
            def redirect_problem(  # pyright: ignore
                self, error: str | None, subcode: str | None
            ) -> VendorProblem | None:
                return None
