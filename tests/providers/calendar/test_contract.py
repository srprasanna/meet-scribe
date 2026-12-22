"""The calendar contract: what every vendor, registered or fake, must do through the base class.

Vendor-neutral: only the public base API, the declaration and `ContractCase` are used.
"""

import base64
import hashlib
import json
import logging
from datetime import timedelta
from typing import cast
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest

from scribe.core.calendar_types import (
    AccountRecord,
    AccountState,
    Platform,
    RawCalendar,
    RawChanges,
    StoredTokens,
    SyncResult,
    VendorProblem,
    WatchedCalendar,
    Window,
)
from scribe.core.ports import (
    BuiltinRegistrationMissing,
    CredentialsRejected,
    NotSupported,
    VendorFailed,
    VendorUnreachable,
)
from scribe.core.registry import BuiltinSource
from scribe.providers.calendar.base import MAX_PAGES, CalendarProvider, ReadOnlyHttp, WriteRefused
from tests.fakes.builtins import (
    FAKE_GOOGLE_CLIENT_ID,
    FAKE_GOOGLE_SECRET,
    FAKE_MS_CLIENT_ID,
    fake_builtins,
)
from tests.fakes.calendar_vendor import FAKE_BASE, FakeAccountSecrets, FakeCalendarProvider
from tests.providers.calendar.cases import CASES, NOW, ContractCase

REDIRECT = "http://127.0.0.1:53123/"
WINDOW = Window(start=NOW, end=NOW + timedelta(days=14))
ACCOUNT_ID = "contract-account"


class Recorder(httpx2.BaseTransport):
    """Passes requests to the vendor's transport and records them."""

    def __init__(self, inner: httpx2.BaseTransport) -> None:
        self.inner = inner
        self.requests: list[httpx2.Request] = []
        self.responses: list[httpx2.Response] = []

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        response = self.inner.handle_request(request)
        self.responses.append(response)
        return response

    def methods(self) -> list[str]:
        return [r.method for r in self.requests]


def _build(
    case: ContractCase,
    scenario: str,
    *,
    expired: bool = False,
    source: str = "own",
    builtins: BuiltinSource | None = None,
) -> tuple[CalendarProvider, Recorder, AccountRecord, WatchedCalendar]:
    recorder = Recorder(case.transport(scenario))
    secrets = FakeAccountSecrets()
    secrets.stored[ACCOUNT_ID] = StoredTokens(
        access_token="stored-access",
        refresh_token="stored-refresh",
        expires_at=NOW - timedelta(1) if expired else NOW + timedelta(1),
    )
    if source == "own" and (secret := case.registration.values.get("client_secret")):
        secrets.secrets[ACCOUNT_ID] = secret
    provider = case.make(
        httpx2.Client(transport=recorder),
        secrets,
        lambda: NOW,
        lambda _: None,
        builtins=builtins,
    )
    own = source == "own"
    account = AccountRecord(
        id=ACCOUNT_ID,
        vendor_id=case.declaration.id,
        address="person@example.com",
        display_name="Example Person",
        client_id=case.registration.values["client_id"] if own else "",
        authority=case.registration.values.get("authority") if own else None,
        registration_source=source,
        state=AccountState.WORKING,
        state_changed_at=NOW,
        last_sync_at=None,
        removing=False,
    )
    calendar = WatchedCalendar(
        account_id=ACCOUNT_ID,
        calendar_id=case.calendar_id,
        name="Calendar",
        is_primary=True,
        watched=True,
        position=None,
        position_kind=None,
        synced_through=None,
    )
    return provider, recorder, account, calendar


def _sync(
    case: ContractCase, scenario: str, position: str | None = None
) -> tuple[SyncResult, Recorder]:
    provider, recorder, account, calendar = _build(case, scenario)
    result = provider.sync(account, calendar, position, WINDOW)
    return result, recorder


def _only_gets(recorder: Recorder) -> None:
    assert set(recorder.methods()) == {"GET"}, "a calendar read made a non-GET request"


# --- Declaration ---


def test_the_declaration_matches_the_provider(case: ContractCase) -> None:
    provider, *_ = _build(case, "calendars")
    assert case.declaration.sign_in is not None
    assert case.declaration.kind.value == "calendar"
    assert set(case.declaration.capabilities) == set(provider.capabilities)
    assert tuple(provider.scopes) == case.expected_scopes
    assert case.declaration.sign_in.scopes == case.expected_scopes
    assert provider.registration == case.declaration.sign_in.registration


