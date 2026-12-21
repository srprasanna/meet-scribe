import base64
import hashlib
from urllib.parse import parse_qs, urlsplit

from scribe.providers._common.oauth import build_authorize_url, new_pkce, new_state


def test_pkce_challenge_is_s256_of_verifier() -> None:
    pkce = new_pkce()
    digest = hashlib.sha256(pkce.verifier.encode("ascii")).digest()
    expected = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    assert pkce.challenge == expected
    assert "=" not in pkce.challenge
    assert 43 <= len(pkce.verifier) <= 128


def test_pkce_is_random() -> None:
    assert new_pkce().verifier != new_pkce().verifier


def test_state_is_long_and_random() -> None:
    a, b = new_state(), new_state()
    assert a != b
    assert len(a) >= 32


def test_authorize_url_encodes_params() -> None:
    url = build_authorize_url(
        "https://example.test/authorize", {"scope": "a b/c", "redirect_uri": "http://127.0.0.1:1/"}
    )
    parts = urlsplit(url)
    assert parts.scheme == "https"
    assert " " not in url
    query = parse_qs(parts.query)
    assert query["scope"] == ["a b/c"]
    assert query["redirect_uri"] == ["http://127.0.0.1:1/"]


def test_authorize_url_keeps_existing_query() -> None:
    url = build_authorize_url("https://example.test/a?x=1", {"y": "2"})
    assert parse_qs(urlsplit(url).query) == {"x": ["1"], "y": ["2"]}
