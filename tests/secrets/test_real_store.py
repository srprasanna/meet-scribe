"""The vault against this machine's own credential store. Skipped by default.

    uv run pytest -m hardware tests/secrets -s

Every run uses a service name of its own, so it cannot see or change what the app stored, and
deletes every entry it wrote. Values are random test strings, and are compared before the
`assert` so that a failure does not print them.
"""

import time
import uuid
from collections.abc import Iterator
from contextlib import suppress
from secrets import token_urlsafe

import pytest

from scribe.core.ports import StoreAccessFailed
from scribe.logs.redact import Redactor
from scribe.secrets.keyring_backend import KeyringBackend
from scribe.secrets.vault import KeyringVault

pytestmark = pytest.mark.hardware

NAME = "hardware-test/token"
SERVICE_PREFIX = "MeetScribe-hardware-test-"


class RecordingBackend(KeyringBackend):
    """Remembers every entry it was asked to write, so that all can be checked and deleted."""

    def __init__(self) -> None:
        super().__init__(service=SERVICE_PREFIX + uuid.uuid4().hex)
        self.written: set[str] = set()

    def set(self, name: str, value: str) -> None:
        self.written.add(name)  # first: a failed write may still have made the entry
        super().set(name, value)


@pytest.fixture
def backend() -> Iterator[RecordingBackend]:
    backend = RecordingBackend()
    try:
        yield backend
    finally:
        _delete_all(backend)


@pytest.fixture
def vault(backend: RecordingBackend) -> KeyringVault:
    return KeyringVault(backend, Redactor())


def _delete_all(backend: RecordingBackend) -> None:
    if not backend.written:
        return  # a locked or missing store: nothing to clean up, and no second error
    with suppress(Exception):
        KeyringVault(backend, Redactor()).remove_all()
    # Directly too, in case the vault's own list of entries is what is broken.
    for name in backend.written:
        with suppress(Exception):
            backend.delete(name)
    left = sorted(name for name in backend.written if backend.get(name) is not None)
    assert not left, f"entries left in the credential store: {left}"


def _secret(size: int) -> str:
    return token_urlsafe(size)[:size]  # ASCII: one byte per character


def _holds(vault: KeyringVault, name: str, secret: str) -> bool:
    return vault.read(name) == secret


@pytest.mark.parametrize("size", [8 * 1024, 16 * 1024], ids=["8KB", "16KB"])
def test_long_secret_round_trip_replace_remove(
    vault: KeyringVault, backend: RecordingBackend, size: int
):
    first, second = _secret(size), _secret(size)
    vault.save(NAME, first)
    saved = _holds(vault, NAME, first)
    assert saved, "the saved secret was not read back whole"

    vault.save(NAME, second)
    replaced = _holds(vault, NAME, second)
    assert replaced, "the replacement was not read back whole"

    vault.remove(NAME)
    assert vault.read(NAME) is None
    # Of everything written, only the list of stored credentials may be left.
    left = [n for n in backend.written if not n.startswith("__index__") and backend.get(n)]
    assert not left


@pytest.mark.parametrize("first_character", ["﻿", "￾"], ids=["U+FEFF", "U+FFFE"])
def test_leading_byte_order_mark_is_kept_or_refused(vault: KeyringVault, first_character: str):
    previous = _secret(64)
    awkward = first_character + _secret(64)
    vault.save(NAME, previous)
    try:
        vault.save(NAME, awkward)
    except StoreAccessFailed:
        outcome, expected = "refused, previous value kept", previous
    else:
        outcome, expected = "stored and read back exactly", awkward
    held = _holds(vault, NAME, expected)
    assert held, f"after the save was {outcome.split()[0]}, the stored value is not as expected"
    print(f"\nU+{ord(first_character):04X} first: {outcome}")


def test_remove_all(vault: KeyringVault, backend: RecordingBackend):
    names = [f"hardware-test/{number}" for number in range(3)]
    for name in names:
        vault.save(name, _secret(8 * 1024))

    start = time.perf_counter()
    vault.remove_all()
    print(f"\nremove_all of {len(names)} 8 KB secrets: {time.perf_counter() - start:.2f} s")

    left = [n for n in backend.written if backend.get(n) is not None]
    assert not left
