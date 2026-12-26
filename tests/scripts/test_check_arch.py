"""Finished files are checked from their headers, with made-up files and archives."""

import importlib.util
import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from tests.fakes.binaries import (
    ELF_ARM64,
    ELF_X64,
    PE_ARM64,
    PE_X64,
    PE_X86,
    elf,
    pe,
)

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("check_arch", ROOT / "scripts/check_arch.py")
assert _spec is not None and _spec.loader is not None
check_arch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_arch)


class FakeArchive:
    def __init__(self, files: Mapping[str, bytes]) -> None:
        self.toc = files

    def extract(self, name: str) -> bytes:
        return self.toc[name]


@pytest.fixture
def packed(monkeypatch: pytest.MonkeyPatch) -> dict[str, dict[str, bytes]]:
    """What is packed in each PyInstaller file, by the file's name. Other files are not one."""
    archives: dict[str, dict[str, bytes]] = {}

    def open_archive(path: Path) -> FakeArchive | None:
        return FakeArchive(archives[path.name]) if path.name in archives else None

    monkeypatch.setattr(check_arch, "open_archive", open_archive)
    return archives


def put(path: Path, data: bytes = b"") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def run(capsys: pytest.CaptureFixture[str], *args: object) -> tuple[int, str]:
    code = check_arch.main([str(a) for a in args])
    captured = capsys.readouterr()
    return code, captured.out + captured.err


def test_the_right_file_passes_and_a_wrong_one_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    good = put(tmp_path / "good.exe", pe(PE_ARM64))
    bad = put(tmp_path / "bad.exe", pe(PE_X64))
    assert run(capsys, "--expect", "aarch64", good) == (0, "1 file checked: aarch64\n")
    code, output = run(capsys, "--expect", "aarch64", good, bad)
    assert code == 1
    assert output == f"{bad}: found x86_64, expected aarch64\n"


@pytest.mark.parametrize("data", [b"text", None])
def test_a_named_file_that_is_not_a_program_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], data: bytes | None
) -> None:
    path = tmp_path / "file"
    if data is not None:
        put(path, data)
    code, output = run(capsys, "--expect", "x86_64", path)
    assert code == 1 and str(path) in output


def test_a_wrong_library_inside_a_packed_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], packed: dict[str, dict[str, bytes]]
) -> None:
    core = put(tmp_path / "scribe-core.exe", pe(PE_ARM64))
    packed[core.name] = {"python315.dll": pe(PE_ARM64), "main": b"code", "_ssl.pyd": pe(PE_X64)}
    assert run(capsys, "--expect", "aarch64", core)[0] == 0
    code, output = run(capsys, "--expect", "aarch64", "--packed", core)
    assert (code, output) == (1, f"{core}!_ssl.pyd: found x86_64, expected aarch64\n")
    del packed[core.name]["_ssl.pyd"]
    assert run(capsys, "--expect", "aarch64", "--packed", core) == (
        0,
        "2 files checked: aarch64\n",
    )


def test_a_named_file_must_be_packed_when_asked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], packed: dict[str, dict[str, bytes]]
) -> None:
    program = put(tmp_path / "program", elf(ELF_X64))
    code, output = run(capsys, "--expect", "x86_64", "--packed", program)
    assert code == 1 and "not a PyInstaller file" in output
    packed[program.name] = {"main": b"code"}
    code, output = run(capsys, "--expect", "x86_64", "--packed", program)
    assert code == 1 and "holds no program or library" in output


def test_a_folder(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], packed: dict[str, dict[str, bytes]]
) -> None:
    app = tmp_path / "app"
    put(app / "meet-scribe", elf(ELF_ARM64))
    put(app / "readme.txt", b"text")
    core = put(app / "bin" / "scribe-core", elf(ELF_ARM64))
    packed[core.name] = {"libssl.so.3": elf(ELF_ARM64)}
    assert run(capsys, "--expect", "aarch64", "--packed", "--tree", app)[0] == 0

    packed[core.name]["libssl.so.3"] = elf(ELF_X64)
    odd = put(app / "lib" / "no-extension", elf(ELF_X64))
    code, output = run(capsys, "--expect", "aarch64", "--packed", "--tree", app)
    assert code == 1
    assert sorted(output.splitlines()) == [
        f"{core}!libssl.so.3: found x86_64, expected aarch64",
        f"{odd}: found x86_64, expected aarch64",
    ]


