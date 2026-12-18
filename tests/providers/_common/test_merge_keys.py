"""Dedupe and series keys: one place, one rule (D6)."""

import pytest

from scribe.providers._common.merge_keys import dedupe_key, series_key

URL = "https://teams.microsoft.com/l/meetup-join/abc"


@pytest.mark.parametrize(
    ("a", "b"),
    [
        (("uid-1", None, "acc1", "e1"), ("uid-1", None, "acc2", "e9")),
        (("uid-1", URL, "acc1", "e1"), ("uid-1", "https://zoom.us/j/1", "acc2", "e2")),
        ((None, URL, "acc1", "e1"), (None, URL + "?pwd=x#frag", "acc2", "e2")),
        (
            (None, "https://Teams.Microsoft.com/l/meetup-join/abc/", "acc1", "e1"),
            (None, "https://teams.microsoft.com/l/meetup-join/abc?a=1", "acc2", "e2"),
        ),
    ],
)
def test_same_meeting_same_key(a: tuple[str | None, ...], b: tuple[str | None, ...]) -> None:
    assert dedupe_key(*a) == dedupe_key(*b)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ((None, None, "acc1", "e1"), (None, None, "acc2", "e1")),
        ((None, None, "acc1", "e1"), (None, None, "acc1", "e2")),
        (("", None, "acc1", "e1"), ("", None, "acc2", "e1")),
        (("   ", None, "acc1", "e1"), ("  ", None, "acc2", "e1")),
        (("uid-1", None, "acc1", "e1"), ("uid-2", None, "acc1", "e1")),
        ((None, URL, "acc1", "e1"), (None, URL + "x", "acc1", "e1")),
        (("uid-1", None, "acc1", "e1"), (None, URL, "acc1", "e1")),
        (("", "  ", "acc1", "e1"), ("", "  ", "acc2", "e1")),
        ((None, "", "acc1", "e1"), (None, "", "acc2", "e1")),
    ],
)
def test_different_meetings_distinct_keys(
    a: tuple[str | None, ...], b: tuple[str | None, ...]
) -> None:
    assert dedupe_key(*a) != dedupe_key(*b)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "url", ["https://", "http://[::1", "https://a b/c", "\x00\x01", "x" * 10_000, "https://@@"]
)
def test_hostile_join_url_does_not_raise(url: str) -> None:
    assert isinstance(dedupe_key(None, url, "acc1", "e1"), str)


def test_series_key_cases() -> None:
    assert series_key("uid-1", "s1") == series_key("uid-1", "s2")
    assert series_key("uid-1", None) is not None
    assert series_key(None, "s1") is not None
    assert series_key(None, "s1") == series_key("", "s1") == series_key("  ", "s1")
    assert series_key(None, "s1") != series_key(None, "s2")
    assert series_key("uid-1", None) != series_key("uid-2", None)
    assert series_key(None, None) is None
    assert series_key("", "  ") is None


def test_blank_values_are_absent() -> None:
    assert dedupe_key("  ", URL, "a", "e") == dedupe_key(None, URL, "b", "f")
    assert dedupe_key(None, "  ", "a", "e") == "src:a:e"
    assert dedupe_key("uid-1", None, "a", "e") == "uid-1|"
