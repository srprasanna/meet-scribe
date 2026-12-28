"""The feed is made from a release's files, and never without one of the four platforms."""

import importlib.util
import itertools
import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from tests.jobs.test_update_check import Recorder, ctx, kind, serving

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "updater_manifest", ROOT / "scripts/updater_manifest.py"
)
assert _spec is not None and _spec.loader is not None
updater_manifest = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = updater_manifest  # dataclasses look their module up there
_spec.loader.exec_module(updater_manifest)

REPO = "srprasanna/meet-scribe"
FOUR_PLATFORMS = ["windows-x86_64", "windows-aarch64", "linux-x86_64", "linux-aarch64"]
# The x64 names and ids are those of the v0.1.0 draft that tauri-action made on 2026-12-14.
FILES = {
    "windows-x86_64": {
        "Meet.Scribe_0.1.0_x64-setup.exe": 881966597,
        "Meet.Scribe_0.1.0_x64_en-US.msi": 881966358,
    },
    "windows-aarch64": {"Meet.Scribe_0.1.0_arm64-setup.exe": 3},
    "linux-x86_64": {
        "Meet.Scribe_0.1.0_amd64.AppImage": 881967143,
        "Meet.Scribe_0.1.0_amd64.deb": 881966968,
    },
    "linux-aarch64": {
        "Meet.Scribe_0.1.0_aarch64.AppImage": 4,
        "Meet.Scribe_0.1.0_arm64.deb": 5,
    },
}
SIGNATURES = {name: f"signature of {name}\n" for files in FILES.values() for name in files}


def release(platforms: Sequence[str] = FOUR_PLATFORMS) -> list[tuple[str, int]]:
    """The files of a release with their signatures, one platform after another."""
    files: list[tuple[str, int]] = []
    for platform in platforms:
        for name, number in FILES[platform].items():
            files += [(name, number), (f"{name}.sig", number + 1_000_000_000)]
    return files


def build(files: list[tuple[str, int]], signatures: dict[str, str] = SIGNATURES) -> dict[str, Any]:
    return updater_manifest.build_manifest(
        [updater_manifest.ReleaseFile(name, number) for name, number in files],
        signatures,
        repo=REPO,
        version="0.1.0",
        notes="Notes",
        pub_date="2026-12-14T22:03:07.010Z",
    )


def entry(name: str, number: int) -> dict[str, str]:
    url = f"https://api.github.com/repos/{REPO}/releases/assets/{number}"
    return {"signature": SIGNATURES[name], "url": url}


def test_x64_entries_are_what_tauri_action_writes() -> None:
    manifest = build(release())
    assert list(manifest) == ["version", "notes", "pub_date", "platforms"]
    assert manifest["version"] == "0.1.0" and manifest["notes"] == "Notes"
    setup = entry("Meet.Scribe_0.1.0_x64-setup.exe", 881966597)
    appimage = entry("Meet.Scribe_0.1.0_amd64.AppImage", 881967143)
    x64 = {key: value for key, value in manifest["platforms"].items() if "x86_64" in key}
    assert x64 == {
        "windows-x86_64": setup,
        "windows-x86_64-nsis": setup,
        "windows-x86_64-msi": entry("Meet.Scribe_0.1.0_x64_en-US.msi", 881966358),
        "linux-x86_64": appimage,
        "linux-x86_64-appimage": appimage,
        "linux-x86_64-deb": entry("Meet.Scribe_0.1.0_amd64.deb", 881966968),
    }


def test_arm64_entries() -> None:
    platforms = build(release())["platforms"]
    setup = entry("Meet.Scribe_0.1.0_arm64-setup.exe", 3)
    appimage = entry("Meet.Scribe_0.1.0_aarch64.AppImage", 4)
    assert {key: value for key, value in platforms.items() if "aarch64" in key} == {
        "windows-aarch64": setup,
        "windows-aarch64-nsis": setup,
        "linux-aarch64": appimage,
        "linux-aarch64-appimage": appimage,
        "linux-aarch64-deb": entry("Meet.Scribe_0.1.0_arm64.deb", 5),
    }


