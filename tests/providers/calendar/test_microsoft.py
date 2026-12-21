"""What is specific to the Microsoft vendor; the shared contract runs in test_contract.py."""

import logging
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest

from scribe.core.calendar_types import (
    AccountRecord,
    AccountState,
    Platform,
    StoredTokens,
    VendorProblem,
    WatchedCalendar,
    Window,
)
from scribe.core.ports import CredentialsRejected, VendorFailed, VendorUnreachable
from scribe.core.registry import InvalidRegistration, Registration
from scribe.providers.calendar.microsoft import InvalidAuthority, MicrosoftCalendar
from tests.fakes.calendar_vendor import FakeAccountSecrets
from tests.providers.calendar.microsoft_case import (
    CALENDAR_ID,
    DELTA_LINK,
    POSITION,
    VENDOR_TEXT,
    MicrosoftCase,
    recording,
    reply,
)

NOW = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)
WINDOW = Window(start=NOW, end=NOW + timedelta(days=14))
REDIRECT = "http://127.0.0.1:53123/"
REGISTRATION = MicrosoftCase.registration
TENANT = "11111111-2222-4333-8444-555555555555"
ACCOUNT_ID = "ms-account"


class Calls(httpx2.BaseTransport):
    def __init__(self, inner: httpx2.BaseTransport) -> None:
        self.inner = inner
        self.requests: list[httpx2.Request] = []

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return self.inner.handle_request(request)


def _provider(
    transport: httpx2.BaseTransport, *, expired: bool = False, secret: str | None = None
) -> tuple[MicrosoftCalendar, AccountRecord, WatchedCalendar]:
    secrets = FakeAccountSecrets()
    secrets.stored[ACCOUNT_ID] = StoredTokens(
        "stored-access-token", "stored-refresh-token", NOW + timedelta(days=-1 if expired else 1)
    )
    if secret:
        secrets.secrets[ACCOUNT_ID] = secret
    provider = MicrosoftCalendar(
        httpx2.Client(transport=transport), secrets, lambda: NOW, sleep=lambda _: None
    )
    account = AccountRecord(
        id=ACCOUNT_ID,
        vendor_id="microsoft",
        address="person@example.com",
        display_name="Example Person",
        client_id=REGISTRATION.values["client_id"],
        authority=TENANT,
        registration_source="own",
        state=AccountState.WORKING,
        state_changed_at=NOW,
        last_sync_at=None,
        removing=False,
    )
    calendar = WatchedCalendar(
        account_id=ACCOUNT_ID,
        calendar_id=CALENDAR_ID,
        name="Calendar",
        is_primary=True,
        watched=True,
        position=None,
        position_kind=None,
        synced_through=None,
    )
    return provider, account, calendar


def _graph(scenario: str) -> Calls:
    return Calls(MicrosoftCase().transport(scenario))


def _serving(*bodies: dict[str, Any]) -> Calls:
    """A transport answering each calendarView request with the next body."""
    queue = list(bodies)

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=queue.pop(0))

    return Calls(httpx2.MockTransport(handler))


# --- Sign-in ---


def _authorize(registration: Registration) -> str:
    provider, *_ = _provider(_graph("calendars"))
    return provider.sign_in_request(registration, REDIRECT).url


def test_the_authority_defaults_to_common() -> None:
    assert urlsplit(_authorize(REGISTRATION)).path == "/common/oauth2/v2.0/authorize"


def test_a_tenant_authority_changes_the_authorize_address() -> None:
    url = _authorize(Registration({**REGISTRATION.values, "authority": TENANT}))
    assert urlsplit(url).path == f"/{TENANT}/oauth2/v2.0/authorize"
    assert parse_qs(urlsplit(url).query)["client_id"] == [REGISTRATION.values["client_id"]]


@pytest.mark.parametrize("authority", ["organizations", "consumers", "contoso.onmicrosoft.com"])
def test_the_other_accepted_authorities(authority: str) -> None:
    url = _authorize(Registration({**REGISTRATION.values, "authority": authority}))
    assert urlsplit(url).path == f"/{authority}/oauth2/v2.0/authorize"


