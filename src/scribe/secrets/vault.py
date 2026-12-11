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

Removal deletes chunks before headers, so that what is left after a failure is still listed.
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

from scribe.core.ports import (
    CredentialBackend,
    StoreAccessFailed,
    StoreLocked,
    StoreUnavailable,
)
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
_MAYBE_SAVED = "The stored credential may not have been saved. Try again."
_MAYBE_SAVED_LOCKED = (
    "The keyring is locked, so the credential may not have been saved. Unlock it and try again."
)
_MASK = "•" * 8

_log = logging.getLogger(__name__)

type _Index = dict[str, list[str]]


class SecretRejected(ValueError):
    """The secret cannot be stored whole. The message is safe to show."""


class _IndexDamaged(StoreAccessFailed):
    def __init__(self) -> None:
        super().__init__(_INDEX_DAMAGED)


def mask(secret: str) -> str:
    """What may be shown of a secret: its last 4 characters, and none if shorter than 12."""
    return _MASK + secret[-4:] if len(secret) >= 12 else _MASK


@dataclass(frozen=True)
class _Header:
    gen: str
    chunks: int
    sha256: str


# An index with no chunks. The slot it names is the one not filled next.
_EMPTY_INDEX = _Header(_INDEX_SLOTS[1], 0, hashlib.sha256(b"").hexdigest())


class KeyringVault:
    """Stores secrets whole or not at all. Operations raise `StoreError`.

    The app must build exactly one vault per credential store: the lock that keeps operations
    apart belongs to the instance.
    """

    def __init__(self, backend: CredentialBackend, redactor: Redactor = REDACTOR) -> None:
        self._backend = backend
        self._redactor = redactor
        self._lock = threading.RLock()

    def problem(self) -> str | None:
        """Say why the store cannot be used, or None when it can. Never prompts."""
        return self._backend.problem()

    def save(self, name: str, secret: str) -> None:
        """Store or replace a secret. If this raises, the previous one is still stored.

        Except when the store fails the header write and then cannot be read: which of the
        two is current is then unknown, both are kept and the error says to try again.
        """
        _check_name(name)
        _check_secret(secret)
        self._redactor.add_secret(secret)
        with self._lock:
            self._require_store()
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
            self._switch(name, gen, text)
            # The new secret is in place: nothing from here on may fail the save.
            self._discard(name, gens)

    def read(self, name: str) -> str | None:
        """The secret, or None if none is stored. A damaged one raises `StoreAccessFailed`."""
        _check_name(name)
        with self._lock:
            self._require_store()
            text = self._backend.get(name)
            if text is None:
                return None
            header = _parse_header(text, _SECRET_CHUNKS)
            secret = None if header is None else self._join(name, header)
            if secret is None:
                raise StoreAccessFailed(_NOT_READ)
            self._redactor.add_secret(secret)
            return secret

    def masked(self, name: str) -> str | None:
        """The stored secret as it may be shown, or None if none is stored."""
        secret = self.read(name)
        return None if secret is None else mask(secret)

    def remove(self, name: str) -> None:
        """Delete a secret and every older copy of it. If this raises, run it again.

        With a damaged index only the current copy can be found. It is removed, and the index
        is left as it is.
        """
        _check_name(name)
        with self._lock:
            self._require_store()
            header = _parse_header(self._backend.get(name), _SECRET_CHUNKS)
            damaged = False
            try:
                gens = self._read_index().get(name, [])
            except _IndexDamaged:
                # Without a header that names its chunks there is nothing safe to delete.
                if header is None:
                    raise
                gens, damaged = [], True
            self._delete_secret(name, gens, header)
            if damaged:
                _log.warning("A stored credential was removed, but the list of them is damaged.")
            elif gens:
                self._unlist(name, gens)

    def remove_all(self) -> None:
        """Delete every stored secret and the index. If this raises, run it again.

        A damaged index raises: what it listed can then not all be found.
        """
        with self._lock:
            self._require_store()
            # The index is not changed until every secret it lists is gone.
            for name, gens in self._read_index().items():
                header = _parse_header(self._backend.get(name), _SECRET_CHUNKS)
                self._delete_secret(name, gens, header)
            # Emptied in one write first: a half-deleted index would read as damaged.
            if self._backend.get(_INDEX) is not None:
                self._backend.set(_INDEX, _dump(asdict(_EMPTY_INDEX)))
            for slot in _INDEX_SLOTS:
                # Chunk 0 last: it is what shows that a header has gone missing.
                for number in reversed(range(_INDEX_CHUNKS.stop - 1)):
                    self._backend.delete(_chunk_name(_INDEX, slot, number))
            self._backend.delete(_INDEX)

    def _require_store(self) -> None:
        """Without this, a store that is missing may only report that a call failed."""
        problem = self._backend.problem()
        if problem is not None:
            raise StoreUnavailable(problem)

    def _delete_secret(self, name: str, gens: list[str], header: _Header | None) -> None:
        """Delete older generations, then the current one, then the header."""
        if header:
            gens = [*(gen for gen in gens if gen != header.gen), header.gen]
        for gen in gens:
            self._delete_chunks(name, gen)
        self._backend.delete(name)

    def _delete_chunks(self, name: str, gen: str) -> None:
        # Every possible chunk, so that a gap does not hide the ones after it.
        for number in range(_MAX_CHUNKS):
            self._backend.delete(_chunk_name(name, gen, number))

    def _switch(self, name: str, gen: str, text: str) -> None:
        """Write the header that makes generation `gen` the current secret."""
        failure: Exception
        try:
            self._backend.set(name, text)
            return
        except Exception as error:
            failure = error
        # A store may report a failure after having made the change.
        try:
            switched = self._backend.get(name) == text
        except Exception as error:
            # Neither generation may be deleted; the index lists both.
            locked = isinstance(failure, StoreLocked) or isinstance(error, StoreLocked)
        else:
            if switched:
                return
            self._discard(name, [gen])
            raise failure
        # Raised outside the `except` block, so that no earlier error is kept as its context.
        if locked:
            raise StoreLocked(_MAYBE_SAVED_LOCKED)
        raise StoreAccessFailed(_MAYBE_SAVED)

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

    def _discard(self, name: str, gens: Iterable[str]) -> None:
        """Delete generations that are not current. Never raises.

        What cannot be deleted stays in the index, and the next save tries again.
        """
        removed: set[str] = set()
        try:
            for gen in gens:
                self._delete_chunks(name, gen)
                removed.add(gen)
        except Exception:
            _log.warning("An unused copy of a stored credential could not be deleted.")
        if removed:
            self._unlist(name, removed)

    def _unlist(self, name: str, removed: Iterable[str]) -> None:
        """Drop deleted generations from the index. Never raises."""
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
            raise _IndexDamaged
        return json.loads(value or "{}")

    def _write_index(self, index: _Index) -> None:
        """Fill the unused slot, then switch to it, so a failure keeps the current index."""
        value = _dump(index)
        chunks = _split(value)
        if len(chunks) not in _INDEX_CHUNKS:
            raise StoreAccessFailed(_NOT_SAVED)
        text = self._backend.get(_INDEX)
        if text is None:
            text = _dump(asdict(_EMPTY_INDEX))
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
