"""What is specific to the Google vendor; the shared contract runs in test_contract.py."""

import base64
import json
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
    ProviderProblem,
    StoredTokens,
    VendorProblem,
    WatchedCalendar,
    Window,
)
from scribe.core.ports import CredentialsRejected, VendorFailed, VendorUnreachable
from scribe.providers.calendar.google import GOOGLE, GoogleCalendar, _google_url
from tests.fakes.calendar_vendor import FakeAccountSecrets
from tests.providers.calendar.google_case import (
    CALENDAR_ID,
    POSITION,
    VENDOR_TEXT,
    GoogleCase,
    recording,
)

NOW = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)
WINDOW = Window(start=NOW, end=NOW + timedelta(days=14))
REDIRECT = "http://127.0.0.1:53123/"
REGISTRATION = GoogleCase.registration
VAULT_SECRET = "vault-client-secret-1"
ACCOUNT_ID = "google-account"


class Calls(httpx2.BaseTransport):
    def __init__(self, inner: httpx2.BaseTransport) -> None:
        self.inner = inner
        self.requests: list[httpx2.Request] = []

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return self.inner.handle_request(request)


def _provider(
    transport: httpx2.BaseTransport, *, expired: bool = False, secret: str | None = VAULT_SECRET
) -> tuple[GoogleCalendar, AccountRecord, WatchedCalendar]:
    secrets = FakeAccountSecrets()
    secrets.stored[ACCOUNT_ID] = StoredTokens(
        "stored-access-token", "stored-refresh-token", NOW + timedelta(days=-1 if expired else 1)
    )
    if secret:
        secrets.secrets[ACCOUNT_ID] = secret
    provider = GoogleCalendar(
        httpx2.Client(transport=transport), secrets, lambda: NOW, sleep=lambda _: None
    )
    account = AccountRecord(
        id=ACCOUNT_ID,
        vendor_id="google",
        address="person@example.com",
        display_name="Example Person",
        client_id=REGISTRATION.values["client_id"],
        authority=None,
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


def _google(scenario: str) -> Calls:
    return Calls(GoogleCase().transport(scenario))


def _serving(*answers: httpx2.Response) -> Calls:
    """A transport answering each request with the next answer."""
    queue = list(answers)
    return Calls(httpx2.MockTransport(lambda request: queue.pop(0)))


def _json(body: dict[str, Any], status: int = 200, **headers: str) -> httpx2.Response:
    return httpx2.Response(status, json=body, headers=headers)


def _page(*items: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"kind": "calendar#events", "items": list(items), **extra}


def _event(**extra: Any) -> dict[str, Any]:
    event = deepcopy(recording("first_sync")["body"]["items"][0])
    event.update(extra)
    return {k: v for k, v in event.items() if v is not None}


def _events(calls: Calls) -> list[httpx2.Request]:
    return [r for r in calls.requests if r.url.path.endswith("/events")]


# --- Declaration ---


def test_the_declaration_names_the_registration_fields_and_scopes() -> None:
    assert (GOOGLE.id, GOOGLE.name, GOOGLE.multi_account) == ("google", "Google Calendar", True)
    assert GOOGLE.sign_in is not None
    fields = {f.id: f.secret for f in GOOGLE.sign_in.registration}
    assert fields == {"client_id": False, "client_secret": True}
    assert GOOGLE.sign_in.scopes == GoogleCase.expected_scopes
    assert set(GOOGLE.capabilities) == {
        "delta-sync",
        "multiple-calendars",
        "join-link-data",
        "response-status",
    }


# --- Sign-in ---


def test_the_authorize_address_asks_for_offline_access_and_consent() -> None:
    provider, *_ = _provider(_google("calendars"))
    url = provider.sign_in_request(REGISTRATION, REDIRECT).url
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    assert (parts.scheme, parts.netloc, parts.path) == (
        "https",
        "accounts.google.com",
        "/o/oauth2/v2/auth",
    )
    assert query["access_type"] == ["offline"] and query["prompt"] == ["consent"]
    assert query["client_id"] == [REGISTRATION.values["client_id"]]
    assert "client_secret" not in query and REGISTRATION.values["client_secret"] not in url


def test_the_code_exchange_posts_the_registration_secret_and_reads_the_id_token() -> None:
    calls = _google("sign_in")
    provider, *_ = _provider(calls)
    identity, tokens = provider.complete_sign_in(REGISTRATION, "the-code", "the-verifier", REDIRECT)
    assert [(r.method, r.url.host) for r in calls.requests] == [("POST", "oauth2.googleapis.com")]
    post = calls.requests[0]
    assert post.url.path == "/token"
    form = parse_qs(post.content.decode())
    assert form["grant_type"] == ["authorization_code"] and form["code"] == ["the-code"]
    assert form["code_verifier"] == ["the-verifier"]
    assert form["client_secret"] == [REGISTRATION.values["client_secret"]]
    assert (identity.address, identity.display_name) == ("person@example.com", "Example Person")
    assert tokens.refresh_token == "synthetic-refresh-1"


def _token_with_claims(claims: dict[str, Any] | None) -> httpx2.Response:
    body = deepcopy(recording("token")["body"])
    if claims is None:
        del body["id_token"]
    else:
        payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        body["id_token"] = f"e30.{payload}.sig"
    return _json(body)


def test_the_display_name_falls_back_to_the_address() -> None:
    for claims in ({"email": "only@example.com"}, {"email": "only@example.com", "name": ""}):
        provider, *_ = _provider(_serving(_token_with_claims(claims)))
        identity, _ = provider.complete_sign_in(REGISTRATION, "c", "v", REDIRECT)
        assert (identity.address, identity.display_name) == ("only@example.com",) * 2


@pytest.mark.parametrize("claims", [None, {"name": "No Address"}, {"email": 7}])
def test_an_id_token_without_an_address_fails_the_sign_in(claims: dict[str, Any] | None) -> None:
    provider, *_ = _provider(_serving(_token_with_claims(claims)))
    with pytest.raises(VendorFailed):
        provider.complete_sign_in(REGISTRATION, "c", "v", REDIRECT)


def test_a_malformed_id_token_fails_the_sign_in() -> None:
    body = deepcopy(recording("token")["body"])
    body["id_token"] = "not-a-jwt"
    provider, *_ = _provider(_serving(_json(body)))
    with pytest.raises(VendorFailed):
        provider.complete_sign_in(REGISTRATION, "c", "v", REDIRECT)


def test_a_refresh_sends_the_client_secret_from_the_vault() -> None:
    calls = _google("calendars")
    provider, account, _ = _provider(calls, expired=True)
    provider.list_calendars(account)
    post = next(r for r in calls.requests if r.method == "POST")
    assert post.url.host == "oauth2.googleapis.com" and post.url.path == "/token"
    form = parse_qs(post.content.decode())
    assert form["grant_type"] == ["refresh_token"]
    assert form["refresh_token"] == ["stored-refresh-token"]
    assert form["client_id"] == [REGISTRATION.values["client_id"]]
    assert form["client_secret"] == [VAULT_SECRET]


def test_a_refresh_without_a_vault_secret_needs_reconnect_and_sends_nothing() -> None:
    calls = _google("calendars")
    provider, account, _ = _provider(calls, expired=True, secret=None)
    with pytest.raises(CredentialsRejected) as caught:
        provider.list_calendars(account)
    assert caught.value.problem is VendorProblem.ACCESS_REVOKED
    assert calls.requests == []


# --- invalid_grant ---


def test_invalid_grant_means_access_was_revoked_and_is_a_credentials_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    provider, account, _ = _provider(_google("problem:access_revoked"), expired=True)
    with pytest.raises(CredentialsRejected) as caught:
        provider.list_calendars(account)
    error = caught.value
    assert getattr(error, "problem", None) is VendorProblem.ACCESS_REVOKED
    text = str(error) + repr(error) + repr(error.args)
    for hidden in (VENDOR_TEXT, VAULT_SECRET, "stored-refresh-token", "stored-access-token"):
        assert hidden not in text
    logged = " ".join(r.getMessage() + repr(r.args) for r in caplog.records)
    for hidden in (VENDOR_TEXT, VAULT_SECRET, "stored-refresh-token", "synthetic-secret-1"):
        assert hidden not in logged


def test_the_client_secret_is_in_no_failure_text_or_log(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    for scenario in ("problem:other", "problem:rate_limited", "problem:unreachable"):
        provider, account, _ = _provider(_google(scenario), expired=True)
        with pytest.raises(Exception) as caught:
            provider.list_calendars(account)
        error = caught.value
        text = str(error) + repr(error) + repr(error.args)
        assert VAULT_SECRET not in text and VENDOR_TEXT not in text
    logged = " ".join(r.getMessage() + repr(r.args) for r in caplog.records)
    assert VAULT_SECRET not in logged


# --- Calendars ---


def test_calendars_come_from_the_calendar_list_with_the_primary_one_flagged() -> None:
    calls = _google("calendars")
    provider, account, _ = _provider(calls)
    found = provider.list_calendars(account)
    assert [(c.id, c.name, c.is_primary) for c in found] == [
        (CALENDAR_ID, "Work", True),
        ("team-calendar@group.calendar.example.invalid", "Team", False),
    ]
    assert calls.requests[0].url.path == "/calendar/v3/users/me/calendarList"


def test_calendar_list_pages_are_followed_by_page_token() -> None:
    first = _json({"items": [{"id": "a", "summary": "A"}], "nextPageToken": "page-2"})
    second = _json({"items": [{"id": "b", "summary": "B", "primary": True}]})
    calls = _serving(first, second)
    provider, account, _ = _provider(calls)
    assert [c.id for c in provider.list_calendars(account)] == ["a", "b"]
    assert "pageToken" not in calls.requests[0].url.params
    assert calls.requests[1].url.params["pageToken"] == "page-2"
    assert calls.requests[1].url.host == "www.googleapis.com"


# --- Reading events ---


def test_a_full_read_asks_for_the_window_with_single_events_and_no_sync_token() -> None:
    calls = _google("first_sync")
    provider, account, calendar = _provider(calls)
    result = provider.sync(account, calendar, None, WINDOW)
    assert result.full is True and result.position == "synthetic-sync-1"
    (request,) = _events(calls)
    assert request.url.host == "www.googleapis.com"
    assert request.url.path == "/calendar/v3/calendars/person@example.com/events"
    assert request.url.params["singleEvents"] == "true"
    assert request.url.params["timeMin"] == "2026-12-17T09:00:00Z"
    assert request.url.params["timeMax"] == "2026-12-31T09:00:00Z"
    assert "syncToken" not in request.url.params


def test_a_sync_token_request_carries_no_time_bounds() -> None:
    calls = _google("one_change")
    provider, account, calendar = _provider(calls)
    result = provider.sync(account, calendar, POSITION, WINDOW)
    assert result.full is False and result.position == "synthetic-sync-2"
    (request,) = _events(calls)
    assert request.url.params["syncToken"] == POSITION
    assert request.url.params["singleEvents"] == "true"
    for name in ("timeMin", "timeMax", "updatedMin", "orderBy", "q"):
        assert name not in request.url.params


def test_a_410_drops_the_token_and_reads_the_window_again() -> None:
    calls = _google("invalid_position")
    provider, account, calendar = _provider(calls)
    result = provider.sync(account, calendar, POSITION, WINDOW)
    first, second = _events(calls)
    assert first.url.params["syncToken"] == POSITION and "timeMin" not in first.url.params
    assert "syncToken" not in second.url.params and "timeMin" in second.url.params
    assert result.full is True and result.position == "synthetic-sync-1"


def test_pages_are_followed_and_the_sync_token_comes_from_the_last_one() -> None:
    one = _json(_page(_event(id="e1"), nextPageToken="page-2"))
    two = _json(_page(_event(id="e2"), nextPageToken="page-3"))
    three = _json(_page(_event(id="e3"), nextSyncToken="final-token"))
    calls = _serving(one, two, three)
    provider, account, calendar = _provider(calls)
    result = provider.sync(account, calendar, None, WINDOW)
    assert [e.event_id for e in result.events] == ["e1", "e2", "e3"]
    assert (result.position, result.full) == ("final-token", True)
    assert [r.url.params.get("pageToken") for r in calls.requests] == [None, "page-2", "page-3"]
    assert all("timeMin" in r.url.params for r in calls.requests)


def test_pages_of_a_sync_token_read_keep_the_token_and_no_time_bounds() -> None:
    one = _json(_page(_event(id="e1"), nextPageToken="page-2"))
    two = _json(_page(_event(id="e2"), nextSyncToken="final-token"))
    calls = _serving(one, two)
    provider, account, calendar = _provider(calls)
    result = provider.sync(account, calendar, POSITION, WINDOW)
    assert (result.position, result.full) == ("final-token", False)
    for request in calls.requests:
        assert request.url.params["syncToken"] == POSITION
        assert "timeMin" not in request.url.params and "timeMax" not in request.url.params
    assert calls.requests[1].url.params["pageToken"] == "page-2"


# --- Events ---


def test_the_conference_video_entry_beats_the_hangout_link() -> None:
    entry = "https://meet.google.com/aaa-bbbb-ccc"
    other = "https://meet.google.com/zzz-yyyy-xxx"
    event = _event(
        hangoutLink=other,
        conferenceData={
            "entryPoints": [
                {"entryPointType": "phone", "uri": "tel:+10000000000"},
                {"entryPointType": "video", "uri": entry},
            ]
        },
    )
    provider, account, calendar = _provider(_serving(_json(_page(event, nextSyncToken="t"))))
    (result,) = provider.sync(account, calendar, None, WINDOW).events
    assert (result.join_url, result.platform) == (entry, Platform.MEET)


def test_a_hangout_link_alone_is_a_meet_link() -> None:
    event = _event(conferenceData=None)
    provider, account, calendar = _provider(_serving(_json(_page(event, nextSyncToken="t"))))
    (result,) = provider.sync(account, calendar, None, WINDOW).events
    assert (result.join_url, result.platform) == (
        "https://meet.google.com/abc-defg-hij",
        Platform.MEET,
    )


def test_a_link_in_the_location_is_found_when_there_is_no_conference_data() -> None:
    event = _event(
        conferenceData=None,
        hangoutLink=None,
        location="https://teams.microsoft.com/l/meetup-join/19%3ameeting_ZXhhbXBsZQ%40thread.v2/0",
    )
    provider, account, calendar = _provider(_serving(_json(_page(event, nextSyncToken="t"))))
    (result,) = provider.sync(account, calendar, None, WINDOW).events
    assert result.platform is Platform.TEAMS


def test_the_series_key_and_ical_uid_of_an_occurrence() -> None:
    provider, account, calendar = _provider(_google("recurring"))
    events = provider.sync(account, calendar, None, WINDOW).events
    assert {e.series_key for e in events} == {"series1"}
    assert {e.ical_uid for e in events} == {"series1@google.com"}


def test_a_start_with_an_offset_is_converted_to_utc() -> None:
    provider, account, calendar = _provider(_google("first_sync"))
    (event,) = provider.sync(account, calendar, None, WINDOW).events
    assert event.start == datetime(2026, 12, 17, 10, 0, tzinfo=UTC)
    assert event.end == datetime(2026, 12, 17, 10, 30, tzinfo=UTC)


def test_a_start_without_an_offset_uses_its_time_zone_across_a_dst_change() -> None:
    event = _event(
        start={"dateTime": "2026-12-20T09:00:00", "timeZone": "America/New_York"},
        end={"dateTime": "2026-12-20T09:30:00", "timeZone": "America/New_York"},
    )
    provider, account, calendar = _provider(_serving(_json(_page(event, nextSyncToken="t"))))
    (result,) = provider.sync(account, calendar, None, WINDOW).events
    assert result.start == datetime(2026, 12, 20, 14, 0, tzinfo=UTC)


def test_events_without_an_id_times_or_a_known_zone_are_skipped_and_the_sync_succeeds() -> None:
    bad = [
        {k: v for k, v in _event().items() if k != "id"},
        {k: v for k, v in _event(id="no-start").items() if k != "start"},
        _event(id="bad-zone", start={"dateTime": "2026-12-20T09:00:00", "timeZone": "Not/AZone"}),
        _event(id="bad-time", start={"dateTime": "garbage"}),
        {"id": "no-status-only-id", "kind": "calendar#event"},
        "not an object",
    ]
    good = _event(id="good")
    provider, account, calendar = _provider(_serving(_json(_page(*bad, good, nextSyncToken="t"))))
    result = provider.sync(account, calendar, None, WINDOW)
    assert [e.event_id for e in result.events] == ["good"]
    assert result.position == "t"


def test_an_event_that_became_declined_cancelled_or_all_day_is_reported_removed() -> None:
    declined = _event(id="d")
    declined["attendees"] = [
        {"email": "person@example.com", "self": True, "responseStatus": "declined"}
    ]
    other_declined = _event(id="not-me")
    other_declined["attendees"] = [{"email": "x@example.com", "responseStatus": "declined"}]
    all_day = _event(id="a", start={"date": "2026-12-18"}, end={"date": "2026-12-19"})
    cancelled = {"id": "c", "status": "cancelled"}
    body = _page(declined, other_declined, all_day, cancelled, nextSyncToken="t")
    provider, account, calendar = _provider(_serving(_json(body)))
    result = provider.sync(account, calendar, None, WINDOW)
    assert [e.event_id for e in result.events] == ["not-me"]
    assert sorted(result.removed_event_ids) == ["a", "c", "d"]


# --- Errors ---


@pytest.mark.parametrize("reason", ["rateLimitExceeded", "userRateLimitExceeded"])
def test_a_403_for_rate_limits_is_rate_limiting(reason: str) -> None:
    body = {"error": {"code": 403, "errors": [{"reason": reason}], "message": VENDOR_TEXT}}
    provider, account, _ = _provider(_serving(*[_json(body, 403)] * 3))
    with pytest.raises(VendorUnreachable) as caught:
        provider.list_calendars(account)
    assert getattr(caught.value, "problem", None) is VendorProblem.RATE_LIMITED


@pytest.mark.parametrize("status", [429, 503])
def test_429_and_503_are_rate_limiting_with_the_retry_after(status: int) -> None:
    answers = [httpx2.Response(status, headers={"Retry-After": "99"}, json={})] * 3
    provider, account, _ = _provider(_serving(*answers))
    with pytest.raises(VendorUnreachable) as caught:
        provider.list_calendars(account)
    assert getattr(caught.value, "problem", None) is VendorProblem.RATE_LIMITED
    assert getattr(caught.value, "retry_after", None) == 99.0


def test_another_403_is_not_rate_limiting() -> None:
    body = {"error": {"code": 403, "errors": [{"reason": "forbidden"}], "message": VENDOR_TEXT}}
    provider, account, _ = _provider(_serving(_json(body, 403)))
    with pytest.raises(VendorFailed) as caught:
        provider.list_calendars(account)
    assert getattr(caught.value, "problem", None) is VendorProblem.OTHER


def test_an_answer_that_is_not_json_is_another_problem() -> None:
    provider, account, _ = _provider(
        _serving(httpx2.Response(502, text="<html>bad gateway</html>"))
    )
    with pytest.raises(VendorFailed):
        provider.list_calendars(account)


# --- Hostile links and tokens ---

LOOKALIKES = [
    "https://evil.com@www.googleapis.com/calendar/v3/users/me/calendarList",
    "https://www.googleapis.com.evil.com/calendar/v3/users/me/calendarList",
    "https://www.googleapis.com@evil.com/calendar/v3/users/me/calendarList",
    "http://www.googleapis.com/calendar/v3/users/me/calendarList",
    "https://www.googleapis.com:8443/calendar/v3/users/me/calendarList",
    "https://www.googleapis.com:443/calendar/v3/users/me/calendarList",
    "https://evil.com/www.googleapis.com/calendar/v3",
    "https://www.googleapis.com\\@evil.com/calendar/v3",
    "https://www.googleapis.com /calendar/v3",
    "https://www.googleapis.com/calendar/v3\n/x",
    "https://www.googleapis.com/calendar/v3/\x00",
    "//www.googleapis.com/calendar/v3",
    "https://user:pw@www.googleapis.com/calendar/v3",
    "https://accounts.google.com/o/oauth2/v2/auth",
    "",
]


@pytest.mark.parametrize("url", LOOKALIKES)
def test_a_url_that_is_not_the_google_api_over_https_is_refused(url: str) -> None:
    with pytest.raises(ProviderProblem) as caught:
        _google_url(url)
    assert caught.value.problem is VendorProblem.OTHER
    assert not url or url not in str(caught.value) + repr(caught.value.args)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.googleapis.com/calendar/v3/users/me/calendarList",
        "https://www.googleapis.com/calendar/v3/calendars/person%40example.com/events?x=1",
        "https://WWW.GOOGLEAPIS.COM/calendar/v3/users/me/calendarList",
    ],
)
def test_the_google_api_over_https_is_accepted(url: str) -> None:
    assert _google_url(url) == url