@pytest.mark.parametrize(
    "authority",
    ["a/b", "x@evil.test", "..", "a..b", "evil.test/", "-a.com", "a.com-", "a b", "a?b=c", "a#b",
     "localhost", f"{TENANT}/x", "é.com", "a:80", "x" * 300 + ".com"],
)  # fmt: skip
def test_an_authority_that_could_change_the_address_is_refused(authority: str) -> None:
    provider, *_ = _provider(_graph("calendars"))
    with pytest.raises(InvalidAuthority):
        provider.sign_in_request(Registration({**REGISTRATION.values, "authority": authority}), "x")
    assert issubclass(InvalidAuthority, ValueError)
    assert issubclass(InvalidAuthority, InvalidRegistration)


def test_the_code_exchange_posts_to_the_authority_with_the_scopes_and_no_secret() -> None:
    calls = _graph("sign_in")
    provider, *_ = _provider(calls)
    registration = Registration({**REGISTRATION.values, "authority": TENANT})
    provider.complete_sign_in(registration, "the-code", "the-verifier", REDIRECT)
    post = next(r for r in calls.requests if r.method == "POST")
    assert post.url.host == "login.microsoftonline.com"
    assert post.url.path == f"/{TENANT}/oauth2/v2.0/token"
    form = parse_qs(post.content.decode())
    assert form["grant_type"] == ["authorization_code"]
    assert form["scope"] == ["Calendars.Read User.Read offline_access"]
    assert form["code_verifier"] == ["the-verifier"]
    assert "client_secret" not in form


def test_a_refresh_uses_the_row_authority_and_never_sends_a_client_secret() -> None:
    calls = _graph("calendars")
    provider, account, _ = _provider(calls, expired=True, secret="vault-client-secret")
    provider.list_calendars(account)
    post = next(r for r in calls.requests if r.method == "POST")
    assert post.url.path == f"/{TENANT}/oauth2/v2.0/token"
    form = parse_qs(post.content.decode())
    assert form["grant_type"] == ["refresh_token"] and "client_secret" not in form
    assert "vault-client-secret" not in post.content.decode()


def test_identity_is_mail_else_the_user_principal_name() -> None:
    me = recording("me")["body"]
    nameless = {k: v for k, v in me.items() if k not in ("mail", "displayName")}
    for body, address, name in [
        (me, "person@example.com", "Example Person"),
        (nameless, "person@example.onmicrosoft.com", "person@example.onmicrosoft.com"),
    ]:
        calls = Calls(httpx2.MockTransport(lambda r, b=body: _me_or_token(r, b)))
        provider, *_ = _provider(calls)
        identity, _ = provider.complete_sign_in(REGISTRATION, "c", "v", REDIRECT)
        assert (identity.address, identity.display_name) == (address, name)


def _me_or_token(request: httpx2.Request, me: dict[str, Any]) -> httpx2.Response:
    return reply("token") if request.method == "POST" else httpx2.Response(200, json=me)


# --- Calendars ---


def test_calendars_come_from_graph_with_the_default_one_primary() -> None:
    provider, account, _ = _provider(_graph("calendars"))
    found = provider.list_calendars(account)
    assert [(c.id, c.is_primary) for c in found] == [
        (CALENDAR_ID, True),
        ("AAMkAGExampleTeamCalendar=", False),
    ]


# --- Delta windows ---


def test_the_first_read_asks_for_the_window_and_stores_the_link_with_its_end() -> None:
    calls = _graph("first_sync")
    provider, account, calendar = _provider(calls)
    result = provider.sync(account, calendar, None, WINDOW)
    request = calls.requests[-1]
    assert request.url.path == f"/v1.0/me/calendars/{CALENDAR_ID}/calendarView/delta"
    assert request.url.params["startDateTime"] == "2026-12-17T09:00:00Z"
    assert request.url.params["endDateTime"] == "2026-12-31T09:00:00Z"
    assert result.position == POSITION


