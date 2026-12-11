import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "release_notes.py"

_spec = importlib.util.spec_from_file_location("release_notes", SCRIPT)
assert _spec is not None and _spec.loader is not None
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
release_notes = _mod.release_notes

CHANGELOG = """# Changelog

## 0.2.0

- Newer thing.

### Fixed

- A fix.

## 0.1.01

- Wrong one.

## 0.1.0

- First thing.
- Second thing.

## 0.0.9

- Older thing.
"""


def test_returns_only_that_versions_section() -> None:
    assert release_notes(CHANGELOG, "0.1.0") == "- First thing.\n- Second thing."


def test_keeps_subheadings_of_the_section() -> None:
    assert release_notes(CHANGELOG, "0.2.0") == "- Newer thing.\n\n### Fixed\n\n- A fix."


def test_version_is_not_a_prefix_match() -> None:
    assert "Wrong one" in release_notes(CHANGELOG, "0.1.01")
    with pytest.raises(ValueError):
        release_notes("## 0.1.01\n\n- x\n", "0.1.0")
    with pytest.raises(ValueError):
        release_notes("## 0.1.0-rc1\n\n- x\n", "0.1.0")
    with pytest.raises(ValueError):
        release_notes("## 10.1.0\n\n- x\n", "0.1.0")


def test_missing_section_raises() -> None:
    with pytest.raises(ValueError, match=r"0\.3\.0"):
        release_notes(CHANGELOG, "0.3.0")


def test_empty_section_raises() -> None:
    with pytest.raises(ValueError, match="empty"):
        release_notes("## 0.1.0\n\n\n## 0.0.9\n\n- x\n", "0.1.0")


def test_bracketed_and_dated_headings_match() -> None:
    text = "## [0.1.0] - 2026-12-11\n\n- Dated.\n\n## [0.0.9]\n\n- Old.\n"
    assert release_notes(text, "0.1.0") == "- Dated."
    assert release_notes(text, "0.0.9") == "- Old."
    assert release_notes("## 0.1.0 - 2026-12-11\n- x\n", "0.1.0") == "- x"


def test_crlf_changelog() -> None:
    text = CHANGELOG.replace("\n", "\r\n")
    assert release_notes(text, "0.1.0") == "- First thing.\n- Second thing."


def test_version_is_literal_not_a_pattern() -> None:
    with pytest.raises(ValueError):
        release_notes("## 0x1x0\n\n- x\n", "0.1.0")


def test_cli_prints_the_section(tmp_path: Path) -> None:
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(CHANGELOG, encoding="utf-8")
    ok = subprocess.run(
        [sys.executable, str(SCRIPT), "0.1.0", "--file", str(changelog)],
        capture_output=True,
        text=True,
    )
    assert ok.returncode == 0
    assert ok.stdout == "- First thing.\n- Second thing.\n"
    bad = subprocess.run(
        [sys.executable, str(SCRIPT), "9.9.9", "--file", str(changelog)],
        capture_output=True,
        text=True,
    )
    assert bad.returncode == 1
    assert bad.stdout == ""
    assert "9.9.9" in bad.stderr


def test_repository_changelog_has_the_current_version() -> None:
    import json

    conf = json.loads((ROOT / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert release_notes(text, conf["version"])