def _tokens_only_to_google(calls: Calls) -> None:
    for request in calls.requests:
        if "Authorization" in request.headers:
            assert request.url.scheme == "https"
            assert request.url.host == "www.googleapis.com" and request.url.port is None
            assert request.url.path.startswith("/calendar/v3/")


UNSAFE_POSITIONS = [
    "has space",
    "pipe|token",
    "new\nline",
    "tab\ttoken",
    "back\\slash",
    "https://evil.com/?syncToken=1",
    "x" * 5000,
    "page|full|",
    "page|nope|abc",
    "page|sync|abc",
    "a&timeMin=1",
    "a#b",
    "",
]


@pytest.mark.parametrize("position", UNSAFE_POSITIONS)
def test_a_stored_position_with_unsafe_characters_is_dropped_for_a_full_read(
    position: str,
) -> None:
    calls = _google("first_sync")
    provider, account, calendar = _provider(calls)
    result = provider.sync(account, calendar, position, WINDOW)
    assert result.full is True
    assert all(
        "syncToken" not in r.url.params for r in calls.requests if r.url.path.endswith("/events")
    )
    _tokens_only_to_google(calls)


@pytest.mark.parametrize(
    "token",
    ["CKjh7LzCsYQDEKjh7LzCsYQDGAU=", "abc_def-ghi.jkl~mno+pqr/stu==", "0123456789"],
)
def test_a_legitimate_sync_token_is_used_as_it_is(token: str) -> None:
    calls = _google("one_change")
    provider, account, calendar = _provider(calls)
    result = provider.sync(account, calendar, token, WINDOW)
    assert result.full is False
    (request,) = _events(calls)
    assert request.url.params["syncToken"] == token
    _tokens_only_to_google(calls)