# --- Sign-in ---


def test_sign_in_asks_for_exactly_the_declared_scopes_with_pkce_and_a_state(
    case: ContractCase,
) -> None:
    provider, *_ = _build(case, "sign_in")
    request = provider.sign_in_request(case.registration, REDIRECT)
    parts = urlsplit(request.url)
    query = parse_qs(parts.query)
    assert parts.scheme == "https"
    assert sorted(query["scope"][0].split()) == sorted(case.expected_scopes)
    assert case.declaration.sign_in is not None
    assert sorted(query["scope"][0].split()) == sorted(case.declaration.sign_in.scopes)
    assert query["code_challenge_method"] == ["S256"]
    digest = hashlib.sha256(request.verifier.encode("ascii")).digest()
    assert query["code_challenge"] == [base64.urlsafe_b64encode(digest).decode().rstrip("=")]
    assert query["state"] == [request.state] and len(request.state) >= 32
    assert query["redirect_uri"] == [REDIRECT]
    assert query["response_type"] == ["code"]
    again = provider.sign_in_request(case.registration, REDIRECT)
    assert again.state != request.state


def test_the_code_exchange_gives_an_identity_and_tokens_with_one_post(case: ContractCase) -> None:
    provider, recorder, *_ = _build(case, "sign_in")
    identity, tokens = provider.complete_sign_in(case.registration, "code", "verifier", REDIRECT)
    assert identity.address and identity.display_name
    assert tokens.access_token and tokens.refresh_token
    assert recorder.methods().count("POST") == 1
    assert set(recorder.methods()) <= {"GET", "POST"}


# --- Calendars ---


def test_calendars_are_listed_once_each_by_get(case: ContractCase) -> None:
    provider, recorder, account, _ = _build(case, "calendars")
    calendars = provider.list_calendars(account)
    ids = [c.id for c in calendars]
    assert case.calendar_id in ids
    assert len(ids) == len(set(ids))
    if "multiple-calendars" in case.declaration.capabilities:
        assert len(ids) > 1
    _only_gets(recorder)


# --- Reading events ---


def test_a_first_sync_reads_events_with_title_times_and_platform(case: ContractCase) -> None:
    result, recorder = _sync(case, "first_sync")
    assert result.full is True
    if "delta-sync" in case.declaration.capabilities:
        assert result.position
    event = next(e for e in result.events if e.event_id == case.keep_id)
    assert event.title
    assert event.start.utcoffset() == timedelta(0) and event.end > event.start
    assert WINDOW.start <= event.start <= WINDOW.end
    assert event.platform is case.join_platform
    assert bool(event.join_url) is case.expects_join_url
    assert all(isinstance(e.platform, Platform) for e in result.events)
    assert event.account_id == ACCOUNT_ID and event.calendar_id == case.calendar_id
    _only_gets(recorder)


def test_an_empty_delta_returns_nothing_and_keeps_the_position(case: ContractCase) -> None:
    result, recorder = _sync(case, "empty_delta", case.position)
    assert result.events == [] and result.removed_event_ids == []
    if "delta-sync" in case.declaration.capabilities:
        assert result.full is False
        assert result.position == case.position
    _only_gets(recorder)


def test_one_change_returns_exactly_one_event(case: ContractCase) -> None:
    result, recorder = _sync(case, "one_change", case.position)
    assert len(result.events) == 1
    _only_gets(recorder)


def test_a_refused_position_ends_with_a_full_read(case: ContractCase) -> None:
    result, recorder = _sync(case, "invalid_position", case.position)
    assert result.full is True
    assert [e.event_id for e in result.events] == [case.keep_id]
    _only_gets(recorder)


@pytest.mark.parametrize("scenario", ["declined", "all_day", "cancelled"])
@pytest.mark.parametrize("incremental", [False, True], ids=["full", "incremental"])
def test_declined_all_day_and_cancelled_events_are_left_out_and_reported_removed(
    case: ContractCase, scenario: str, incremental: bool
) -> None:
    result, recorder = _sync(case, scenario, case.position if incremental else None)
    ids = [e.event_id for e in result.events]
    assert case.keep_id in ids and case.odd_id not in ids
    assert case.odd_id in result.removed_event_ids
    _only_gets(recorder)


