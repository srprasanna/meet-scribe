"""Keeps secrets and meeting content out of log entries (design D15).

Registered secret values are removed in the forms another component is likely to print them in
(repr, JSON, URL encoding, up to two layers). Patterns catch keys nobody registered. Transcript
text cannot be recognised, so code that handles it wraps it in `private()`.
"""

import html
import json
import logging
import re
import threading
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote, quote_plus

REDACTED = "[redacted]"
MEETING_FILE = "<meeting file>"
MIN_SECRET_LENGTH = 4
# A multi-line secret (a PEM key) may be quoted a line at a time; short lines are not telling.
_MIN_LINE_LENGTH = 12

_PERCENT = re.compile(r"%[0-9A-F]{2}")

# Where a key prefix may start: not inside a word, but after an escaped newline or "%3D".
_START = r"(?:(?<![A-Za-z0-9])|(?<=\\[nrt])|(?<=%[0-9A-Fa-f]{2}))"
# What may sit between a name and its value: quotes (maybe escaped or bytes), ":" or "=".
_ASSIGN = r"""\\*["']?\s*[:=]\s*(?:b(?=\\*["']))?\\*["']?"""
_VALUE = r"""[^\s"'&,;\\{}()\[\]<>]"""

_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    # The "keep" group, when there is one, stays in the entry.
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        rf"(?P<keep>authorization{_ASSIGN}(?:(?:bearer|basic|token|apikey)\s+)?)"
        rf"(?!(?:bearer|basic|token|apikey)\b){_VALUE}+",
        r"(?P<keep>\bbearer\s+)[A-Za-z0-9._~+/=-]{8,}",
        r"(?P<keep>(?:api[_-]?key|token|secret|password|passwd)" + _ASSIGN + ")" + _VALUE + "{4,}",
        rf"(?P<keep>[?&]key=){_VALUE}+",
        # "*": vendors echo keys with the middle masked, leaving the ends readable.
        _START + r"(?:sk|rk)[-_][\w*-]{8,}",
        _START + r"(?:AIza[\w-]{20,}|ya29\.[\w.-]{8,}|gh[pousr]_\w{20,}|xox[abprs]-[\w-]{8,})",
        _START + r"eyJ[\w-]+\.[\w-]+\.[\w-]*",
    )
)


def _escapes(value: str) -> Iterator[str]:
    escaped = repr(value)[1:-1]
    yield escaped
    yield escaped.replace("'", "\\'")  # repr of a longer string holding both kinds of quote
    yield repr(value.encode("utf-8", "surrogatepass"))[2:-1]
    for ensure_ascii in (True, False):
        encoded = json.dumps(value, ensure_ascii=ensure_ascii)[1:-1]
        yield encoded
        yield encoded.replace("/", "\\/")
    for url in (
        quote(value, safe="", errors="surrogatepass"),
        quote(value, errors="surrogatepass"),
        quote_plus(value, errors="surrogatepass"),
    ):
        yield url
        yield _PERCENT.sub(lambda match: match[0].lower(), url)
    yield html.escape(value)


def _forms(value: str) -> set[str]:
    once = {value, *_escapes(value)}
    return once | {form for first in once for form in _escapes(first)}


def _longest_first(values: set[str]) -> list[str]:
    return sorted(values, key=len, reverse=True)


def _root_pattern(root: Path) -> str:
    """Matches `root` followed by a separator, however the separators are written."""
    separator = r"(?:[\\/]|%2[fF]|%5[cC])+"
    text = str(root)
    parts = [
        "(?:"
        + "|".join(map(re.escape, _longest_first(_forms(part.removesuffix("*")))))
        + ")"
        # A final "*" stands for the rest of a name that the app makes.
        + (r"[\w-]*" if part.endswith("*") else "")
        for part in re.split(r"[\\/]+", text)
        if part
    ]
    lead = separator if text.startswith(("/", "\\")) else ""
    return f"{lead}{separator.join(parts)}(?={separator})"


class Redactor:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        # Replaced, never changed in place: other threads read them while logging.
        self._secrets: tuple[str, ...] = ()
        self._private_root: re.Pattern[str] | None = None

    def add_secret(self, value: str) -> None:
        if value in self._secrets:  # the vault registers on every read
            return
        values = [value, value.strip()]
        values += [line for line in value.splitlines() if len(line) >= _MIN_LINE_LENGTH]
        forms = {form for item in values if len(item) >= MIN_SECRET_LENGTH for form in _forms(item)}
        with self._lock:
            # Longest first, so that no secret is cut up by a shorter one inside it.
            self._secrets = tuple(_longest_first(forms.union(self._secrets)))

    def set_private_root(self, *paths: Path) -> None:
        """The folders of meeting files: paths inside them are hidden at INFO and above.

        A name ending "*" stands for every folder whose name starts that way.
        """
        # A "*" cannot be resolved, so only what holds such a folder is.
        roots = {
            root
            for path in paths
            for root in (
                path,
                path.parent.resolve() / path.name if path.name.endswith("*") else path.resolve(),
            )
        }
        pattern = "|".join(_root_pattern(root) for root in roots)
        self._private_root = re.compile(pattern, re.IGNORECASE)

    def redact(self, text: str, level: int) -> str:
        for secret in self._secrets:
            text = text.replace(secret, REDACTED)
        for pattern in _PATTERNS:
            text = pattern.sub(lambda match: (match.groupdict().get("keep") or "") + REDACTED, text)
        if level >= logging.INFO:
            text = self._hide_paths(text)
        return text

    def _hide_paths(self, text: str) -> str:
        """A file name may hold spaces and quotes, so its end cannot be told from its characters.

        A quoted path ends at the last matching quote on the line, an unquoted one at the end
        of the line: too much may be hidden, never too little.
        """
        if self._private_root is None:
            return text
        kept: list[str] = []
        done = 0
        while match := self._private_root.search(text, done):
            start = match.start()
            line_end = text.find("\n", match.end())
            end = len(text) if line_end < 0 else line_end
            before = text[start - 1] if start else ""
            if before in ("'", '"'):
                closing = text.rfind(before, match.end(), end)
                # A letter after it makes it an apostrophe in the name, not the end of one.
                if closing >= 0 and not text[closing + 1 : closing + 2].isalnum():
                    # Leave the backslashes of an escaped closing quote with the quote.
                    end = len(text[:closing].rstrip("\\"))
            kept += [text[done:start], MEETING_FILE]
            done = end
        return "".join(kept) + text[done:]


REDACTOR = Redactor()


class RedactingFormatter(logging.Formatter):
    """Redacts the whole formatted entry: message, arguments, traceback and stack."""

    def __init__(self, fmt: str, redactor: Redactor) -> None:
        super().__init__(fmt)
        self._redactor = redactor

    def format(self, record: logging.LogRecord) -> str:
        return self._redactor.redact(super().format(record), record.levelno)


class _Private:
    """Stands in for a value without holding it, so nothing can print it."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "<private>"

    def __format__(self, format_spec: str) -> str:
        return format("<private>", format_spec)


def private(value: object) -> object:
    """Wrap transcript text and other meeting content before it goes into a log call."""
    return _Private()