@pytest.mark.parametrize("key", ["nextPageToken", "nextSyncToken"])
@pytest.mark.parametrize("value", ["https://evil.com/x", "a b", "a|b", "x" * 5000, "a\nb", 7])
def test_an_unsafe_token_from_a_response_fails_and_is_not_followed(key: str, value: Any) -> None:
    body = _page(_event(id="e1"), **{key: value})
    calls = _serving(_json(body))
    provider, account, calendar = _provider(calls)
    with pytest.raises(VendorFailed) as caught:
        provider.sync(account, calendar, None, WINDOW)
    assert "evil" not in str(caught.value) + repr(caught.value.args)
    assert len(calls.requests) == 1
    _tokens_only_to_google(calls)


def test_a_calendar_list_with_an_unsafe_page_token_fails_and_is_not_followed() -> None:
    body = {"items": [{"id": "a"}], "nextPageToken": "https://evil.com/x"}
    calls = _serving(_json(body))
    provider, account, _ = _provider(calls)
    with pytest.raises(VendorFailed):
        provider.list_calendars(account)
    assert len(calls.requests) == 1


def test_a_calendar_id_cannot_change_the_path_or_host() -> None:
    calls = _google("first_sync")
    provider, account, calendar = _provider(calls)
    odd = calendar.model_copy(update={"calendar_id": "x/../../users/me?evil=1#f"})
    provider.sync(account, odd, None, WINDOW)
    (request,) = _events(calls)
    assert request.url.host == "www.googleapis.com"
    assert request.url.raw_path.startswith(
        b"/calendar/v3/calendars/x%2F..%2F..%2Fusers%2Fme%3Fevil%3D1%23f/events"
    )
    assert "evil" not in request.url.params
    _tokens_only_to_google(calls)