def test_occurrences_of_a_recurring_series_share_a_series_key(case: ContractCase) -> None:
    result, recorder = _sync(case, "recurring")
    assert len(result.events) >= 2
    assert len({e.event_id for e in result.events}) == len(result.events)
    keys = {e.series_key for e in result.events}
    assert len(keys) == 1 and None not in keys
    _only_gets(recorder)


@pytest.mark.parametrize("incremental", [False, True], ids=["full", "incremental"])
def test_pages_that_never_end_stop_without_a_position_and_never_replace(
    case: ContractCase, incremental: bool
) -> None:
    result, recorder = _sync(case, "endless_pages", case.position if incremental else None)
    assert result.full is False
    assert result.position is None
    assert 0 < len(recorder.requests) <= MAX_PAGES
    _only_gets(recorder)


# --- Capabilities ---


def test_an_undeclared_capability_is_not_supported(case: ContractCase) -> None:
    provider, *_ = _build(case, "calendars")
    for name in case.declaration.capabilities:
        provider.check_capability(name)
    with pytest.raises(NotSupported):
        provider.check_capability("writes-to-calendars")


# --- Built-in registrations: looked up when a token is refreshed ---

BUILTIN_CASES = [
    c for c in CASES if c.declaration.sign_in is not None and c.declaration.sign_in.builtin
]
BUILTIN_VALUES = (FAKE_MS_CLIENT_ID, FAKE_GOOGLE_CLIENT_ID, FAKE_GOOGLE_SECRET)


def _token_post(recorder: Recorder) -> tuple[str, dict[str, list[str]]]:
    (post,) = [r for r in recorder.requests if r.method == "POST"]
    return post.url.path, parse_qs(post.content.decode())


@pytest.mark.parametrize("builtin_case", BUILTIN_CASES, ids=lambda c: c.id)
def test_a_builtin_account_refreshes_with_the_holders_values(builtin_case: ContractCase) -> None:
    provider, recorder, account, _ = _build(
        builtin_case, "calendars", expired=True, source="builtin", builtins=fake_builtins()
    )
    assert provider.list_calendars(account)
    path, body = _token_post(recorder)
    assert body["grant_type"] == ["refresh_token"]
    if builtin_case.declaration.id == "google":
        assert body["client_id"] == [FAKE_GOOGLE_CLIENT_ID]
        assert body["client_secret"] == [FAKE_GOOGLE_SECRET]
    else:
        assert body["client_id"] == [FAKE_MS_CLIENT_ID]
        assert "client_secret" not in body
        assert path.startswith("/common/")


@pytest.mark.parametrize("builtin_case", BUILTIN_CASES, ids=lambda c: c.id)
def test_an_own_account_keeps_its_registration_when_there_is_a_builtin_one(
    builtin_case: ContractCase,
) -> None:
    recorder = Recorder(builtin_case.transport("calendars"))
    secrets = provider_secrets(expired=True)
    secrets.secrets[ACCOUNT_ID] = "fake-own-secret"
    provider = builtin_case.make(
        httpx2.Client(transport=recorder),
        secrets,
        lambda: NOW,
        lambda _: None,
        builtins=fake_builtins(),
    )
    _, _, account, _ = _build(builtin_case, "calendars")
    microsoft = builtin_case.declaration.id == "microsoft"
    if microsoft:
        account = account.model_copy(update={"authority": "contoso.example.invalid"})
    provider.list_calendars(account)
    path, body = _token_post(recorder)
    assert body["client_id"] == [builtin_case.registration.values["client_id"]]
    if microsoft:
        assert path.startswith("/contoso.example.invalid/")
        assert FAKE_GOOGLE_SECRET not in body.get("client_secret", [])
    else:
        assert body["client_secret"] == ["fake-own-secret"]


