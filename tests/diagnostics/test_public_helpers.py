"""The helpers shared across modules are public, so no module reaches for a private name."""

from pathlib import Path

from scribe.logs.redact import forms, longest_first
from scribe.storage.backup import create_partial


def test_forms_and_longest_first() -> None:
    assert longest_first({"ab", "abcd", "abc"})[0] == "abcd"
    assert "abc" in forms("abc")


def test_create_partial_makes_a_new_file(tmp_path: Path) -> None:
    partial, out = create_partial(tmp_path / "x.zip")
    out.close()
    assert partial.exists()
