"""What a file, the app and the computer are built for, from made-up headers."""

import io
import platform
import sys
import sysconfig
from pathlib import Path

import pytest

from scribe.system.architecture import (
    UNKNOWN,
    app_architecture,
    computer_architecture,
    display_name,
    file_architecture,
    read_architecture,
)
from tests.fakes.binaries import (
    ELF_ARM64,
    ELF_X64,
    ELF_X86,
    PE_ARM64,
    PE_X64,
    PE_X86,
    elf,
    pe,
)


def on(
    monkeypatch: pytest.MonkeyPatch, system: str, machine: str, python: str = "", exe: str = ""
) -> None:
    monkeypatch.setattr(platform, "system", lambda: system)
    monkeypatch.setattr(platform, "machine", lambda: machine)
    monkeypatch.setattr(sysconfig, "get_platform", lambda: python)
    monkeypatch.setattr(sys, "executable", exe)


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (pe(PE_X64), "x86_64"),
        (pe(PE_ARM64), "aarch64"),
        (pe(PE_X86), "x86"),
        (elf(ELF_X64), "x86_64"),
        (elf(ELF_ARM64), "aarch64"),
        (elf(ELF_X86), "x86"),
        (pe(0x01C4), "machine-0x01c4"),
        (b"", None),
        (b"MZ", None),
        (pe(PE_X64)[:0x84], None),
        (b"#!/bin/sh\n", None),
        (elf(ELF_X64)[:19], None),
    ],
)
def test_reads_the_header(data: bytes, expected: str | None) -> None:
    assert read_architecture(io.BytesIO(data)) == expected


def test_a_big_endian_header_is_read_in_its_own_order() -> None:
    data = b"\x7fELF" + bytes([2, 2, 1]) + bytes(9) + b"\0\x03" + b"\0\xb7"
    assert read_architecture(io.BytesIO(data)) == "aarch64"


def test_reads_a_file(tmp_path: Path) -> None:
    program = tmp_path / "program"
    program.write_bytes(pe(PE_ARM64))
    assert file_architecture(program) == "aarch64"
    with pytest.raises(OSError):
        file_architecture(tmp_path / "missing")


def test_x64_python_on_a_windows_arm64_computer(monkeypatch: pytest.MonkeyPatch) -> None:
    on(monkeypatch, "Windows", "ARM64", python="win-amd64")
    assert app_architecture() == "x86_64"
    assert computer_architecture() == "aarch64"


def test_arm64_python_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    on(monkeypatch, "Windows", "ARM64", python="win-arm64")
    assert app_architecture() == "aarch64"


def test_an_unsupported_windows_python_passes_through(monkeypatch: pytest.MonkeyPatch) -> None:
    on(monkeypatch, "Windows", "AMD64", python="Win32")
    assert app_architecture() == "win32"


def test_on_linux_the_interpreters_header_wins(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    python = tmp_path / "python"
    python.write_bytes(elf(ELF_ARM64))
    monkeypatch.setenv("_PYTHON_HOST_PLATFORM", "linux-x86_64")
    on(monkeypatch, "Linux", "x86_64", python="linux-x86_64", exe=str(python))
    assert app_architecture() == "aarch64"
    assert computer_architecture() == "x86_64"


@pytest.mark.parametrize("content", [None, b"not a program"])
def test_an_unreadable_interpreter_is_unknown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, content: bytes | None
) -> None:
    python = tmp_path / "python"
    if content is not None:
        python.write_bytes(content)
    on(monkeypatch, "Linux", "x86_64", exe=str(python))
    assert app_architecture() == UNKNOWN


@pytest.mark.parametrize(
    ("machine", "expected"),
    [("AMD64", "x86_64"), ("arm64", "aarch64"), ("RISCV64", "riscv64"), ("", None)],
)
def test_the_computers_name(
    monkeypatch: pytest.MonkeyPatch, machine: str, expected: str | None
) -> None:
    on(monkeypatch, "Linux", machine)
    assert computer_architecture() == expected


def test_display_names() -> None:
    assert [display_name(a) for a in ("x86_64", "aarch64", "riscv64")] == [
        "x64",
        "ARM64",
        "riscv64",
    ]
