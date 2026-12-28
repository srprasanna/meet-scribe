"""What the app, the computer and a program file are built for (design D1).

On an ARM64 computer an x64 build runs under emulation, so the computer's architecture says
nothing about the app's. The app's comes from the interpreter itself: the frozen core and the
shell are always built for the same target.
"""

import platform
import struct
import sys
import sysconfig
from pathlib import Path
from typing import BinaryIO

UNKNOWN = "unknown"

_NAMES = {"amd64": "x86_64", "x86_64": "x86_64", "arm64": "aarch64", "aarch64": "aarch64"}
_WINDOWS_PYTHONS = {"win-amd64": "x86_64", "win-arm64": "aarch64"}
_DISPLAY = {"x86_64": "x64", "aarch64": "ARM64"}
_PE_MACHINES = {0x8664: "x86_64", 0xAA64: "aarch64", 0x014C: "x86"}
_ELF_MACHINES = {62: "x86_64", 183: "aarch64", 3: "x86"}


def read_architecture(stream: BinaryIO) -> str | None:
    """The architecture in a PE or ELF header, or None for anything else, a cut file included."""
    start = stream.read(0x40)
    if start[:4] == b"\x7fELF":
        if len(start) < 20:
            return None
        order = ">" if start[5] == 2 else "<"
        return _machine(_ELF_MACHINES, struct.unpack_from(f"{order}H", start, 18)[0])
    if start[:2] == b"MZ" and len(start) == 0x40:
        stream.seek(struct.unpack_from("<I", start, 0x3C)[0])
        header = stream.read(6)
        if len(header) == 6 and header[:4] == b"PE\0\0":
            return _machine(_PE_MACHINES, struct.unpack_from("<H", header, 4)[0])
    return None


def _machine(names: dict[int, str], value: int) -> str:
    return names.get(value, f"machine-0x{value:04x}")


def file_architecture(path: Path) -> str | None:
    with path.open("rb") as stream:
        return read_architecture(stream)


def app_architecture() -> str:
    """What this interpreter is built for: in the frozen core, what the app is built for."""
    if platform.system() == "Windows":
        name = sysconfig.get_platform().lower()
        return _WINDOWS_PYTHONS.get(name, name)
    # Elsewhere `sysconfig` reports the computer, so only the program's own header will do.
    try:
        return file_architecture(Path(sys.executable)) or UNKNOWN
    except OSError:
        return UNKNOWN


def computer_architecture() -> str | None:
    """What the operating system says of the computer; None when it says nothing."""
    machine = platform.machine().lower()
    return _NAMES.get(machine, machine) or None


def display_name(architecture: str) -> str:
    return _DISPLAY.get(architecture, architecture)
