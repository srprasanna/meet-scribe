"""Checks on text a user typed, shared by the places that bound it."""

import unicodedata

__all__ = ["has_hidden_characters"]

# Controls (newlines included), format characters (bidi overrides, zero-width), line and
# paragraph separators, and code points with no character: never part of a value the user types
# where it is later shown or compared.
_HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cn", "Co", "Cs", "Zl", "Zp"})


def has_hidden_characters(text: str) -> bool:
    """Whether `text` holds a character that is invisible, reorders text, or is a control."""
    return any(unicodedata.category(char) in _HIDDEN_CATEGORIES for char in text)