def test_the_order_of_the_files_does_not_matter() -> None:
    expected = json.dumps(build(release()))
    for order in itertools.permutations(FOUR_PLATFORMS):
        assert json.dumps(build(release(order))) == expected


@pytest.mark.parametrize("platform", FOUR_PLATFORMS)
def test_a_missing_platform_is_named(platform: str) -> None:
    others = [p for p in FOUR_PLATFORMS if p != platform]
    with pytest.raises(updater_manifest.ManifestError, match=platform):
        build(release(others))


@pytest.mark.parametrize("name", list(SIGNATURES))
def test_a_missing_signature_names_the_file_and_the_platform(name: str) -> None:
    (platform,) = [p for p, files in FILES.items() if name in files]
    without = {key: value for key, value in SIGNATURES.items() if key != name}
    for signatures in (without, {**SIGNATURES, name: " \n"}):
        with pytest.raises(updater_manifest.ManifestError) as raised:
            build(release(), signatures)
        assert name in str(raised.value) and platform in str(raised.value)


@pytest.mark.parametrize(
    "name", ["Meet.Scribe_0.0.9_x64-setup.exe", "Meet.Scribe_0.1.0.zip", "Meet.Scribe_x64.msi"]
)
def test_an_unexpected_file_is_named(name: str) -> None:
    with pytest.raises(updater_manifest.ManifestError, match=re.escape(name)):
        build([*release(), (name, 9)], {**SIGNATURES, name: "signature"})


@pytest.mark.parametrize("name", list(SIGNATURES))
def test_every_installer_is_required(name: str) -> None:
    # Without its own entry, an installed deb would be offered the AppImage.
    files = [file for file in release() if not file[0].startswith(name)]
    with pytest.raises(updater_manifest.ManifestError, match="No update file for"):
        build(files)


def test_two_files_for_one_entry_fail() -> None:
    name = "Meet-Scribe_0.1.0_x64-setup.exe"
    with pytest.raises(updater_manifest.ManifestError, match=re.escape(name)):
        build([*release(), (name, 9)], {**SIGNATURES, name: "signature"})


def test_an_earlier_feed_is_skipped() -> None:
    assert build([*release(), ("latest.json", 9)]) == build(release())


@pytest.mark.parametrize("platform", FOUR_PLATFORMS)
def test_the_update_check_accepts_the_feed(platform: str) -> None:
    recorder = Recorder()
    body = json.dumps(build(release())).encode()
    check = kind(recorder, serving(body), version="0.0.9", platform=platform)
    assert check.execute(ctx()).kind == "succeeded"
    ((ok, available),) = recorder.results
    assert ok and available is not None and available.version == "0.1.0"


def command(tmp_path: Path) -> tuple[list[str], Path]:
    signatures = tmp_path / "signatures"
    signatures.mkdir()
    for name, signature in SIGNATURES.items():
        (signatures / f"{name}.sig").write_bytes(signature.encode())
    assets = [{"name": name, "id": number, "size": 1} for name, number in release()]
    (tmp_path / "assets.json").write_text(json.dumps(assets), encoding="utf-8")
    (tmp_path / "notes.md").write_text("Notes with an é\n", encoding="utf-8")
    out = tmp_path / "latest.json"
    options = {
        "--assets": tmp_path / "assets.json",
        "--signatures": signatures,
        "--repo": REPO,
        "--version": "0.1.0",
        "--notes": tmp_path / "notes.md",
        "--out": out,
    }
    return [str(part) for option in options.items() for part in option], out


def test_the_command_writes_the_feed(tmp_path: Path) -> None:
    args, out = command(tmp_path)
    assert updater_manifest.main(args) == 0
    manifest = json.loads(out.read_text(encoding="utf-8"))
    assert manifest["platforms"] == build(release())["platforms"]  # signatures byte for byte
    assert manifest["notes"] == "Notes with an é"
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", manifest["pub_date"])


def test_the_command_writes_nothing_when_a_signature_is_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args, out = command(tmp_path)
    (tmp_path / "signatures" / "Meet.Scribe_0.1.0_arm64-setup.exe.sig").unlink()
    assert updater_manifest.main(args) == 1
    assert not out.exists()
    assert "windows-aarch64" in capsys.readouterr().err