def test_only_the_uninstaller_may_be_x86(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    put(tmp_path / "meet-scribe.exe", pe(PE_ARM64))
    put(tmp_path / "uninstall.exe", pe(PE_X86))
    assert run(capsys, "--expect", "aarch64", "--tree", tmp_path)[0] == 0
    put(tmp_path / "helper.exe", pe(PE_X86))
    code, output = run(capsys, "--expect", "aarch64", "--tree", tmp_path)
    assert code == 1 and "helper.exe: found x86, expected aarch64" in output


def test_symbolic_links_are_not_followed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    outside = put(tmp_path / "outside", elf(ELF_X64))
    app = tmp_path / "app"
    put(app / "program", elf(ELF_ARM64))
    try:
        (app / "link").symlink_to(outside)
    except OSError:
        pytest.skip("no symbolic links here")
    assert run(capsys, "--expect", "aarch64", "--tree", app)[0] == 0


@pytest.mark.parametrize("mode", ["--tree", "--installer-names"])
@pytest.mark.parametrize("content", ["missing", "empty", "text", "uninstaller"])
def test_nothing_to_check_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], mode: str, content: str
) -> None:
    folder = tmp_path / "folder"
    if content != "missing":
        folder.mkdir()
    if content == "text":
        put(folder / "readme.txt", b"text")
    if content == "uninstaller" and mode == "--tree":
        put(folder / "uninstall.exe", pe(PE_X86))
    code, output = run(capsys, "--expect", "x86_64", mode, folder)
    assert code == 1 and "nothing to check" in output


ARM_CORE = "scribe-core-aarch64-pc-windows-msvc.exe"
X64_CORE = "scribe-core-x86_64-pc-windows-msvc.exe"


def test_each_sidecar_matches_its_own_name(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    packed: dict[str, dict[str, bytes]],
) -> None:
    folder = tmp_path / "src-tauri" / "binaries"
    monkeypatch.setattr(check_arch, "SIDECARS", folder)
    assert run(capsys, "--sidecar")[0] == 1
    folder.mkdir(parents=True)
    assert run(capsys, "--sidecar")[0] == 1

    put(folder / ARM_CORE, pe(PE_ARM64))
    put(folder / X64_CORE, pe(PE_X64))
    packed[ARM_CORE] = {"a.dll": pe(PE_ARM64)}
    packed[X64_CORE] = {"a.dll": pe(PE_X64)}
    assert run(capsys, "--sidecar")[0] == 0

    packed[ARM_CORE]["a.dll"] = pe(PE_X64)
    code, output = run(capsys, "--sidecar")
    assert code == 1 and f"{ARM_CORE}!a.dll: found x86_64, expected aarch64" in output

    put(folder / ARM_CORE, pe(PE_X64))
    code, output = run(capsys, "--sidecar")
    assert code == 1 and f"{ARM_CORE}: found x86_64, expected aarch64" in output


@pytest.mark.parametrize(
    ("name", "arch"),
    [
        ("Meet Scribe_0.1.0_x64-setup.exe", "x86_64"),
        ("Meet Scribe_0.1.0_x64_en-US.msi", "x86_64"),
        ("Meet Scribe_0.1.0_amd64.deb", "x86_64"),
        ("Meet Scribe_0.1.0_amd64.AppImage", "x86_64"),
        ("Meet Scribe_0.1.0_arm64-setup.exe", "aarch64"),
        ("Meet Scribe_0.1.0_arm64.deb", "aarch64"),
        ("Meet Scribe_0.1.0_aarch64.AppImage", "aarch64"),
    ],
)
def test_an_installer_name_states_its_architecture(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str, arch: str
) -> None:
    put(tmp_path / "bundle" / "kind" / name)
    put(tmp_path / "bundle" / "kind" / f"{name}.sig")
    bundle = tmp_path / "bundle"
    other = {"x86_64": "aarch64", "aarch64": "x86_64"}[arch]
    assert run(capsys, "--expect", arch, "--installer-names", bundle)[0] == 0
    code, output = run(capsys, "--expect", other, "--installer-names", bundle)
    assert code == 1 and name in output


@pytest.mark.parametrize(
    "name", ["Meet Scribe_0.1.0-setup.exe", "Meet Scribe_0.1.0_x64.deb", "x64.msi"]
)
def test_an_installer_name_without_its_architecture_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    put(tmp_path / name)
    code, output = run(capsys, "--expect", "x86_64", "--installer-names", tmp_path)
    assert code == 1 and name in output


def test_the_tools_that_tauri_downloads_are_not_installers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tools = tmp_path / "appimage" / "tools"
    put(tools / "linuxdeploy-plugin-appimage.AppImage")
    code, output = run(capsys, "--expect", "x86_64", "--installer-names", tmp_path)
    assert code == 1 and "nothing to check" in output
    put(tmp_path / "appimage" / "Meet Scribe_0.1.0_amd64.AppImage")
    assert run(capsys, "--expect", "x86_64", "--installer-names", tmp_path)[0] == 0


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["file"],
        ["--expect", "x86_64"],
        ["--expect", "arm64", "file"],
        ["--sidecar", "--expect", "x86_64"],
        ["--expect", "x86_64", "--tree", "a", "file"],
    ],
)
def test_a_wrong_command_line_never_passes(args: list[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        check_arch.main(args)
    assert stopped.value.code == 2


def test_pnpm_build_checks_the_sidecar_before_bundling() -> None:
    scripts = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))["scripts"]
    build = scripts["build"].split(" && ")
    assert build[0] == "pnpm build:sidecar"
    assert build[1] == "uv run --group build python scripts/check_arch.py --sidecar"
    # Last, so that arguments given to `pnpm build` reach it.
    assert build[2:] == ["tauri build --config src-tauri/tauri.bundle.conf.json"]
