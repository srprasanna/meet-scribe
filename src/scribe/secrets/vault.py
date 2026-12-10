"""Secrets of any length in the OS credential store (design D12).

Entries:

- `<name>`: the header, `{"gen", "chunks", "sha256"}`, naming the current generation.
- `<name>#<gen>#<i>`: the chunks of one generation.
- `__index__` and `__index__#<slot>#<i>`: `{name: [gen, ...]}`, stored the same way. It does
  not list itself; it alternates between two slots, so its chunks can always be found. Its
  header is written, empty, before its first chunk: chunks with no header mean it was removed.

Writing the header is the only step that changes what `read` returns. A generation is listed in
the index before its first chunk is written and dropped only after its chunks are deleted, so
no copy of a secret is left where it cannot be found again.
"""

import hashlib
import json
import logging
import re
import threading
import uuid
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import asdict, dataclass

from scribe.core.ports import CredentialBackend, StoreAccessFailed
from scribe.logs.redact import REDACTOR, Redactor

MAX_SECRET_BYTES = 16 * 1024
CHUNK_UNITS = 1280  # UTF-16 code units, the limit of one Windows credential
# A chunk is one unit short when the next character is a surrogate pair.
_MAX_CHUNKS = -(-MAX_SECRET_BYTES // (CHUNK_UNITS - 1))
_INDEX = "__index__"
_INDEX_SLOTS = ("0", "1")
# How many chunks a header may name. An index with none is an empty one.
_SECRET_CHUNKS = range(1, _MAX_CHUNKS + 1)
_INDEX_CHUNKS = range(65)
# Lower case only: Credential Manager ignores case.
_NAME = re.compile(r"[a-z0-9._/-]+")
_GEN = re.compile(r"[0-9a-f]+")
_NOT_SAVED = "The stored credential could not be saved."
_NOT_READ = "The stored credential could not be read."
_INDEX_DAMAGED = "The list of stored credentials is damaged."

_log = logging.getLogger(__name__)

type _Index = dict[str, list[str]]


class SecretRejected(ValueError):
    """The secret cannot be stored whole. The message is safe to show."""


@dataclass(frozen=True)
class _Header:
    gen: str
    chunks: int
    sha256: str


class KeyringVault:
    """Stores secrets whole or not at all. Operations raise `StoreError`.

    The app must build exactly one vault per credential store: the lock that keeps operations
    apart belongs to the instance.
    """

    def __init__(self, backend: CredentialBackend, redactor: Redactor = REDACTOR) -> None:
        self._backend = backend
        self._redactor = redactor
        self._lock = threading.RLock()

    def save(self, name: str, secret: str) -> None:
        """Store or replace a secret. If this raises, the previous one is still stored.

        Except when the store fails the header write and then cannot be read: which of the
        two is current is then unknown, and both are kept.
        """
        _check_name(name)
        _check_secret(secret)
        self._redactor.add_secret(secret)
        with self._lock:
            previous = _parse_header(self._backend.get(name), _SECRET_CHUNKS)
            index = self._read_index()
            gens = index.get(name, [])
            if previous and previous.gen not in gens:
                gens = [*gens, previous.gen]
            gen = uuid.uuid4().hex
            self._write_index({**index, name: [*gens, gen]})

            chunks = _split(secret)
            header = _Header(gen, len(chunks), _digest(secret))
            text = _dump(asdict(header))
            try:
                for number, chunk in enumerate(chunks):
                    self._backend.set(_chunk_name(name, gen, number), chunk)
                # A store that alters a value must be found out while the old one is current.
                if self._join(name, header) != secret:
                    raise StoreAccessFailed(_NOT_SAVED)
            except Exception:
                self._discard(name, [gen])
                raise
            try:
                self._backend.set(name, text)
            except Exception:
                # A store may report a failure after having made the change.
                switched = self._holds(name, text)
                if switched is False:
                    self._discard(name, [gen])
                if not switched:
                    raise
            # The new secret is in place: nothing from here on may fail the save.
            self._discard(name, gens)

    def read(self, name: str) -> str | None:
        """The secret, or None if none is stored. A damaged one raises `StoreAccessFailed`."""
        _check_name(name)
        with self._lock:
            text = self._backend.get(name)
            if text is None:
                return None
            header = _parse_header(text, _SECRET_CHUNKS)
            secret = None if header is None else self._join(name, header)
            if secret is None:
                raise StoreAccessFailed(_NOT_READ)
            self._redactor.add_secret(secret)
            return secret

    def _join(self, name: str, header: _Header) -> str | None:
        """The chunks of a generation, or None if they are not what the header describes."""
        parts: list[str] = []
        for number in range(header.chunks):
            part = self._backend.get(_chunk_name(name, header.gen, number))
            if part is None:
                return None
            parts.append(part)
        value = "".join(parts)
        return value if _digest(value) == header.sha256 else None

    def _holds(self, name: str, text: str) -> bool | None:
        """Whether the entry is `text`, or None if it cannot be read.

        Then neither generation may be deleted; the index lists both.
        """
        try:
            return self._backend.get(name) == text
        except Exception:
            return None

    def _discard(self, name: str, gens: Iterable[str]) -> None:
        """Delete generations that are not current. Never raises.

        What cannot be deleted stays in the index, and the next save tries again.
        """
        removed: set[str] = set()
        try:
            for gen in gens:
                # Every possible chunk, so that a gap does not hide the ones after it.
                for number in range(_MAX_CHUNKS):
                    self._backend.delete(_chunk_name(name, gen, number))
                removed.add(gen)
        except Exception:
            _log.warning("An unused copy of a stored credential could not be deleted.")
        if not removed:
            return
        try:
            index = self._read_index()
            left = [gen for gen in index.pop(name, []) if gen not in removed]
            if left:
                index[name] = left
            self._write_index(index)
        except Exception:
            _log.warning("The list of stored credentials could not be updated.")

    def _read_index(self) -> _Index:
        text = self._backend.get(_INDEX)
        if text is None:
            firsts = (_chunk_name(_INDEX, slot, 0) for slot in _INDEX_SLOTS)
            if all(self._backend.get(first) is None for first in firsts):
                return {}
        # With chunks but no header, the header was removed: damaged, like the cases below.
        header = _parse_header(text, _INDEX_CHUNKS)
        value = None if header is None else self._join(_INDEX, header)
        if value is None:
            # Starting an empty one would forget which secrets are stored.
            raise StoreAccessFailed(_INDEX_DAMAGED)
        return json.loads(value or "{}")

    def _write_index(self, index: _Index) -> None:
        """Fill the unused slot, then switch to it, so a failure keeps the current index."""
        value = _dump(index)
        chunks = _split(value)
        if len(chunks) not in _INDEX_CHUNKS:
            raise StoreAccessFailed(_NOT_SAVED)
        text = self._backend.get(_INDEX)
        if text is None:
            text = _dump(asdict(_Header(_INDEX_SLOTS[1], 0, _digest(""))))
            self._backend.set(_INDEX, text)
        previous = _parse_header(text, _INDEX_CHUNKS)
        slot = _INDEX_SLOTS[1 if previous and previous.gen == _INDEX_SLOTS[0] else 0]
        for number, chunk in enumerate(chunks):
            self._backend.set(_chunk_name(_INDEX, slot, number), chunk)
        self._backend.set(_INDEX, _dump(asdict(_Header(slot, len(chunks), _digest(value)))))
        if previous:
            with suppress(Exception):
                for number in range(previous.chunks):
                    self._backend.delete(_chunk_name(_INDEX, previous.gen, number))


def _check_name(name: str) -> None:
    if name == _INDEX or not _NAME.fullmatch(name):
        raise ValueError("Invalid secret name.")


def _check_secret(secret: str) -> None:
    if not secret:
        raise SecretRejected("The secret is empty.")
    try:
        size = len(secret.encode())
    except UnicodeEncodeError:
        size = None  # Raised below, so that the error holding the secret is not kept.
    if size is None:
        raise SecretRejected("The secret holds characters that cannot be stored.")
    if size > MAX_SECRET_BYTES:
        raise SecretRejected("The secret is longer than 16 KB and was not saved.")


def _chunk_name(name: str, gen: str, number: int) -> str:
    return f"{name}#{gen}#{number}"


def _split(value: str) -> list[str]:
    """Pieces of at most `CHUNK_UNITS` UTF-16 code units, never halving a surrogate pair."""
    chunks: list[str] = []
    start = units = 0
    for position, char in enumerate(value):
        width = 2 if ord(char) > 0xFFFF else 1
        if units + width > CHUNK_UNITS:
            chunks.append(value[start:position])
            start, units = position, 0
        units += width
    chunks.append(value[start:])
    return chunks


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()


def _dump(value: object) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _parse_header(text: str | None, chunk_counts: range) -> _Header | None:
    """The header in `text`, or None if there is none to be had."""
    if text is None:
        return None
    try:
        data = json.loads(text)
        header = _Header(data["gen"], data["chunks"], data["sha256"])
    except ValueError, KeyError, TypeError:
        return None
    valid = (
        isinstance(header.gen, str)
        and _GEN.fullmatch(header.gen) is not None
        and type(header.chunks) is int  # not a bool
        and header.chunks in chunk_counts
        and isinstance(header.sha256, str)
    )
    return header if valid else None
