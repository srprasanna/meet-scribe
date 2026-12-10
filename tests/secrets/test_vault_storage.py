import hashlib
import json
import logging

import pytest

from scribe.core.ports import StoreAccessFailed, StoreError, StoreLocked, StoreUnavailable
from scribe.logs.redact import REDACTED, Redactor
from scribe.secrets.vault import CHUNK_UNITS, MAX_SECRET_BYTES, KeyringVault, SecretRejected
from tests.fakes.credentials import FakeBackend, FakeUtf16Backend

OLD = "old" * 1000
NEW = "new" * 3000


def stored_index(backend: FakeBackend) -> dict[str, list[str]]:
    header = json.loads(backend.items["__index__"])
    return json.loads(
        "".join(backend.items[f"__index__#{header['gen']}#{i}"] for i in range(header["chunks"]))
    )


def chunk_gens(backend: FakeBackend, name: str) -> set[str]:
    return {key.split("#")[1] for key in backend.items if key.startswith(f"{name}#")}


def assert_no_unlisted_chunks(backend: FakeBackend, name: str = "a") -> None:
    gens = chunk_gens(backend, name)
    if gens:
        assert gens <= set(stored_index(backend).get(name, []))


@pytest.mark.parametrize("size", [1, 1280, 1281, 8192, 16384])
def test_round_trip(size: int) -> None:
    v = KeyringVault(FakeUtf16Backend())
    v.save("a", "x" * size)
    assert v.read("a") == "x" * size


@pytest.mark.parametrize("prefix", ["", "y"])
def test_non_bmp_secret_fits_entry_limit(prefix: str) -> None:
    # With the prefix, a chunk boundary would fall inside a surrogate pair.
    secret = prefix + "\U0001d538" * 2000
    backend = FakeUtf16Backend(limit=CHUNK_UNITS)
    v = KeyringVault(backend)
    v.save("a", secret)
    assert v.read("a") == secret
    for value in backend.items.values():
        value.encode("utf-8")  # raises on half of a surrogate pair


def test_layout() -> None:
    backend = FakeBackend()
    KeyringVault(backend).save("a", "x" * 3000)
    header = json.loads(backend.items["a"])
    assert set(header) == {"gen", "chunks", "sha256"}
    assert header["chunks"] == 3
    assert {k for k in backend.items if k.startswith("a#")} == {
        f"a#{header['gen']}#{i}" for i in range(3)
    }
    assert stored_index(backend) == {"a": [header["gen"]]}


def test_a_new_vault_reads_a_saved_secret() -> None:
    backend = FakeBackend()
    KeyringVault(backend).save("a", "x" * 3000)
    assert KeyringVault(backend).read("a") == "x" * 3000


def test_unsaved_secret_is_absent() -> None:
    assert KeyringVault(FakeBackend()).read("a") is None


def test_replacing_leaves_nothing_of_the_old_secret() -> None:
    backend = FakeBackend()
    v = KeyringVault(backend)
    v.save("a", "x" * MAX_SECRET_BYTES)
    v.save("a", "short")
    assert v.read("a") == "short"
    assert len(chunk_gens(backend, "a")) == 1
    assert not any("xxxx" in value for value in backend.items.values())


