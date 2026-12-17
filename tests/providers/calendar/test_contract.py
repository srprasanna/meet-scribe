"""The calendar contract: what every vendor, registered or fake, must do through the base class.

Vendor-neutral: only the public base API, the declaration and `ContractCase` are used.
"""

import base64
import hashlib
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest

from scribe.core.calendar_types import (
    AccountRecord,
    AccountState,
    Platform,
    StoredTokens,
    SyncResult,
    VendorProblem,
    WatchedCalendar,
    Window,
)
from scribe.core.ports import CredentialsRejected, NotSupported, VendorFailed, VendorUnreachable
from scribe.providers.calendar.base import MAX_PAGES, CalendarProvider
from tests.fakes.calendar_vendor import FakeAccountSecrets
from tests.providers.calendar.cases import CASES, KEEP_ID, NOW, ODD_ID, ContractCase

REDIRECT = "http://127.0.0.1:53123/"
WINDOW = Window(start=NOW, end=NOW + timedelta(days=14))
ACCOUNT_ID = "contract-account"

pytestmark = pytest.mark.parametrize("case", CASES, ids=[c.id for c in CASES])


class Recorder(httpx2.BaseTransport):
    """Passes requests to the vendor's transport and records them."""

    def __init__(self, inner: httpx2.BaseTransport) -> None:
        self.inner = inner
        self.requests: list[httpx2.Request] = []

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return self.inner.handle_request(request)

    def methods(self) -> list[str]:
        return [r.method for r in self.requests]


def _build(
    case: ContractCase, scenario: str
) -> tuple[CalendarProvider, Recorder, AccountRecord, WatchedCalendar]:
    recorder = Recorder(case.transport(scenario))
    secrets = FakeAccountSecrets()
    secrets.stored[ACCOUNT_ID] = StoredTokens(
        access_token="stored-access", refresh_token="stored-refresh", expires_at=NOW + timedelta(1)
    )
    provider = case.make(httpx2.Client(transport=recorder), secrets, lambda: NOW, lambda _: None)
    account = AccountRecord(
        id=ACCOUNT_ID,
        vendor_id=case.declaration.id,
        address="person@example.com",
        display_name="Example Person",
        client_id=case.registration.values["client_id"],
        authority=case.registration.values.get("authority"),
        registration_source="own",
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
    assert result.position
    event = next(e for e in result.events if e.event_id == KEEP_ID)
    assert event.title
    assert event.start.utcoffset() == timedelta(0) and event.end > event.start
    assert WINDOW.start <= event.start <= WINDOW.end
    assert event.platform is Platform.TEAMS and event.join_url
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
    assert [e.event_id for e in result.events] == [KEEP_ID]
    _only_gets(recorder)


@pytest.mark.parametrize("scenario", ["declined", "all_day", "cancelled"])
@pytest.mark.parametrize("incremental", [False, True], ids=["full", "incremental"])
def test_declined_all_day_and_cancelled_events_are_left_out_and_reported_removed(
    case: ContractCase, scenario: str, incremental: bool
) -> None:
    result, recorder = _sync(case, scenario, case.position if incremental else None)
    ids = [e.event_id for e in result.events]
    assert KEEP_ID in ids and ODD_ID not in ids
    assert ODD_ID in result.removed_event_ids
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


# --- Problems ---

PROBLEMS = {
    VendorProblem.ACCESS_REVOKED: CredentialsRejected,
    VendorProblem.ADMIN_CONSENT_REQUIRED: CredentialsRejected,
    VendorProblem.BLOCKED_BY_POLICY: CredentialsRejected,
    VendorProblem.RATE_LIMITED: VendorUnreachable,
    VendorProblem.UNREACHABLE: VendorUnreachable,
    VendorProblem.OTHER: VendorFailed,
}


@pytest.mark.parametrize("problem", list(PROBLEMS), ids=[p.value for p in PROBLEMS])
@pytest.mark.parametrize("method", ["sign_in", "calendars", "sync"])
def test_each_problem_is_the_right_exception_with_its_problem_and_no_vendor_text(
    case: ContractCase, problem: VendorProblem, method: str
) -> None:
    provider, recorder, account, calendar = _build(case, f"problem:{problem.value}")
    with pytest.raises(PROBLEMS[problem]) as caught:
        match method:
            case "sign_in":
                provider.complete_sign_in(case.registration, "code", "verifier", REDIRECT)
            case "calendars":
                provider.list_calendars(account)
            case _:
                provider.sync(account, calendar, None, WINDOW)
    error = caught.value
    assert getattr(error, "problem", None) is problem
    for text in (str(error), repr(error), repr(error.args)):
        assert case.vendor_text not in text
    assert error.__cause__ is None and error.__suppress_context__
    assert set(recorder.methods()) <= {"GET", "POST"}
    if method != "sign_in":
        _only_gets(recorder)