# --- Headers, logging and writes ---


def test_authorization_is_sent_and_nothing_sensitive_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    calls = _google("first_sync")
    provider, account, calendar = _provider(calls, expired=True)
    result = provider.sync(account, calendar, None, WINDOW)
    provider.sync(account, calendar, result.position, WINDOW)
    api = [r for r in calls.requests if r.url.host == "www.googleapis.com"]
    assert len(api) == 2
    assert all(r.headers["Authorization"] == "Bearer synthetic-access-1" for r in api)
    ours = [r for r in caplog.records if r.name.startswith("scribe")]
    assert ours
    logged = " ".join(r.getMessage() + repr(r.args) for r in ours)
    for secret in (
        "synthetic-access-1",
        "synthetic-refresh-1",
        "stored-refresh-token",
        VAULT_SECRET,
        "Synthetic meeting",
        "synthetic-sync",
        "meet.google.com",
        "organiser@example.com",
        "person@example.com",
    ):
        assert secret not in logged


def test_only_the_token_endpoint_is_ever_posted_to() -> None:
    calls = _google("first_sync")
    provider, account, calendar = _provider(calls, expired=True)
    provider.sync(account, calendar, None, WINDOW)
    posts = [r for r in calls.requests if r.method != "GET"]
    assert [(r.method, r.url.host, r.url.path) for r in posts] == [
        ("POST", "oauth2.googleapis.com", "/token")
    ]


