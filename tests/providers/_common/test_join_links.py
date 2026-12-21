import pytest

from scribe.core.calendar_types import Platform
from scribe.providers._common.join_links import JoinInfo, extract_join, join_key

TEAMS = "https://teams.microsoft.com/l/meetup-join/19%3ameeting_abc%40thread.v2/0?context=x"
MEET = "https://meet.google.com/abc-defg-hij"
ZOOM = "https://us02web.zoom.us/j/123?pwd=x"


@pytest.mark.parametrize(
    ("structured", "location", "description", "platform", "url"),
    [
        (TEAMS, None, None, Platform.TEAMS, TEAMS),
        (
            "https://teams.live.com/meet/9",
            None,
            None,
            Platform.TEAMS,
            "https://teams.live.com/meet/9",
        ),
        (None, MEET, None, Platform.MEET, MEET),
        (None, None, f"Join: {ZOOM}", Platform.ZOOM, ZOOM),
        (
            None,
            "https://acme.webex.com/meet/x",
            None,
            Platform.WEBEX,
            "https://acme.webex.com/meet/x",
        ),
        (None, "https://whereby.com/room", None, Platform.OTHER, "https://whereby.com/room"),
        (None, "https://meet.jit.si/Room", None, Platform.OTHER, "https://meet.jit.si/Room"),
        (None, None, None, Platform.NONE, None),
        ("", "Room 4", "Agenda only", Platform.NONE, None),
        (None, "http://zoom.us/j/1", None, Platform.NONE, None),
        (None, "javascript:alert(1)", "file:///etc/passwd data:text/html,x", Platform.NONE, None),
        (None, "https://example.com/page", "https://example.org/x", Platform.NONE, None),
        # structured wins over location wins over description
        (TEAMS, MEET, ZOOM, Platform.TEAMS, TEAMS),
        (None, MEET, ZOOM, Platform.MEET, MEET),
        # unrecognised https in the structured field is still OTHER
        ("https://example.com/room", MEET, None, Platform.OTHER, "https://example.com/room"),
        # unrecognised URL in free text is ignored; recognised one after it is found
        (None, None, f"see https://example.com/a then {ZOOM}", Platform.ZOOM, ZOOM),
        # first recognised link within a source
        (None, f"{MEET} {ZOOM}", None, Platform.MEET, MEET),
        # trailing punctuation and delimiters
        (None, None, f"Link: ({MEET}).", Platform.MEET, MEET),
        (None, None, f'<a href="{MEET}">x</a>', Platform.MEET, MEET),
        (None, None, f"{MEET},", Platform.MEET, MEET),
        # look-alike hosts are not matched
        (None, "https://notzoom.us/j/1", None, Platform.NONE, None),
        (None, "https://zoom.us.evil.example/j/1", None, Platform.NONE, None),
        # "other" hosts are a fixed list: no host-name pattern lets free text name its own
        (None, "https://jitsi.attacker.example/room", None, Platform.NONE, None),
        (None, None, "https://meet.jitsi.attacker.example/room", Platform.NONE, None),
        (
            None,
            "https://team.meet.jit.si/Room",
            None,
            Platform.OTHER,
            "https://team.meet.jit.si/Room",
        ),
        (None, "https://evil.example/?u=https://zoom.us/j/1", None, Platform.NONE, None),
    ],
)
def test_extract_join(
    structured: str | None,
    location: str | None,
    description: str | None,
    platform: Platform,
    url: str | None,
) -> None:
    assert extract_join(structured, location, description) == JoinInfo(platform, url)


def test_structured_http_is_rejected() -> None:
    assert extract_join("http://zoom.us/j/1", None, None) == JoinInfo(Platform.NONE, None)


def test_join_key_ignores_query_and_case() -> None:
    a = join_key("https://US02web.zoom.us/j/123?pwd=x")
    b = join_key("https://us02web.zoom.us/j/123?pwd=y#frag")
    assert a == b == "https://us02web.zoom.us/j/123"


def test_join_key_differs_by_meeting_id() -> None:
    assert join_key("https://zoom.us/j/1") != join_key("https://zoom.us/j/2")


def test_join_key_keeps_teams_path_and_strips_trailing_slash() -> None:
    assert (
        join_key(TEAMS)
        == "https://teams.microsoft.com/l/meetup-join/19%3ameeting_abc%40thread.v2/0"
    )
    assert join_key("https://meet.google.com/abc-defg-hij/") == MEET


NONE = JoinInfo(Platform.NONE, None)


@pytest.mark.parametrize(
    "bad",
    [
        "https://evil.com\\@zoom.us/j/1",
        "https://evil.com\\.zoom.us/",
        "https://zoom.us@evil.com/",
        "https://user@zoom.us/j/1",
        "https://zoom.us/j/1\x00",
        "https://zoom.us/j/1\x07x",
        "https://zoom.us/j/\x7f1",
        "https://z\u043eom.us/j/1",
        "https://zoom.us\\j\\1",
    ],
)
@pytest.mark.parametrize("field", [0, 1, 2])
def test_unsafe_urls_are_rejected(bad: str, field: int) -> None:
    args: list[str | None] = [None, None, None]
    args[field] = bad
    assert extract_join(args[0], args[1], args[2]) == NONE


@pytest.mark.parametrize(
    "lookalike", ["https://evilzoom.us/j/1", "https://notmeet.google.com.attacker.io/x"]
)
@pytest.mark.parametrize("field", [1, 2])
def test_lookalike_hosts_are_ignored_in_free_text(lookalike: str, field: int) -> None:
    args: list[str | None] = [None, None, None]
    args[field] = lookalike
    assert extract_join(args[0], args[1], args[2]) == NONE


def test_lookalike_host_in_structured_field_is_other_not_a_platform() -> None:
    url = "https://evilzoom.us/j/1"
    assert extract_join(url, None, None) == JoinInfo(Platform.OTHER, url)


def test_scheme_is_returned_lowercased() -> None:
    assert extract_join(None, "HTTPS://Zoom.us/j/1", None) == JoinInfo(
        Platform.ZOOM, "https://Zoom.us/j/1"
    )


@pytest.mark.parametrize("closer", ["]", "}", ")", ".", ","])
def test_closing_punctuation_is_not_part_of_url(closer: str) -> None:
    assert extract_join(None, None, f"x https://zoom.us/j/1{closer}") == JoinInfo(
        Platform.ZOOM, "https://zoom.us/j/1"
    )


def test_join_key_ignores_port() -> None:
    assert join_key("https://zoom.us:443/j/1") == join_key("https://zoom.us/j/1")


def test_join_key_teams_ignores_differing_query() -> None:
    base = "https://teams.microsoft.com/l/meetup-join/19%3ameeting_abc%40thread.v2/0"
    assert join_key(base + "?context=a") == join_key(base + "?context=b#x")


@pytest.mark.parametrize("bad", ["https://[bad/j", "  HTTPS://Evil.com\\@Zoom.us/j/1 ", "\x00"])
def test_join_key_is_total(bad: str) -> None:
    assert join_key(bad) == bad.strip().lower()
