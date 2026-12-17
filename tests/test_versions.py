"""The update check compares the feed with `scribe.__version__`, so every version must agree."""

import json
import tomllib
from pathlib import Path

import scribe

ROOT = Path(__file__).resolve().parents[1]


def test_the_core_the_package_and_the_app_have_one_version() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    tauri = json.loads((ROOT / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    assert scribe.__version__ == pyproject["project"]["version"] == tauri["version"]