def test_the_next_read_follows_the_stored_delta_link() -> None:
    calls = _graph("one_change")
    provider, account, calendar = _provider(calls)
    result = provider.sync(account, calendar, POSITION, WINDOW)
    assert [str(r.url) for r in calls.requests] == [DELTA_LINK]
    assert result.full is False
    assert result.position == POSITION.replace("synthetic-token-1", "synthetic-token-2")


def test_a_window_end_one_day_later_still_uses_the_position() -> None:
    calls = _graph("empty_delta")
    provider, account, calendar = _provider(calls)
    window = Window(start=NOW, end=NOW + timedelta(days=15))
    result = provider.sync(account, calendar, POSITION, window)
    assert result.full is False and result.position == POSITION
    assert [str(r.url) for r in calls.requests] == [DELTA_LINK]


def test_a_window_end_more_than_a_day_later_reads_the_window_again() -> None:
    calls = _graph("empty_delta")
    provider, account, calendar = _provider(calls)
    window = Window(start=NOW, end=NOW + timedelta(days=15, seconds=1))
    result = provider.sync(account, calendar, POSITION, window)
    # No delta link was requested: the first request is the window read, which got the new end.
    assert result.full is True
    assert [r.url.params.get("$deltatoken") for r in calls.requests] == [None]
    assert result.position is not None and result.position.startswith("delta|2027-01-01T09:00:01Z|")


@pytest.mark.parametrize(
    "position",
    ["", "garbage", "delta|nope|" + DELTA_LINK, "delta|2026-12-31T09:00:00Z|https://evil.test/x",
     "other|2026-12-31T09:00:00Z|" + DELTA_LINK, DELTA_LINK],
)  # fmt: skip
def test_a_position_that_is_not_ours_is_dropped_for_a_full_read(position: str) -> None:
    calls = _graph("first_sync")
    provider, account, calendar = _provider(calls)
    result = provider.sync(account, calendar, position, WINDOW)
    assert result.full is True
    assert all(r.url.host == "graph.microsoft.com" for r in calls.requests)
    assert all("evil" not in str(r.url) for r in calls.requests)


def test_removed_entries_become_removed_ids() -> None:
    provider, account, calendar = _provider(_graph("one_change"))
    result = provider.sync(account, calendar, POSITION, WINDOW)
    assert result.removed_event_ids == ["AAMkADgone="]
    assert [e.event_id for e in result.events] == ["AAMkADchanged="]


def test_pages_are_followed_and_the_link_comes_from_the_last_one() -> None:
    first = deepcopy(recording("first_sync")["body"])
    next_link = f"{DELTA_LINK.split('?')[0]}?$skiptoken=synthetic-page-2"
    first["value"][0]["id"] = "AAMkADpage1="
    del first["@odata.deltaLink"]
    first["@odata.nextLink"] = next_link
    last = recording("first_sync")["body"]
    last["value"][0]["id"] = "AAMkADpage2="
    calls = _serving(first, last)
    provider, account, calendar = _provider(calls)
    result = provider.sync(account, calendar, None, WINDOW)
    assert [e.event_id for e in result.events] == ["AAMkADpage1=", "AAMkADpage2="]
    assert str(calls.requests[1].url) == next_link
    assert result.position == POSITION and result.full is True


def test_a_link_to_another_host_is_never_followed() -> None:
    body = deepcopy(recording("first_sync")["body"])
    del body["@odata.deltaLink"]
    body["@odata.nextLink"] = "https://evil.test/v1.0/steal"
    calls = _serving(body)
    provider, account, calendar = _provider(calls)
    with pytest.raises(VendorFailed):
        provider.sync(account, calendar, None, WINDOW)
    assert all(r.url.host != "evil.test" for r in calls.requests)


# --- Events ---


def test_recurring_occurrences_share_the_series_master_id() -> None:
    provider, account, calendar = _provider(_graph("recurring"))
    events = provider.sync(account, calendar, None, WINDOW).events
    assert len(events) == 3
    assert {e.series_key for e in events} == {"AAMkADmaster="}
    assert {e.ical_uid for e in events} == {"040000008200E00074C5B7101A82E008SERIES"}
    assert len({e.dedupe_key for e in events}) == 1  # told apart by start time, not by key


