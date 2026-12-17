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
