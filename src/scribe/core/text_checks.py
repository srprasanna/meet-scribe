"""Checks on text a user typed or a vendor sent, shared by the places that bound or store it."""

import re
import unicodedata

__all__ = ["has_hidden_characters", "without_lone_surrogates"]

_SURROGATE_RE = re.compile("[\ud800-\udfff]")

# Controls (newlines included), format characters (bidi overrides, zero-width), line and
# paragraph separators, and code points with no character: never part of a value the user types
# where it is later shown or compared.
_HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cn", "Co", "Cs", "Zl", "Zp"})


def has_hidden_characters(text: str) -> bool:
    """Whether `text` holds a character that is invisible, reorders text, or is a control."""
    return any(unicodedata.category(char) in _HIDDEN_CATEGORIES for char in text)


def without_lone_surrogates(text: str) -> str:
    """`text` with every lone surrogate (a code point that UTF-8 cannot encode, so SQLite and
    the OS notification services refuse it) replaced by U+FFFD; anything else is kept as is."""
    return _SURROGATE_RE.sub("\ufffd", text)
