"""Listing every vendor at once, and keeping operations out while the data is replaced."""

import threading

import pytest

from scribe.core.ports import StoreLocked
from scribe.core.providers import DataBeingReplaced, ProviderService, VendorStatus
from scribe.core.registry import ProviderKind, ProviderRegistry
from scribe.logs.redact import Redactor
from scribe.secrets.vault import KeyringVault
from tests.fakes.credentials import FakeBackend
from tests.fakes.settings import FakeSettings
from tests.fakes.vendor import fake_vendor

SECRET = "sk-" + "p4" * 12
VENDORS = (
    fake_vendor(id="one"),
    fake_vendor(id="two"),
    fake_vendor(id="speech", kind=ProviderKind.TRANSCRIPTION),
)


class CountingBackend(FakeBackend):
    reads = 0

    def get(self, name: str) -> str | None:
        self.reads += 1
        return super().get(name)


@pytest.fixture
def backend() -> CountingBackend:
    return CountingBackend()


@pytest.fixture
def service(backend: CountingBackend) -> ProviderService:
    vault = KeyringVault(backend, Redactor())
    return ProviderService(ProviderRegistry(VENDORS), vault, FakeSettings())


def test_every_vendor_has_a_status(service: ProviderService) -> None:
    service.save("two", {"api_key": SECRET})

    statuses = service.statuses()

    assert set(statuses) == {"one", "two", "speech"}
    assert statuses["one"] == VendorStatus(False, {}, {}, None)
    assert statuses["two"] == service.status("two")


def test_a_locked_store_is_asked_once_for_all_vendors(
    service: ProviderService, backend: CountingBackend
) -> None:
    for vendor in VENDORS:
        service.save(vendor.id, {"api_key": SECRET})
    backend.error = StoreLocked("Locked.")
    backend.reads = 0

    statuses = service.statuses()

    assert backend.reads == 1
    assert all(s.configured and s.masked == {"api_key": None} for s in statuses.values())


def test_a_save_asked_for_while_paused_is_refused_at_once(
    service: ProviderService, backend: CountingBackend
) -> None:
    refused: list[Exception] = []

    def save() -> None:
        try:
            service.save("one", {"api_key": SECRET})
        except Exception as error:
            refused.append(error)

    with service.paused():
        thread = threading.Thread(target=save)
        thread.start()
        thread.join(5)
        assert not thread.is_alive()

    assert [type(error) for error in refused] == [DataBeingReplaced]
    assert not backend.items
    service.save("one", {"api_key": SECRET})  # and afterwards it is accepted again
    assert service.status("one").configured


def test_pausing_waits_for_a_save_under_way(
    service: ProviderService, backend: CountingBackend
) -> None:
    writing, release, paused = threading.Event(), threading.Event(), threading.Event()
    write = backend.set

    def slow(name: str, value: str) -> None:
        writing.set()
        assert release.wait(5)
        write(name, value)

    backend.set = slow

    def pause() -> None:
        with service.paused():
            paused.set()

    saving = threading.Thread(target=service.save, args=("one", {"api_key": SECRET}))
    saving.start()
    assert writing.wait(5)
    pausing = threading.Thread(target=pause)
    pausing.start()

    assert not paused.wait(0.2)
    release.set()
    saving.join(5)
    pausing.join(5)
    assert paused.is_set()