@pytest.mark.parametrize(
    "bad", ["", "x" * (MAX_SECRET_BYTES + 1), "é" * (MAX_SECRET_BYTES // 2 + 1), "x\ud800x"]
)
def test_rejected_not_truncated(bad: str) -> None:
    backend = FakeBackend()
    with pytest.raises(SecretRejected) as caught:
        KeyringVault(backend).save("a", bad)
    assert backend.items == {}
    assert caught.value.__cause__ is None and caught.value.__context__ is None


@pytest.mark.parametrize(
    "name", ["", "a#b", "__index__", "__INDEX__", "Provider/x", "a b", "a\n", "\u212a"]
)
def test_names_that_would_collide_with_other_entries_are_refused(name: str) -> None:
    v = KeyringVault(FakeBackend())
    with pytest.raises(ValueError):
        v.save(name, "secret")
    with pytest.raises(ValueError):
        v.read(name)


def test_failure_at_every_write_keeps_old_value() -> None:
    failed = 0
    for nth in range(1, 20):
        backend = FakeBackend()
        v = KeyringVault(backend)
        v.save("a", OLD)
        backend.fail_next_write(nth)
        try:
            v.save("a", NEW)
        except StoreError:
            failed += 1
            assert v.read("a") == OLD
        else:
            assert v.read("a") == NEW
        assert_no_unlisted_chunks(backend)
        backend.fail_next_write(0)
        v.save("a", "later")
        assert v.read("a") == "later"
        assert len(chunk_gens(backend, "a")) == 1
        assert len(stored_index(backend)["a"]) == 1
    # Index chunk and header, 8 chunks, the header. Later writes must not fail the save.
    assert failed == 11


def test_failure_at_every_write_of_a_first_save_leaves_it_absent() -> None:
    # Empty index header, index chunk and header, 8 chunks, the header.
    for nth in range(1, 13):
        backend = FakeBackend()
        v = KeyringVault(backend)
        backend.fail_next_write(nth)
        with pytest.raises(StoreAccessFailed):
            v.save("a", NEW)
        assert v.read("a") is None
        assert chunk_gens(backend, "a") == set()
        v.save("a", NEW)
        assert v.read("a") == NEW
        assert len(stored_index(backend)["a"]) == 1


def test_first_save_works_after_one_that_stopped_before_the_index_header() -> None:
    class Dying(FakeBackend):
        dead = False

        def set(self, name: str, value: str) -> None:
            super().set(name, value)
            if self.dead and name.startswith("__index__#"):
                raise KeyboardInterrupt  # as if the process stopped here

    backend = Dying()
    v = KeyringVault(backend)
    backend.dead = True
    with pytest.raises(KeyboardInterrupt):
        v.save("a", NEW)
    backend.dead = False
    v.save("a", NEW)
    assert v.read("a") == NEW


def many_names(vault: KeyringVault) -> list[str]:
    names = [f"vendor-{i:02}/{'k' * 60}" for i in range(30)]
    for name in names:
        vault.save(name, f"secret of {name}")
    return names


def test_long_index_is_stored_in_chunks_and_not_in_itself() -> None:
    backend = FakeBackend()
    names = many_names(KeyringVault(backend))
    assert json.loads(backend.items["__index__"])["chunks"] > 1
    assert sorted(stored_index(backend)) == names
    # Superseded index chunks are removed.
    assert len({k.split("#")[1] for k in backend.items if k.startswith("__index__#")}) == 1


def test_failure_at_every_write_keeps_a_long_index_whole() -> None:
    for nth in range(1, 16):
        backend = FakeBackend()
        v = KeyringVault(backend)
        names = many_names(v)
        backend.fail_next_write(nth)
        try:
            v.save(names[0], "changed")
        except StoreError:
            assert v.read(names[0]) == f"secret of {names[0]}"
        else:
            assert v.read(names[0]) == "changed"
        assert sorted(stored_index(backend)) == names
        assert_no_unlisted_chunks(backend, names[0])


@pytest.mark.parametrize("error", [StoreLocked("locked"), RuntimeError("boom")])
def test_failed_delete_of_the_old_generation_does_not_fail_the_save(
    error: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    class NoDelete(FakeBackend):
        broken = False

        def delete(self, name: str) -> None:
            if self.broken:
                raise error
            super().delete(name)

    backend = NoDelete()
    v = KeyringVault(backend)
    v.save("a", OLD)
    backend.broken = True
    with caplog.at_level(logging.DEBUG):
        v.save("a", NEW)
    assert v.read("a") == NEW
    # The old copy is still listed, so it can be removed later.
    assert chunk_gens(backend, "a") == set(stored_index(backend)["a"])
    assert len(chunk_gens(backend, "a")) == 2
    assert caplog.records and "old" * 10 not in caplog.text

    backend.broken = False
    v.save("a", "later")
    assert len(chunk_gens(backend, "a")) == 1


class FailingAfterSwitch(FakeBackend):
    """Raises once from the write of header `a`, before or after storing it."""

    armed = False
    stores_first = True
    reads_fail = False
    header_unreadable = False

    def get(self, name: str) -> str | None:
        if self.header_unreadable and name == "a":
            raise StoreLocked("locked")
        return super().get(name)

    def set(self, name: str, value: str) -> None:
        if not (self.armed and name == "a"):
            super().set(name, value)
            return
        self.armed = False
        if self.stores_first:
            super().set(name, value)
        self.header_unreadable = self.reads_fail
        raise StoreAccessFailed("The stored credential could not be saved.")


def test_header_write_that_raises_but_took_effect_is_a_success() -> None:
    backend = FailingAfterSwitch()
    v = KeyringVault(backend)
    v.save("a", OLD)
    backend.armed = True
    v.save("a", NEW)
    assert v.read("a") == NEW


@pytest.mark.parametrize(("stores_first", "expected"), [(True, NEW), (False, OLD)])
def test_nothing_is_deleted_when_the_header_cannot_be_checked(
    stores_first: bool, expected: str
) -> None:
    backend = FailingAfterSwitch()
    v = KeyringVault(backend)
    v.save("a", OLD)
    backend.armed, backend.stores_first, backend.reads_fail = True, stores_first, True
    with pytest.raises(StoreLocked, match="try again"):
        v.save("a", NEW)
    backend.header_unreadable = False
    assert v.read("a") == expected
    assert_no_unlisted_chunks(backend)


@pytest.mark.parametrize("damage", [lambda value: value[:-1], lambda value: value[1:]])
def test_a_store_that_alters_values_is_detected_before_switching(damage) -> None:
    class Altering(FakeBackend):
        broken = False

        def set(self, name: str, value: str) -> None:
            if self.broken and name.startswith("a#"):
                value = damage(value)
            super().set(name, value)

    backend = Altering()
    v = KeyringVault(backend)
    v.save("a", OLD)
    backend.broken = True
    with pytest.raises(StoreAccessFailed, match="could not be saved"):
        v.save("a", NEW)
    assert v.read("a") == OLD
    assert len(chunk_gens(backend, "a")) == 1


def test_damaged_chunk_is_unreadable_not_absent() -> None:
    backend = FakeBackend()
    v = KeyringVault(backend)
    v.save("a", "x" * 3000)
    del backend.items[next(k for k in backend.items if k.startswith("a#"))]
    with pytest.raises(StoreAccessFailed):
        v.read("a")


def test_altered_chunk_is_unreadable() -> None:
    backend = FakeBackend()
    v = KeyringVault(backend)
    v.save("a", "x" * 3000)
    backend.items[next(k for k in backend.items if k.startswith("a#"))] = "y" * 1280
    with pytest.raises(StoreAccessFailed):
        v.read("a")


@pytest.mark.parametrize(
    "header", ["sk-typed-here-by-hand", "[]", "{}", '{"gen":1,"chunks":"2","sha256":3}']
)
def test_damaged_header_is_unreadable_and_can_be_replaced(header: str) -> None:
    backend = FakeBackend()
    v = KeyringVault(backend)
    v.save("a", OLD)
    backend.items["a"] = header
    with pytest.raises(StoreAccessFailed) as caught:
        v.read("a")
    assert caught.value.__cause__ is None and caught.value.__context__ is None
    v.save("a", "new value")
    assert v.read("a") == "new value"
    assert len(chunk_gens(backend, "a")) == 1


def test_damaged_index_refuses_the_save_and_keeps_the_secret() -> None:
    backend = FakeBackend()
    v = KeyringVault(backend)
    v.save("a", OLD)
    before = dict(backend.items)
    del backend.items[next(k for k in backend.items if k.startswith("__index__#"))]
    with pytest.raises(StoreAccessFailed):
        v.save("a", NEW)
    assert v.read("a") == OLD
    assert set(backend.items) < set(before)


def test_replacing_after_the_index_header_was_removed_is_refused() -> None:
    backend = FakeBackend()
    v = KeyringVault(backend)
    v.save("a", OLD)
    del backend.items["__index__"]
    before = dict(backend.items)
    with pytest.raises(StoreAccessFailed, match="damaged"):
        v.save("a", "new value")
    assert backend.items == before
    assert v.read("a") == OLD


@pytest.mark.parametrize("saves", [1, 2])  # the current index is in one slot, then the other
def test_other_names_are_not_forgotten_when_the_index_header_is_removed(saves: int) -> None:
    backend = FakeBackend()
    v = KeyringVault(backend)
    for _ in range(saves):
        v.save("a", "first")
    v.save("b", "second")
    del backend.items["__index__"]
    before = dict(backend.items)
    with pytest.raises(StoreAccessFailed):
        v.save("a", "changed")
    assert backend.items == before
    assert any(k.startswith("__index__#") and '"b"' in v for k, v in backend.items.items())


def test_replacing_after_the_whole_index_was_removed_removes_the_old_secret() -> None:
    backend = FakeBackend()
    v = KeyringVault(backend)
    v.save("a", OLD)
    for key in [k for k in backend.items if k.startswith("__index__")]:
        del backend.items[key]
    v.save("a", "new value")
    assert len(chunk_gens(backend, "a")) == 1


def header_for(backend: FakeBackend, name: str, gen: str, parts: list[str]) -> dict[str, object]:
    for number, part in enumerate(parts):
        backend.items[f"{name}#{gen}#{number}"] = part
    digest = hashlib.sha256("".join(parts).encode()).hexdigest()
    return {"gen": gen, "chunks": len(parts), "sha256": digest}


@pytest.mark.parametrize(
    ("gen", "parts", "override"),
    [
        ("ab", [], {}),
        ("ab", ["x"] * 14, {}),
        ("ab", ["x"], {"chunks": True}),
        ("zz", ["x"], {}),
        ("", ["x"], {}),
    ],
)
def test_header_outside_its_bounds_is_unreadable(
    gen: str, parts: list[str], override: dict[str, object]
) -> None:
    backend = FakeBackend()
    backend.items["a"] = json.dumps(header_for(backend, "a", gen, parts) | override)
    with pytest.raises(StoreAccessFailed):
        KeyringVault(backend).read("a")


def test_index_header_outside_its_bounds_is_damaged() -> None:
    backend = FakeBackend()
    parts = ["{", *[" "] * 63, "}"]
    backend.items["__index__"] = json.dumps(header_for(backend, "__index__", "0", parts))
    with pytest.raises(StoreAccessFailed, match="damaged"):
        KeyringVault(backend).save("a", "secret")


def test_an_index_too_long_to_be_read_back_is_never_written() -> None:
    backend = FakeBackend()
    v = KeyringVault(backend)
    names = [f"{i:03}{'k' * 2000}" for i in range(60)]
    saved = []
    with pytest.raises(StoreAccessFailed, match="could not be saved"):
        for name in names:
            v.save(name, "secret")
            saved.append(name)
    assert json.loads(backend.items["__index__"])["chunks"] <= 64
    assert sorted(stored_index(backend)) == saved
    assert v.read(saved[0]) == "secret"


def test_store_errors_pass_through() -> None:
    backend = FakeBackend()
    v = KeyringVault(backend)
    backend.unavailable = "There is no store."
    with pytest.raises(StoreUnavailable):
        v.save("a", "secret")
    with pytest.raises(StoreUnavailable):
        v.read("a")


def test_secrets_are_registered_for_redaction_on_save_and_read() -> None:
    backend = FakeBackend()
    saving, reading = Redactor(), Redactor()
    KeyringVault(backend, saving).save("a", "a-very-private-value")
    KeyringVault(backend, reading).read("a")
    for redactor in (saving, reading):
        assert redactor.redact("a-very-private-value", logging.DEBUG) == REDACTED
