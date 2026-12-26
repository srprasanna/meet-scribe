"""The guard that keeps the ARM64 installer off other computers is in that installer only."""

import json
from pathlib import Path

TAURI = Path(__file__).resolve().parents[2] / "src-tauri"


def test_only_the_arm64_config_adds_the_guard() -> None:
    config = json.loads((TAURI / "tauri.arm64.conf.json").read_text(encoding="utf-8"))
    hooks = config["bundle"]["windows"]["nsis"]["installerHooks"]
    assert hooks == "nsis/arm64-only.nsh"
    assert (TAURI / hooks).is_file()
    others = [
        path.name
        for path in TAURI.glob("tauri*.conf.json")
        if path.name != "tauri.arm64.conf.json"
        and "installerHooks" in path.read_text(encoding="utf-8")
    ]
    assert others == []


def test_the_guard_covers_windows_and_silent_installs() -> None:
    lines = (TAURI / "nsis" / "arm64-only.nsh").read_text(encoding="utf-8").splitlines()
    code = [line for line in lines if not line.lstrip().startswith(";")]
    text = "\n".join(code)
    # Before any page, and as the first section: later is after the template has made changes.
    assert "!define MUI_CUSTOMFUNCTION_GUIINIT Arm64OnlyGuiInit" in text
    assert 'Section "-Arm64Only"' in text
    assert text.count("${IfNot} ${IsNativeARM64}") == 2
    # Not declared yet where the template includes this file, so it would always be empty.
    assert "$PassiveMode" not in text
