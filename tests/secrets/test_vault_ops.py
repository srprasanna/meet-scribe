import json
import logging
from collections.abc import Callable

import pytest

from scribe.core.ports import StoreAccessFailed, StoreError, StoreLocked, StoreUnavailable, Vault
from scribe.logs.redact import Redactor
from scribe.secrets.vault import KeyringVault, mask
from scribe.server.services import build_services
from tests.fakes.credentials import FakeBackend

SECRET = "s3cr3t-value" * 300
OTHER = "0ther-value!" * 500
MASK = "••••••••"

OPERATIONS: dict[str, Callable[[KeyringVault], object]] = {
    "save": lambda v: v.save("a", OTHER),
    "read": lambda v: v.read("a"),
    "masked": lambda v: v.masked("a"),
    "remove": lambda v: v.remove("a"),
    "remove_all": lambda v: v.remove_all(),
}


def vault(backend: FakeBackend) -> KeyringVault:
    return KeyringVault(backend, Redactor())


def keys_of(backend: FakeBackend, name: str) -> list[str]:
    return [key for key in backend.items if key == name or key.startswith(f"{name}#")]


def stored_index(backend: FakeBackend) -> dict[str, list[str]]:
    header = json.loads(backend.items["__index__"])
    parts = (backend.items[f"__index__#{header['gen']}#{i}"] for i in range(header["chunks"]))
    return json.loads("".join(parts) or "{}")


class Flaky(FakeBackend):
    """Fails the n-th following write or delete, once."""

    countdown = 0

    def _tick(self) -> None:
        if self.countdown:
            self.countdown -= 1
            if not self.countdown:
                raise StoreAccessFailed("The store failed.")

    def set(self, name: str, value: str) -> None:
        self._tick()
        super().set(name, value)

    def delete(self, name: str) -> None:
        self._tick()
        super().delete(name)


class KeepsOldCopies(FakeBackend):
    stuck = False

    def delete(self, name: str) -> None:
        if self.stuck:
            raise StoreAccessFailed("The stored credential could not be removed.")
        super().delete(name)


def with_leftover_generation() -> KeepsOldCopies:
    backend = KeepsOldCopies()
    v = vault(backend)
    v.save("a", SECRET)
    backend.stuck = True
    v.save("a", OTHER)
    backend.stuck = False
    assert len(stored_index(backend)["a"]) == 2
    return backend


def test_mask_boundary() -> None:
    assert mask("abcdefghijk") == MASK
    assert mask("abcdefghijkl") == MASK + "ijkl"
    assert mask("") == MASK


def test_masked_shows_at_most_the_last_four_characters() -> None:
    v = vault(FakeBackend())
    assert v.masked("a") is None
    v.save("a", "short")
    assert v.masked("a") == MASK
    v.save("a", "sk-abcdefghijklmnop")
    assert v.masked("a") == MASK + "mnop"


def test_problem_is_the_stores() -> None:
    backend = FakeBackend()
    assert vault(backend).problem() is None
    backend.unavailable = "no store"
    assert vault(backend).problem() == "no store"


def test_unavailable_store_refuses_and_writes_nothing() -> None:
    backend = FakeBackend()
    backend.unavailable = "no store"
    with pytest.raises(StoreUnavailable):
        vault(backend).save("a", "s" * 20)
    assert backend.items == {}


@pytest.mark.parametrize("operation", OPERATIONS)
def test_unavailable_store_is_named_even_when_calls_only_fail(operation: str) -> None:
    # Windows: the library loads, so every call fails as an ordinary access failure.
    class Broken(FakeBackend):
        broken = False

        def problem(self) -> str | None:
            return "Windows Credential Manager is unavailable." if self.broken else None

        def _check(self) -> None:
            if self.broken:
                raise StoreAccessFailed("The stored credential could not be read.")

    backend = Broken()
    v = vault(backend)
    v.save("a", SECRET)
    before = dict(backend.items)
    backend.broken = True
    with pytest.raises(StoreUnavailable, match="Windows Credential Manager is unavailable"):
        OPERATIONS[operation](v)
    assert backend.items == before


@pytest.mark.parametrize("error", [StoreLocked("locked"), StoreAccessFailed("denied")])
@pytest.mark.parametrize("operation", OPERATIONS)
def test_locked_or_failing_store_is_reported_and_a_retry_works(
    operation: str, error: StoreError
) -> None:
    backend = FakeBackend()
    v = vault(backend)
    v.save("a", SECRET)
    before = dict(backend.items)
    backend.error = error
    with pytest.raises(type(error)):
        OPERATIONS[operation](v)
    assert backend.items == before
    backend.error = None
    OPERATIONS[operation](v)


