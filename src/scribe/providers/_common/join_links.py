"""Find a meeting's join link and platform in calendar event fields.

Pure functions: no network, no logging. Only ``https`` links are ever returned.
"""

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from scribe.core.calendar_types import Platform

# Host suffix -> platform. A host matches when it equals the suffix or ends with ".<suffix>".
_PLATFORM_HOSTS: tuple[tuple[str, Platform], ...] = (
    ("teams.microsoft.com", Platform.TEAMS),
    ("teams.live.com", Platform.TEAMS),
    ("meet.google.com", Platform.MEET),
    ("zoom.us", Platform.ZOOM),
    ("webex.com", Platform.WEBEX),
)

# Other known meeting hosts (kept short on purpose). A host matches when it equals one or is a
# subdomain of one; there is no host-name pattern, since free text (anyone can send an invite)
# would then name its own host. A self-hosted service is found only in structured data.
_OTHER_HOSTS: tuple[str, ...] = (
    "whereby.com",
    "gotomeeting.com",
    "bluejeans.com",
    "chime.aws",
    "around.co",
    "meet.jit.si",
)

_URL_RE = re.compile(r"""https?://[^\s"'<>)\]}]+""", re.IGNORECASE)
_UNSAFE_CHARS_RE = re.compile(r"[\x00-\x20\x7f\\]")
_NETLOC_RE = re.compile(r"[A-Za-z0-9.-]+(:[0-9]{1,5})?")
_TRAILING = ".,;:!?"


@dataclass(frozen=True)
class JoinInfo:
    platform: Platform
    url: str | None


def _host_matches(host: str, suffix: str) -> bool:
    return host == suffix or host.endswith("." + suffix)


def _safe_https(url: str) -> tuple[str, str] | None:
    """Validate an https URL; return ``(url with lower-cased scheme, lower-cased host)``.

    Rejects anything a browser might read differently from ``urlsplit``: backslashes, control
    characters, whitespace, userinfo (``@``) and hosts that are not plain ASCII.
    """
    if _UNSAFE_CHARS_RE.search(url):
        return None
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme.lower() != "https" or not host:
        return None
    if _NETLOC_RE.fullmatch(parts.netloc) is None:
        return None
    return "https" + url[len("https") :], host.lower()


def _https_host(url: str) -> str | None:
    """The lower-cased host of a safe https URL, or None."""
    safe = _safe_https(url)
    return safe[1] if safe else None


def _platform_of(host: str) -> Platform | None:
    for suffix, platform in _PLATFORM_HOSTS:
        if _host_matches(host, suffix):
            return platform
    return None


def _is_other(host: str) -> bool:
    return any(_host_matches(host, h) for h in _OTHER_HOSTS)


def _urls_in(text: str | None) -> list[str]:
    if not text:
        return []
    found = (m.group(0).rstrip(_TRAILING) for m in _URL_RE.finditer(text))
    return [safe[0] for u in found if (safe := _safe_https(u)) is not None]


def _pick(urls: list[str], *, accept_unrecognised: bool) -> JoinInfo | None:
    for url in urls:
        host = _https_host(url)
        if host is not None and (platform := _platform_of(host)) is not None:
            return JoinInfo(platform, url)
    for url in urls:
        host = _https_host(url)
        if host is not None and (accept_unrecognised or _is_other(host)):
            return JoinInfo(Platform.OTHER, url)
    return None


def extract_join(
    structured_url: str | None, location: str | None, description: str | None
) -> JoinInfo:
    """Pick the join link: structured data beats location beats description.

    The first source that yields a link wins. Within a source, a recognised platform link is
    preferred; otherwise an unrecognised https link counts as ``OTHER`` only in the structured
    field, or in free text when its host is on the short "other" list.
    """
    structured = _urls_in(structured_url)
    if (info := _pick(structured, accept_unrecognised=True)) is not None:
        return info
    for text in (location, description):
        if (info := _pick(_urls_in(text), accept_unrecognised=False)) is not None:
            return info
    return JoinInfo(Platform.NONE, None)


def join_key(url: str) -> str:
    """Normalised form of a join URL for dedupe only; never use it to open a link.

    Total: a malformed or unsafe URL yields its stripped, lower-cased text.
    """
    stripped = url.strip()
    safe = _safe_https(stripped)
    if safe is None:
        return stripped.lower()
    path = urlsplit(stripped).path.rstrip("/")
    return f"https://{safe[1]}{path}"
