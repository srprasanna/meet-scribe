"""The first bytes of made-up Windows (PE) and Linux (ELF) programs."""

import struct

PE_X64, PE_ARM64, PE_X86 = 0x8664, 0xAA64, 0x014C
ELF_X64, ELF_ARM64, ELF_X86 = 62, 183, 3


def pe(machine: int) -> bytes:
    """A DOS header that points to a PE header, as in a real file."""
    start = 0x80
    dos = b"MZ".ljust(0x3C, b"\0") + struct.pack("<I", start)
    return dos.ljust(start, b"\0") + b"PE\0\0" + struct.pack("<H", machine) + bytes(18)


def elf(machine: int) -> bytes:
    """A 64-bit little-endian header."""
    ident = b"\x7fELF" + bytes([2, 1, 1]) + bytes(9)
    return ident + struct.pack("<HH", 3, machine) + bytes(44)