def test_a_single_event_has_the_ical_uid_as_series_key_and_a_teams_link() -> None:
    provider, account, calendar = _provider(_graph("first_sync"))
    (event,) = provider.sync(account, calendar, None, WINDOW).events
    assert event.series_key == event.ical_uid
    assert event.platform is Platform.TEAMS and event.join_url
    assert event.organiser_address == "organiser@example.com"
    assert event.start == datetime(2026, 12, 17, 10, 0, tzinfo=UTC)
    assert event.etag


def test_a_link_in_the_location_or_body_is_found_when_there_is_no_online_meeting() -> None:
    body = deepcopy(recording("first_sync")["body"])
    body["value"][0]["onlineMeeting"] = None
    body["value"][0]["body"]["content"] = "<a href='https://acme.zoom.us/j/123456789'>Join</a>"
    provider, account, calendar = _provider(_serving(body))
    (event,) = provider.sync(account, calendar, None, WINDOW).events
    assert event.platform is Platform.ZOOM


def test_events_without_an_id_or_times_are_skipped_and_the_sync_succeeds() -> None:
    body = deepcopy(recording("first_sync")["body"])
    good = body["value"][0]
    nameless = {k: v for k, v in good.items() if k != "id"}
    timeless = {**good, "id": "AAMkADnotime="} | {"start": None}
    body["value"] = [nameless, timeless, "not an object", good]
    provider, account, calendar = _provider(_serving(body))
    result = provider.sync(account, calendar, None, WINDOW)
    assert [e.event_id for e in result.events] == [good["id"]]


def test_a_time_zone_other_than_utc_is_converted() -> None:
    body = deepcopy(recording("first_sync")["body"])
    body["value"][0]["start"] = {
        "dateTime": "2026-12-17T11:00:00.0000000",
        "timeZone": "Europe/Paris",
    }
    body["value"][0]["end"] = {
        "dateTime": "2026-12-17T12:00:00.0000000",
        "timeZone": "Europe/Paris",
    }
    provider, account, calendar = _provider(_serving(body))
    (event,) = provider.sync(account, calendar, None, WINDOW).events
    assert event.start == datetime(2026, 12, 17, 10, 0, tzinfo=UTC)


def test_an_event_in_a_windows_zone_is_skipped_and_the_sync_still_succeeds() -> None:
    body = deepcopy(recording("first_sync")["body"])
    odd = deepcopy(body["value"][0])
    odd["id"] = "AAMkADwindows="
    for key in ("start", "end"):
        odd[key]["timeZone"] = "Pacific Standard Time"
    body["value"].insert(0, odd)
    provider, account, calendar = _provider(_serving(body))
    result = provider.sync(account, calendar, None, WINDOW)
    assert [e.event_id for e in result.events] == ["AAMkADkeep="]


# --- Problems ---

_TOKEN_CASES = [
    ("problem_admin_consent_required", VendorProblem.ADMIN_CONSENT_REQUIRED),  # AADSTS65001
    ("problem_admin_consent_required_90094", VendorProblem.ADMIN_CONSENT_REQUIRED),
    ("problem_blocked_by_policy", VendorProblem.BLOCKED_BY_POLICY),  # AADSTS53003
    ("problem_access_revoked", VendorProblem.ACCESS_REVOKED),  # AADSTS70008
    ("problem_access_revoked_50173", VendorProblem.ACCESS_REVOKED),
]


@pytest.mark.parametrize(("name", "problem"), _TOKEN_CASES)
def test_token_endpoint_errors_map_by_their_aadsts_code(name: str, problem: VendorProblem) -> None:
    provider, *_ = _provider(httpx2.MockTransport(lambda r: reply(name)))
    with pytest.raises(CredentialsRejected) as caught:
        provider.complete_sign_in(REGISTRATION, "c", "v", REDIRECT)
    assert caught.value.problem is problem  # type: ignore[attr-defined]
    assert VENDOR_TEXT not in str(caught.value) + repr(caught.value.args)