# --- The shared registration's user cap (best effort) ---

CAP_TEXT = f"{VENDOR_TEXT}: user cap reached"


@pytest.mark.parametrize(
    "description",
    [CAP_TEXT, "User Limit exceeded", "the MAXIMUM NUMBER OF USERS", "too many users"],
)
def test_a_cap_error_on_redirect_and_token_is_user_cap_reached(description: str) -> None:
    body = deepcopy(recording("problem_user_cap")["body"])
    body["error_description"] = description
    provider, *_ = _provider(_serving(_json(body, status=400)))
    assert (
        provider.redirect_problem("access_denied", None, description)
        is VendorProblem.USER_CAP_REACHED
    )
    with pytest.raises(VendorFailed) as caught:
        provider.complete_sign_in(REGISTRATION, "c", "v", REDIRECT)
    assert caught.value.problem is VendorProblem.USER_CAP_REACHED


@pytest.mark.parametrize("description", ["The user denied", "", None])
def test_any_other_access_denied_stays_a_cancel(description: str | None) -> None:
    body = {"error": "access_denied", "error_description": description}
    provider, *_ = _provider(_serving(_json(body, status=400)))
    assert provider.redirect_problem("access_denied", None, description) is None
    with pytest.raises(VendorFailed) as caught:
        provider.complete_sign_in(REGISTRATION, "c", "v", REDIRECT)
    assert caught.value.problem is VendorProblem.OTHER


def test_cap_wording_without_access_denied_is_not_a_cap() -> None:
    provider, *_ = _provider(_google("calendars"))
    assert provider.redirect_problem("server_error", None, CAP_TEXT) is VendorProblem.OTHER


def test_invalid_grant_is_still_access_revoked() -> None:
    body = {"error": "invalid_grant", "error_description": CAP_TEXT}
    provider, account, _ = _provider(_serving(_json(body, status=400)), expired=True)
    with pytest.raises(CredentialsRejected) as caught:
        provider.list_calendars(account)
    assert caught.value.problem is VendorProblem.ACCESS_REVOKED


def test_the_description_is_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    provider, *_ = _provider(_serving(_json(recording("problem_user_cap")["body"], status=400)))
    provider.redirect_problem("access_denied", None, CAP_TEXT)
    with pytest.raises(VendorFailed) as caught:
        provider.complete_sign_in(REGISTRATION, "c", "v", REDIRECT)
    error = caught.value
    assert VENDOR_TEXT not in str(error) + repr(error) + repr(error.args)
    logged = " ".join(r.getMessage() + repr(r.args) for r in caplog.records)
    assert VENDOR_TEXT not in logged and "cap reached" not in logged
