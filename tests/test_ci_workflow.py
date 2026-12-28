"""CI tests and bundles natively on all four targets."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CI = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
SYSTEMS = ["ubuntu-latest", "windows-latest", "ubuntu-24.04-arm", "windows-11-arm"]


def job(name: str) -> str:
    """The text of one job, without its comments."""
    body = CI.split(f"\n  {name}:\n", 1)[1]
    body = re.split(r"\n  [\w-]+:\n", body, maxsplit=1)[0]
    return "\n".join(line for line in body.splitlines() if not line.lstrip().startswith("#"))


def matrix(name: str) -> dict[str, dict[str, str]]:
    """The entries of a job's matrix by system. Each is one `- { key: value, ... }` line."""
    entries: dict[str, dict[str, str]] = {}
    for line in re.findall(r"^ +- \{ (os: .*) \}$", job(name), re.MULTILINE):
        entry = dict(part.split(": ", 1) for part in re.split(r", (?=\w+: )", line))
        entries[entry["os"]] = {key: value.strip('"') for key, value in entry.items()}
    return entries


def test_every_test_job_runs_on_all_four_systems() -> None:
    for name in ("python", "ui", "shell"):
        assert list(matrix(name)) == SYSTEMS, name
        for system, entry in matrix(name).items():
            assert entry["arch"] == ("aarch64" if system.endswith("-arm") else "x86_64")
        # The names that branch protection may ask for.
        assert f"name: {name} (${{{{ matrix.os }}}})" in job(name)


def test_python_is_named_with_its_architecture_and_checked() -> None:
    version = (ROOT / ".python-version").read_text(encoding="utf-8").strip()
    for name in ("python", "bundle"):
        for system, entry in matrix(name).items():
            libc = "windows-{}-none" if system.startswith("windows") else "linux-{}-gnu"
            assert entry["python"] == f"cpython-{version}-{libc.format(entry['arch'])}"
        assert "--python ${{ matrix.python }}" in job(name)
    # Not the launcher in .venv, whose architecture says nothing about the interpreter's.
    assert "sys._base_executable" in job("python")
    assert "check_arch.py --expect ${{ matrix.arch }}" in job("python")


def test_the_other_tools_are_checked_too() -> None:
    assert "process.arch" in job("ui")
    assert 'grep "^host: ${{ matrix.arch }}-"' in job("shell")
    for name in ("shell", "bundle"):
        assert "- if: matrix.os == 'windows-11-arm'\n        run: clang --version" in job(name)


def test_api_types_are_checked_on_one_system() -> None:
    assert "if: matrix.os == 'ubuntu-latest'" in job("ui")
    assert "runner.os == 'Linux'" not in job("ui")


def test_all_four_targets_are_bundled_and_checked() -> None:
    entries = matrix("bundle")
    assert {system: entry["installers"] for system, entry in entries.items()} == {
        "windows-latest": "nsis msi",
        "windows-11-arm": "nsis",
        "ubuntu-22.04": "deb appimage",
        "ubuntu-22.04-arm": "deb appimage",
    }
    for entry in entries.values():
        assert entry["bundles"].split(",") == entry["installers"].split()
    text = job("bundle")
    build, check, upload = (
        text.index(step)
        for step in (
            "pnpm tauri build",
            "./.github/actions/check-bundle",
            "actions/upload-artifact",
        )
    )
    assert build < check < upload


def test_only_the_arm64_installer_has_the_guard() -> None:
    entries = matrix("bundle")
    guarded = [system for system, entry in entries.items() if "config" in entry]
    assert guarded == ["windows-11-arm"]
    assert entries["windows-11-arm"]["config"] == "--config src-tauri/tauri.arm64.conf.json"
    assert "${{ matrix.config }}" in job("bundle")


def test_the_arm64_installer_is_tried_on_x64() -> None:
    text = job("arm64-installer-refused")
    assert "runs-on: windows-latest" in text and "needs: bundle" in text
    assert "name: bundle-windows-latest" in text and "name: bundle-windows-11-arm" in text
    # The message is the only thing that tells the user what to do instead.
    message = "This installer is for ARM64 computers. Download the x64 installer instead."
    guard = (ROOT / "src-tauri" / "nsis" / "arm64-only.nsh").read_text(encoding="utf-8")
    assert message in text and message in guard