class HeaderUncheckable(FakeBackend):
    """The write of header `a` raises, and the header cannot be read back."""

    write_error: StoreError | None = None
    read_error: StoreError = StoreAccessFailed("The stored credential could not be read.")
    unreadable = False

    def get(self, name: str) -> str | None:
        if self.unreadable and name == "a":
            raise self.read_error
        return super().get(name)

    def set(self, name: str, value: str) -> None:
        super().set(name, value)
        if self.write_error and name == "a":
            self.unreadable = True
            raise self.write_error


@pytest.mark.parametrize(
    ("write_error", "read_error", "expected"),
    [
        (StoreAccessFailed("w"), StoreAccessFailed("r"), StoreAccessFailed),
        (StoreAccessFailed("w"), StoreLocked("r"), StoreLocked),
        (StoreLocked("w"), StoreAccessFailed("r"), StoreLocked),
    ],
)
def test_save_with_an_unknown_outcome_says_to_try_again(
    write_error: StoreError, read_error: StoreError, expected: type[StoreError]
) -> None:
    backend = HeaderUncheckable()
    v = vault(backend)
    backend.write_error, backend.read_error = write_error, read_error
    with pytest.raises(expected, match=r"may not have been saved.*(Try|try) again") as caught:
        v.save("a", SECRET)
    assert caught.value.__cause__ is None and caught.value.__context__ is None
    assert "s3cr3t" not in str(caught.value)
    backend.write_error, backend.unreadable = None, False
    v.save("a", SECRET)
    assert v.read("a") == SECRET


def test_remove_then_absent() -> None:
    backend = FakeBackend()
    v = vault(backend)
    v.save("a", SECRET)
    v.save("b", OTHER)
    v.remove("a")
    assert v.read("a") is None
    assert v.masked("a") is None
    assert keys_of(backend, "a") == []
    assert list(stored_index(backend)) == ["b"]
    assert v.read("b") == OTHER


def test_remove_locked_keeps_secret() -> None:
    backend = FakeBackend()
    v = vault(backend)
    v.save("a", SECRET)
    backend.error = StoreLocked("locked")
    with pytest.raises(StoreLocked):
        v.remove("a")
    backend.error = None
    assert v.read("a") == SECRET


def test_remove_of_nothing_writes_nothing() -> None:
    backend = FakeBackend()
    vault(backend).remove("a")
    assert backend.items == {}


def test_remove_deletes_leftover_generations() -> None:
    backend = with_leftover_generation()
    vault(backend).remove("a")
    assert keys_of(backend, "a") == []
    assert stored_index(backend) == {}


def test_a_removal_that_fails_part_way_keeps_the_secret_listed_and_can_be_repeated() -> None:
    failed = 0
    for nth in range(1, 40):
        backend = Flaky()
        v = vault(backend)
        v.save("a", SECRET)
        backend.countdown = nth
        try:
            v.remove("a")
        except StoreError:
            failed += 1
            assert "a" in backend.items
            assert stored_index(backend)["a"]
            backend.countdown = 0
            v.remove("a")
        assert v.read("a") is None
        assert keys_of(backend, "a") == []
    # 13 possible chunks and the header. A later failure only affects the index.
    assert failed == 14


def test_remove_reads_the_generations_even_when_the_header_is_damaged() -> None:
    backend = FakeBackend()
    v = vault(backend)
    v.save("a", SECRET)
    backend.items["a"] = "typed by hand"
    v.remove("a")
    assert keys_of(backend, "a") == []


def test_removed_outside_app_reads_none() -> None:
    backend = FakeBackend()
    v = vault(backend)
    v.save("a", SECRET)
    del backend.items["a"]
    assert v.read("a") is None
    assert v.masked("a") is None
    v.remove("a")
    assert keys_of(backend, "a") == []


def damaged_index_backend() -> FakeBackend:
    backend = FakeBackend()
    v = vault(backend)
    v.save("a", SECRET)
    v.save("b", OTHER)
    del backend.items[next(k for k in backend.items if k.startswith("__index__#"))]
    return backend


def test_remove_works_with_a_damaged_index(caplog: pytest.LogCaptureFixture) -> None:
    backend = damaged_index_backend()
    index = {k: v for k, v in backend.items.items() if k.startswith("__index__")}
    v = vault(backend)
    v.remove("a")
    assert keys_of(backend, "a") == []
    assert v.read("b") == OTHER
    assert {k: v for k, v in backend.items.items() if k.startswith("__index__")} == index
    assert caplog.records and "s3cr3t" not in caplog.text


