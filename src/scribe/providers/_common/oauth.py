"""OAuth helpers shared by vendors: PKCE (S256), the ``state`` value and authorize URLs.

Pure functions: no network, no logging. Verifiers, challenges and state values are secrets
or secret-adjacent and must never be logged.
"""

import base64
import hashlib
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_VERIFIER_BYTES = 48  # token_urlsafe(48) is 64 characters; RFC 7636 allows 43-128.
_STATE_BYTES = 32  # token_urlsafe(32) is 43 characters.


@dataclass(frozen=True)
class Pkce:
    verifier: str = field(repr=False)
    challenge: str


def new_pkce() -> Pkce:
    """A fresh PKCE pair; the challenge is base64url(sha256(verifier)) without padding."""
    verifier = secrets.token_urlsafe(_VERIFIER_BYTES)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return Pkce(verifier=verifier, challenge=challenge)


def new_state() -> str:
    """An unguessable ``state`` value (at least 32 characters)."""
    return secrets.token_urlsafe(_STATE_BYTES)


def build_authorize_url(base: str, params: Mapping[str, str]) -> str:
    """``base`` plus ``params``, percent-encoded; a query already on ``base`` is kept."""
    parts = urlsplit(base)
    existing = parse_qsl(parts.query, keep_blank_values=True)
    query = urlencode([*existing, *params.items()])
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))
