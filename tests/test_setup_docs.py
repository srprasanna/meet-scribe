"""README names exact versions and files, which change elsewhere."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")


def test_python_names_have_the_pinned_version() -> None:
    version = (ROOT / ".python-version").read_text(encoding="utf-8").strip()
    named = set(re.findall(r"cpython-([\d.]+)-(\w+-\w+-\w+)", README))
    assert {found for found, _ in named} == {version}
    assert {target for _, target in named} >= {"windows-aarch64-none", "linux-aarch64-gnu"}


def test_linux_checks_the_interpreter_and_not_the_kernel() -> None:
    linux = README.split("### Linux on ARM64", 1)[1].split("\n## ", 1)[0]
    assert "get_platform" not in linux
    assert "scripts/check_arch.py --expect aarch64" in linux


def test_pnpm_has_the_pinned_version() -> None:
    package = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    assert set(re.findall(r"pnpm@\d+\.\d+\.\d+", README)) == {package["packageManager"]}


def test_every_installer_is_in_the_table() -> None:
    # The endings that scripts/updater_manifest.py expects in a release.
    source = (ROOT / "scripts" / "updater_manifest.py").read_text(encoding="utf-8")
    endings = re.findall(r'^    \("(_[^"]+)", ', source, re.MULTILINE)
    assert len(endings) == 7
    rows = [line for line in README.splitlines() if line.startswith("|")]
    for ending in endings:
        assert [row for row in rows if f"`{ending}`" in row], ending


def test_the_arm64_build_command_uses_the_guard() -> None:
    assert "pnpm build --bundles nsis --config src-tauri/tauri.arm64.conf.json" in README