@pytest.mark.parametrize("header", [None, "typed by hand"])
def test_remove_with_a_damaged_index_and_no_usable_header_is_refused(header: str | None) -> None:
    backend = damaged_index_backend()
    if header is None:
        del backend.items["a"]
    else:
        backend.items["a"] = header
    before = dict(backend.items)
    with pytest.raises(StoreAccessFailed, match="damaged"):
        vault(backend).remove("a")
    assert backend.items == before


def test_remove_all_clears_every_entry() -> None:
    backend = FakeBackend()
    v = vault(backend)
    v.save("a", SECRET)
    v.save("b", OTHER)
    v.remove_all()
    assert backend.items == {}
    v.remove_all()
    assert backend.items == {}
    v.save("a", SECRET)
    assert v.read("a") == SECRET


def test_remove_all_clears_leftover_generations_and_index_slots() -> None:
    backend = with_leftover_generation()
    backend.items["__index__#0#3"] = backend.items["__index__#1#3"] = "left behind"
    vault(backend).remove_all()
    assert backend.items == {}


def test_remove_all_of_an_empty_store_writes_nothing() -> None:
    class ReadOnly(FakeBackend):
        def set(self, name: str, value: str) -> None:
            raise AssertionError("written")

    vault(ReadOnly()).remove_all()


def test_remove_all_deletes_secrets_then_index_chunks_then_the_index_header() -> None:
    class Recording(FakeBackend):
        def __init__(self) -> None:
            super().__init__()
            self.deleted: list[str] = []

        def delete(self, name: str) -> None:
            self.deleted.append(name)
            super().delete(name)

    backend = Recording()
    v = vault(backend)
    v.save("a", SECRET)
    backend.deleted.clear()
    v.remove_all()
    order = backend.deleted
    assert order[-1] == "__index__"
    first_index = next(i for i, name in enumerate(order) if name.startswith("__index__"))
    assert all(name.startswith("__index__") for name in order[first_index:])
    for slot in ("0", "1"):
        chunks = [name for name in order if name.startswith(f"__index__#{slot}#")]
        assert chunks[-1] == f"__index__#{slot}#0"


def many(v: KeyringVault) -> list[str]:
    names = [f"vendor-{i:02}/{'k' * 60}" for i in range(30)]
    for name in names:
        v.save(name, f"secret of {name}")
    return names


@pytest.mark.parametrize("fill", [lambda v: [v.save("a", SECRET), v.save("b", OTHER)], many])
def test_remove_all_that_fails_at_any_step_can_be_run_again(
    fill: Callable[[KeyringVault], object],
) -> None:
    nth = 0
    while True:
        nth += 1
        backend = Flaky()
        v = vault(backend)
        fill(v)
        names = list(stored_index(backend))
        backend.countdown = nth
        try:
            v.remove_all()
        except StoreError:
            # Whatever secret is left is still listed.
            left = {k.split("#")[0] for k in backend.items if not k.startswith("__index__")}
            if left:
                assert left <= set(stored_index(backend))
            backend.countdown = 0
            v.remove_all()
            assert backend.items == {}, nth
        else:
            assert backend.items == {}
            break
    assert nth > len(names) * 14


@pytest.mark.parametrize("lost", ["__index__", "__index__#"])
def test_remove_all_with_a_damaged_index_does_not_claim_success(lost: str) -> None:
    backend = FakeBackend()
    v = vault(backend)
    v.save("a", SECRET)
    del backend.items[next(k for k in backend.items if k.startswith(lost))]
    before = dict(backend.items)
    with pytest.raises(StoreAccessFailed, match="damaged"):
        v.remove_all()
    assert backend.items == before


@pytest.mark.parametrize("operation", ["remove", "read", "masked"])
def test_invalid_names_are_refused(operation: str) -> None:
    with pytest.raises(ValueError):
        getattr(vault(FakeBackend()), operation)("__index__")


def test_secrets_never_reach_the_logs(caplog: pytest.LogCaptureFixture) -> None:
    backend = Flaky()
    v = vault(backend)
    with caplog.at_level(logging.DEBUG):
        v.save("a", SECRET)
        backend.countdown = 15  # the index update, after the secret is gone
        v.remove("a")
        v.remove_all()
    assert "s3cr3t" not in caplog.text


def test_services_hold_the_vault_over_the_given_store() -> None:
    backend = FakeBackend()
    services = build_services({}, backend=backend)
    held: Vault = services.vault
    held.save("a", SECRET)
    assert "a" in backend.items