@pytest.mark.parametrize(
    "body",
    [
        {"error": "invalid_grant", "error_description": VENDOR_TEXT},
        {"error": "invalid_request", "error_codes": [70008], "error_description": VENDOR_TEXT},
    ],
)
def test_invalid_grant_and_a_listed_code_mean_access_was_revoked(body: dict[str, Any]) -> None:
    provider, *_ = _provider(httpx2.MockTransport(lambda r: httpx2.Response(400, json=body)))
    with pytest.raises(CredentialsRejected) as caught:
        provider.complete_sign_in(REGISTRATION, "c", "v", REDIRECT)
    assert caught.value.problem is VendorProblem.ACCESS_REVOKED  # type: ignore[attr-defined]


@pytest.mark.parametrize("name", ["problem_rate_limited", "problem_rate_limited_503"])
def test_429_and_503_are_rate_limiting_with_the_retry_after(name: str) -> None:
    provider, account, _ = _provider(httpx2.MockTransport(lambda r: reply(name)))
    with pytest.raises(VendorUnreachable) as caught:
        provider.list_calendars(account)
    assert caught.value.problem is VendorProblem.RATE_LIMITED  # type: ignore[attr-defined]
    assert caught.value.retry_after == float(recording(name)["headers"]["Retry-After"])  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "code", ["syncStateNotFound", "resyncRequired", "SyncStateNotFound", "ErrorSyncStateNotFound"]
)
def test_a_410_for_expired_delta_state_leads_to_a_full_read(code: str) -> None:
    gone = {"error": {"code": code, "message": VENDOR_TEXT}}
    full = recording("first_sync")["body"]

    def handler(request: httpx2.Request) -> httpx2.Response:
        if "$deltatoken" in str(request.url):
            return httpx2.Response(410, json=gone)
        return httpx2.Response(200, json=full)

    calls = Calls(httpx2.MockTransport(handler))
    provider, account, calendar = _provider(calls)
    result = provider.sync(account, calendar, POSITION, WINDOW)
    assert result.full is True and [e.event_id for e in result.events] == ["AAMkADkeep="]
    assert [r.url.params.get("$deltatoken") for r in calls.requests] == ["synthetic-token-1", None]


def test_another_410_is_not_an_invalid_position() -> None:
    gone = {"error": {"code": "ErrorItemNotFound", "message": VENDOR_TEXT}}
    provider, account, calendar = _provider(
        httpx2.MockTransport(lambda r: httpx2.Response(410, json=gone))
    )
    with pytest.raises(VendorFailed) as caught:
        provider.sync(account, calendar, None, WINDOW)
    assert caught.value.problem is VendorProblem.OTHER  # type: ignore[attr-defined]


# --- Links to other hosts (the access token must never follow one) ---

HOSTILE = [
    "https://graph.microsoft.com.evil.com/x",
    "http://graph.microsoft.com/x",
    "https://graph.microsoft.com@evil.com/",
    "https://evil.com/?graph.microsoft.com",
    "https://evil.com\\@graph.microsoft.com/",
    "https://graph.microsoft.com:8443/x",
]


def _only_graph_gets_the_token(calls: Calls) -> None:
    for request in calls.requests:
        if "Authorization" in request.headers:
            assert request.url.scheme == "https"
            assert request.url.host == "graph.microsoft.com" and request.url.port is None
            assert request.url.path.startswith("/v1.0/")


def _no_link_text(error: BaseException, url: str) -> None:
    text = str(error) + repr(error) + repr(error.args)
    assert url not in text and "evil" not in text and "8443" not in text


@pytest.mark.parametrize("url", HOSTILE)
def test_a_stored_position_with_another_host_is_dropped_for_a_full_read(url: str) -> None:
    calls = _graph("first_sync")
    provider, account, calendar = _provider(calls)
    result = provider.sync(account, calendar, f"delta|2026-12-31T09:00:00Z|{url}", WINDOW)
    assert result.full is True
    _only_graph_gets_the_token(calls)
    assert all("$deltatoken" not in str(r.url) for r in calls.requests)


