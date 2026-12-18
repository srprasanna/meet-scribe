"""Opens an https URL in the default browser: `os.startfile` on Windows, `xdg-open` on Linux.

URLs come from calendar events and sign-in flows, so they are checked before anything runs and
are never logged or put in an exception message. The checks are local: `scribe.system` must not
import `scribe.providers`.
"""

import os
import re
import subprocess
import sys
import unicodedata
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

TIMEOUT = 10  # seconds
_STARTFILE: Callable[[str], object] | None = getattr(os, "startfile", None)

# Control characters, whitespace (raw spaces are rejected, not split), DEL and backslashes.
_UNSAFE_RE = re.compile(r"[\x00-\x20\x7f-\x9f\\]")
# Invisible or look-alike characters: control, format (bidi, zero-width, BOM), separators.
_UNSAFE_CATEGORIES = frozenset({"Cc", "Cf", "Zs", "Zl", "Zp"})
_NETLOC_RE = re.compile(r"[A-Za-z0-9.-]+(:[0-9]{1,5})?")
_MAX_LENGTH = 8192
_REFUSED = "Only https URLs can be opened"


def _unsafe(url: str) -> bool:
    if len(url) > _MAX_LENGTH or _UNSAFE_RE.search(url):
        return True
    return any(ch.isspace() or unicodedata.category(ch) in _UNSAFE_CATEGORIES for ch in url)


def checked_url(url: str) -> str:
    """The URL with a lower-cased scheme, or `ValueError` (without the URL in the message)."""
    if not isinstance(url, str) or _unsafe(url):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise ValueError(_REFUSED)
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise ValueError(_REFUSED) from None
    if parts.scheme.lower() != "https" or not host or _NETLOC_RE.fullmatch(parts.netloc) is None:
        raise ValueError(_REFUSED)
    if port is not None and not 1 <= port <= 65535:
        raise ValueError(_REFUSED)
    if host.startswith("-") or any(not label for label in host.split(".")):
        raise ValueError(_REFUSED)
    return "https" + url[len("https") :]


class SystemUrlOpener:
    def __init__(
        self,
        platform: str = sys.platform,
        run: Callable[..., Any] = subprocess.run,
        startfile: Callable[[str], object] | None = _STARTFILE,
        env: Mapping[str, str] = os.environ,
    ) -> None:
        self._platform = platform
        self._run = run
        self._startfile = startfile
        self._env = env

    def open(self, url: str) -> None:
        url = checked_url(url)
        if self._platform == "win32":
            if self._startfile is None:
                raise OSError("Opening links is not available")
            try:
                self._startfile(url)
            except OSError:
                raise OSError("The browser did not open") from None
            return
        if not self._platform.startswith("linux"):
            raise OSError("Opening links is not available")
        # Never a shell, and the URL is the only argument. Nothing is captured or logged.
        try:
            self._run(
                ["xdg-open", url],
                env=self._desktop_env(),
                check=True,
                timeout=TIMEOUT,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except subprocess.SubprocessError, OSError:
            raise OSError("The browser did not open") from None

    def _desktop_env(self) -> dict[str, str]:
        """Undoes the frozen core's library path, which would break the desktop's programs."""
        env = dict(self._env)
        original = env.pop("LD_LIBRARY_PATH_ORIG", None)
        env.pop("LD_LIBRARY_PATH", None)
        if original:  # an empty one would be a path to the current folder
            env["LD_LIBRARY_PATH"] = original
        return env