@pytest.mark.parametrize("holder", [fake_builtins({}), None], ids=["empty", "none"])
@pytest.mark.parametrize("builtin_case", BUILTIN_CASES, ids=lambda c: c.id)
def test_a_builtin_account_without_a_holder_value_needs_reconnect(
    builtin_case: ContractCase, holder: BuiltinSource | None
) -> None:
    secrets = provider_secrets(expired=True)
    secrets.secrets[ACCOUNT_ID] = "stale-secret"
    recorder = Recorder(builtin_case.transport("calendars"))
    provider = builtin_case.make(
        httpx2.Client(transport=recorder), secrets, lambda: NOW, lambda _: None, builtins=holder
    )
    _, _, account, _ = _build(builtin_case, "calendars", source="builtin")
    before = dict(secrets.stored)
    with pytest.raises(BuiltinRegistrationMissing) as caught:
        provider.list_calendars(account)
    assert isinstance(caught.value, CredentialsRejected)
    assert caught.value.problem is VendorProblem.ACCESS_REVOKED
    assert recorder.requests == []
    assert secrets.stored == before and secrets.log == []


@pytest.mark.parametrize("builtin_case", BUILTIN_CASES, ids=lambda c: c.id)
def test_no_builtin_value_is_logged_by_a_refresh(
    builtin_case: ContractCase, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    provider, recorder, account, _ = _build(
        builtin_case, "calendars", expired=True, source="builtin", builtins=fake_builtins()
    )
    provider.list_calendars(account)
    assert "POST" in recorder.methods()
    assert any(r.name.startswith("scribe") for r in caplog.records)
    for value in BUILTIN_VALUES:
        assert value not in caplog.text


# --- A token refresh that rejects the app registration ---


class _TokenRefused(httpx2.BaseTransport):
    """Answers every POST (the token request) with an OAuth error; passes the rest on."""

    def __init__(self, inner: httpx2.BaseTransport, status: int, code: object, text: str) -> None:
        self.inner = inner
        self.answer = (status, {"error": code, "error_description": text})

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        if request.method != "POST":
            return self.inner.handle_request(request)
        status, body = self.answer
        return httpx2.Response(status, json=body)


def _refused(
    case: ContractCase, status: int, code: object, *, expired: bool = True
) -> tuple[CalendarProvider, FakeAccountSecrets, AccountRecord]:
    secrets = provider_secrets(expired=expired)
    if secret := case.registration.values.get("client_secret"):
        secrets.secrets[ACCOUNT_ID] = secret
    transport = _TokenRefused(case.transport("calendars"), status, code, case.vendor_text)
    provider = case.make(httpx2.Client(transport=transport), secrets, lambda: NOW, lambda _: None)
    _, _, account, _ = _build(case, "calendars")
    return provider, secrets, account


@pytest.mark.parametrize("status", [400, 401])
@pytest.mark.parametrize("code", ["invalid_client", "unauthorized_client"])
def test_a_refresh_that_rejects_the_registration_needs_reconnect(
    case: ContractCase, code: str, status: int, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    provider, secrets, account = _refused(case, status, code)
    before = dict(secrets.stored)
    with pytest.raises(CredentialsRejected) as caught:
        provider.list_calendars(account)
    assert caught.value.problem is VendorProblem.ACCESS_REVOKED
    assert secrets.stored == before
    assert case.vendor_text not in str(caught.value) + caplog.text


@pytest.mark.parametrize("code", ["invalid_request", "something_else", ["invalid_client"], None])
def test_a_refresh_refused_otherwise_is_not_a_reconnect(case: ContractCase, code: object) -> None:
    provider, _, account = _refused(case, 400, code)
    with pytest.raises(VendorFailed) as caught:
        provider.list_calendars(account)
    assert caught.value.problem is VendorProblem.OTHER


@pytest.mark.parametrize("code", ["invalid_client", "unauthorized_client"])
def test_a_code_exchange_that_rejects_the_registration_stays_a_failure(
    case: ContractCase, code: str
) -> None:
    provider, _, _ = _refused(case, 401, code)
    with pytest.raises(VendorFailed) as caught:
        provider.complete_sign_in(case.registration, "code", "verifier", REDIRECT)
    assert caught.value.problem is VendorProblem.OTHER


# --- An own registration that lacks a required value ---


def test_a_refresh_without_a_required_own_value_sends_nothing(case: ContractCase) -> None:
    assert case.declaration.sign_in is not None
    for missing in [f.id for f in case.declaration.sign_in.registration if f.required]:
        provider, recorder, account, _ = _build(case, "calendars", expired=True)
        secrets = provider_secrets(expired=True)
        if missing != "client_secret":
            secrets.secrets[ACCOUNT_ID] = case.registration.values.get("client_secret", "")
        provider = case.make(
            httpx2.Client(transport=recorder), secrets, lambda: NOW, lambda _: None
        )
        if missing != "client_secret":
            account = account.model_copy(update={missing: ""})
        before = dict(secrets.stored)
        with pytest.raises(CredentialsRejected) as caught:
            provider.list_calendars(account)
        assert caught.value.problem is VendorProblem.ACCESS_REVOKED
        assert recorder.requests == [] and secrets.stored == before


# --- Problems ---

EXCEPTIONS = {
    VendorProblem.ACCESS_REVOKED: CredentialsRejected,
    VendorProblem.ADMIN_CONSENT_REQUIRED: CredentialsRejected,
    VendorProblem.BLOCKED_BY_POLICY: CredentialsRejected,
    VendorProblem.RATE_LIMITED: VendorUnreachable,
    VendorProblem.UNREACHABLE: VendorUnreachable,
    VendorProblem.OTHER: VendorFailed,
}


def test_the_problems_a_case_declares_are_known(case: ContractCase) -> None:
    assert set(case.problems) <= set(EXCEPTIONS)
    assert all(methods and methods <= set(METHODS) for methods in case.problems.values())


def test_every_case_declares_access_revoked(case: ContractCase) -> None:
    """Without it the problem matrix could pass for a vendor that maps nothing."""
    assert VendorProblem.ACCESS_REVOKED in case.problems


METHODS = ("sign_in", "calendars", "sync", "calendars_refresh", "sync_refresh")


@pytest.mark.parametrize("problem", list(EXCEPTIONS), ids=[p.value for p in EXCEPTIONS])
@pytest.mark.parametrize("method", METHODS)
def test_each_problem_is_the_right_exception_with_its_problem_and_no_vendor_text(
    case: ContractCase, problem: VendorProblem, method: str
) -> None:
    if method not in case.problems.get(problem, frozenset()):
        pytest.skip("this vendor has no such answer here")
    provider, recorder, account, calendar = _build(
        case, f"problem:{problem.value}", expired=method.endswith("_refresh")
    )
    with pytest.raises(EXCEPTIONS[problem]) as caught:
        match method:
            case "sign_in":
                provider.complete_sign_in(case.registration, "code", "verifier", REDIRECT)
            case "calendars" | "calendars_refresh":
                provider.list_calendars(account)
            case _:
                provider.sync(account, calendar, None, WINDOW)
    error = caught.value
    assert getattr(error, "problem", None) is problem
    if problem is not VendorProblem.UNREACHABLE:
        # Otherwise the leak checks below pass for a recording that has no vendor text.
        assert any(case.vendor_text in response.text for response in recorder.responses)
    if problem is VendorProblem.RATE_LIMITED and case.retry_after_header:
        assert getattr(error, "retry_after", None) is not None
    for text in (str(error), repr(error), repr(error.args)):
        assert case.vendor_text not in text
    assert error.__cause__ is None and error.__suppress_context__
    if method.endswith("_refresh"):
        assert "POST" in recorder.methods()
    if method in ("calendars", "sync"):
        _only_gets(recorder)
    assert set(recorder.methods()) <= {"GET", "POST"}


# --- Negative controls: a vendor that breaks the rules must fail ---


class _WritesCalendars(FakeCalendarProvider):
    def _fetch_calendars(self, http: ReadOnlyHttp, token: str) -> list[RawCalendar]:
        http.request("POST", f"{FAKE_BASE}/calendars", headers={"Authorization": token})
        return []


class _WritesEvents(FakeCalendarProvider):
    def _fetch_changes(
        self, http: ReadOnlyHttp, token: str, calendar_id: str, position: str | None, window: Window
    ) -> RawChanges:
        http.request("POST", f"{FAKE_BASE}/calendars/{calendar_id}/events")
        return RawChanges([], [], None, None)


@pytest.mark.parametrize("cls", [_WritesCalendars, _WritesEvents])
def test_a_vendor_that_writes_is_refused_and_sends_nothing(
    cls: type[FakeCalendarProvider],
) -> None:
    case = CASES[0]
    recorder = Recorder(case.transport("first_sync"))
    secrets = FakeAccountSecrets()
    secrets.stored[ACCOUNT_ID] = StoredTokens("tok", "refresh", NOW + timedelta(1))
    provider = cls(httpx2.Client(transport=recorder), secrets, lambda: NOW, sleep=lambda _: None)
    _, _, account, calendar = _build(case, "first_sync")
    with pytest.raises(WriteRefused):
        if cls is _WritesCalendars:
            provider.list_calendars(account)
        else:
            provider.sync(account, calendar, None, WINDOW)
    assert [m for m in recorder.methods() if m != "GET"] == []


def test_the_network_guard_stops_a_vendor_that_builds_its_own_client(
    network_attempts: list[object],
) -> None:
    with pytest.raises(httpx2.ConnectError):
        httpx2.get("https://example.com")
    assert network_attempts
    network_attempts.clear()


# --- Text the database cannot store ---

LONE = "\ud800"


class _WithLoneSurrogates(httpx2.BaseTransport):
    """The vendor's recorded answers, with a lone surrogate added to each JSON string equal to
    one of `texts` (vendor-neutral: the texts come from a plain read of the same recording)."""

    def __init__(self, inner: httpx2.BaseTransport, texts: set[str]) -> None:
        self.inner = inner
        self.texts = texts

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        response = self.inner.handle_request(request)
        response.read()
        try:
            body = json.loads(response.content)
        except ValueError:
            return response
        return httpx2.Response(
            response.status_code,
            headers={k: v for k, v in response.headers.items() if k.lower() == "retry-after"},
            content=json.dumps(self._spoil(body)).encode(),
        )

    def _spoil(self, value: object) -> object:
        if isinstance(value, str):
            return value + LONE if value in self.texts else value
        if isinstance(value, list):
            return [self._spoil(v) for v in cast(list[object], value)]
        if isinstance(value, dict):
            return {k: self._spoil(v) for k, v in cast(dict[str, object], value).items()}
        return value


def _is_storable(value: object) -> bool:
    if not isinstance(value, str):
        return True
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def test_lone_surrogates_in_event_text_become_replacement_characters(case: ContractCase) -> None:
    plain, _ = _sync(case, "first_sync")
    keep = next(e for e in plain.events if e.event_id == case.keep_id)
    texts = {t for t in (keep.title, keep.organiser_name, keep.organiser_address) if t}
    _, _, account, calendar = _build(case, "first_sync")
    recorder = Recorder(_WithLoneSurrogates(case.transport("first_sync"), texts))
    provider = case.make(
        httpx2.Client(transport=recorder), provider_secrets(), lambda: NOW, lambda _: None
    )

    result = provider.sync(account, calendar, None, WINDOW)

    event = next(e for e in result.events if e.event_id == case.keep_id)
    assert event.title == keep.title + "\ufffd"
    if keep.organiser_name:
        assert event.organiser_name == keep.organiser_name + "\ufffd"
    if keep.organiser_address:
        assert event.organiser_address == keep.organiser_address + "\ufffd"
    for each in result.events:
        assert all(_is_storable(v) for v in vars(each).values()), each.event_id
    _only_gets(recorder)


def provider_secrets(*, expired: bool = False) -> FakeAccountSecrets:
    secrets = FakeAccountSecrets()
    secrets.stored[ACCOUNT_ID] = StoredTokens(
        access_token="stored-access",
        refresh_token="stored-refresh",
        expires_at=NOW - timedelta(1) if expired else NOW + timedelta(1),
    )
    return secrets


# --- Errors on the sign-in redirect ---


def test_a_redirect_the_user_denied_is_a_cancel(case: ContractCase) -> None:
    provider, recorder, *_ = _build(case, "sign_in")
    assert provider.redirect_problem("access_denied", None) is None
    assert recorder.requests == []


@pytest.mark.parametrize(
    ("error", "subcode"),
    [
        ("server_error", None),
        ("temporarily_unavailable", None),
        ("invalid_request", "AADSTS1"),
        (None, None),
        (None, "AADSTS99999"),
        ("x" * 10_000, "y" * 10_000),
    ],
)
def test_any_other_redirect_error_is_a_problem_and_never_raises(
    case: ContractCase, error: str | None, subcode: str | None
) -> None:
    provider, recorder, *_ = _build(case, "sign_in")
    problem = provider.redirect_problem(error, subcode)
    assert isinstance(problem, VendorProblem)
    assert recorder.requests == []