@pytest.mark.parametrize("url", HOSTILE)
@pytest.mark.parametrize("key", ["@odata.nextLink", "@odata.deltaLink"])
def test_an_events_page_linking_to_another_host_fails_and_is_not_followed(
    url: str, key: str
) -> None:
    body = deepcopy(recording("first_sync")["body"])
    del body["@odata.deltaLink"]
    body[key] = url
    calls = _serving(body)
    provider, account, calendar = _provider(calls)
    with pytest.raises(VendorFailed) as caught:
        provider.sync(account, calendar, None, WINDOW)
    _no_link_text(caught.value, url)
    _only_graph_gets_the_token(calls)
    assert len(calls.requests) == 1


@pytest.mark.parametrize("url", HOSTILE)
def test_a_calendar_list_linking_to_another_host_fails_and_is_not_followed(url: str) -> None:
    body = deepcopy(recording("calendars")["body"])
    body["@odata.nextLink"] = url
    calls = _serving(body)
    provider, account, _ = _provider(calls)
    with pytest.raises(VendorFailed) as caught:
        provider.list_calendars(account)
    _no_link_text(caught.value, url)
    _only_graph_gets_the_token(calls)
    assert len(calls.requests) == 1


# --- Headers and logging ---


def test_authorization_and_prefer_are_sent_and_never_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    calls = _graph("first_sync")
    provider, account, calendar = _provider(calls)
    result = provider.sync(account, calendar, None, WINDOW)
    provider.sync(account, calendar, result.position, WINDOW)
    graph = [r for r in calls.requests if r.url.host == "graph.microsoft.com"]
    assert len(graph) == 2
    for request in graph:
        assert request.headers["Authorization"] == "Bearer stored-access-token"
        assert request.headers["Prefer"] == 'odata.maxpagesize=100, outlook.timezone="UTC"'
    # httpx2's own INFO line holds the URL; the app silences that logger (scribe.logs.setup).
    ours = [r for r in caplog.records if r.name.startswith("scribe")]
    assert ours
    logged = " ".join(r.getMessage() + repr(r.args) for r in ours)
    for secret in (
        "stored-access-token",
        "odata.maxpagesize",
        "outlook.timezone",
        "Synthetic meeting",
        "synthetic-token",
        "teams.microsoft.com",
        "organiser@example.com",
        CALENDAR_ID,
    ):
        assert secret not in logged


def test_only_the_token_endpoint_is_ever_posted_to() -> None:
    calls = _graph("first_sync")
    provider, account, calendar = _provider(calls, expired=True)
    provider.sync(account, calendar, None, WINDOW)
    posts = [r for r in calls.requests if r.method != "GET"]
    assert [(r.method, r.url.host) for r in posts] == [("POST", "login.microsoftonline.com")]


# --- Errors on the sign-in redirect ---


@pytest.mark.parametrize(
    ("error", "subcode", "problem"),
    [
        ("consent_required", "AADSTS65001", VendorProblem.ADMIN_CONSENT_REQUIRED),
        ("access_denied", "AADSTS65001", VendorProblem.ADMIN_CONSENT_REQUIRED),
        ("access_denied", "AADSTS90094", VendorProblem.ADMIN_CONSENT_REQUIRED),
        (None, "AADSTS90094", VendorProblem.ADMIN_CONSENT_REQUIRED),
        ("access_denied", "AADSTS53003", VendorProblem.BLOCKED_BY_POLICY),
        ("interaction_required", "AADSTS53003", VendorProblem.BLOCKED_BY_POLICY),
        ("access_denied", None, None),
        ("access_denied", "AADSTS65004", None),
        ("server_error", None, VendorProblem.OTHER),
        ("invalid_request", "AADSTS50011", VendorProblem.OTHER),
    ],
)
def test_redirect_errors_map_from_their_aadsts_code(
    error: str | None, subcode: str | None, problem: VendorProblem | None
) -> None:
    provider, *_ = _provider(_graph("sign_in"))
    assert provider.redirect_problem(error, subcode) is problem
