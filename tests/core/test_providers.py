import logging
import threading
from collections.abc import Callable, Mapping
from typing import Any

import pytest

from scribe.core.ports import (
    DataUnavailable,
    StoreAccessFailed,
    StoreError,
    StoreLocked,
    StoreUnavailable,
)
from scribe.core.providers import (
    ConnectionResult,
    MissingFields,
    ProviderService,
    UnknownVendor,
    VendorStatus,
)
from scribe.core.registry import CredentialField, ProviderRegistry, VendorDeclaration
from scribe.logs.redact import Redactor
from scribe.secrets.vault import KeyringVault, SecretRejected, mask
from tests.fakes.credentials import FakeBackend
from tests.fakes.settings import FakeSettings
from tests.fakes.vendor import FakeTester, fake_vendor

VENDOR = "fake-llm"
KEY = "providers.fake-llm"
API_KEY = "provider/fake-llm/api_key"
API_SECRET = "provider/fake-llm/api_secret"
PROXY_KEY = "provider/fake-llm/proxy_key"

FIELDS = (
    CredentialField("api_key", "API key"),
    CredentialField("api_secret", "API secret"),
    CredentialField("proxy_key", "Proxy key", required=False),
    CredentialField("region", "Region", secret=False),
    CredentialField("project", "Project", secret=False, required=False),
)
OLD = {
    "api_key": "old-key-aaaaaaaa",
    "api_secret": "old-secret-bbbbbbbb",
    "proxy_key": "old-proxy-cccccccc",
    "region": "eu",
    "project": "alpha",
}
NEW = {
    "api_key": "new-key-dddddddd",
    "api_secret": "new-secret-eeeeeeee",
    "proxy_key": "new-proxy-ffffffff",
    "region": "us",
    "project": "beta",
}
SECRET_VALUES = [
    values[field] for values in (OLD, NEW) for field in ("api_key", "api_secret", "proxy_key")
]
PASSED = {"status": "ok", "message": "The connection works."}


class Vault(KeyringVault):
    """The real vault over a fake store, recording calls and failing the ones asked for."""

    def __init__(self) -> None:
        self.backend = FakeBackend()
        super().__init__(self.backend, Redactor())
        self.calls: list[tuple[str, str]] = []
        self._failures: dict[tuple[str, str], tuple[int, StoreError]] = {}
        self.before: Callable[[str, str], None] = lambda operation, name: None

    def fail(
        self, operation: str, name: str, *, after: int = 0, error: StoreError | None = None
    ) -> None:
        """Make every such call fail once `after` of them have succeeded."""
        error = error or StoreAccessFailed("The credential store failed.")
        self._failures[operation, name] = (after, error)

    def recover(self) -> None:
        self._failures.clear()

    def _call(self, operation: str, name: str) -> None:
        self.before(operation, name)
        self.calls.append((operation, name))
        if (operation, name) in self._failures:
            left, error = self._failures[operation, name]
            if not left:
                raise error
            self._failures[operation, name] = (left - 1, error)

    def save(self, name: str, secret: str) -> None:
        self._call("save", name)
        super().save(name, secret)

    def read(self, name: str) -> str | None:
        self._call("read", name)
        return super().read(name)

    def remove(self, name: str) -> None:
        self._call("remove", name)
        super().remove(name)


class Settings(FakeSettings):
    def __init__(self) -> None:
        super().__init__()
        self.read_error: Exception | None = None
        self.write_error: Exception | None = None
        self.delete_error: Exception | None = None

    def get(self, key: str) -> Any | None:
        if self.read_error:
            raise self.read_error
        return super().get(key)

    def set(self, key: str, value: Any) -> None:
        if self.write_error:
            raise self.write_error
        super().set(key, value)

    def delete(self, key: str) -> None:
        if self.delete_error:
            raise self.delete_error
        super().delete(key)


class Setup:
    def __init__(self, vendor: VendorDeclaration) -> None:
        self.vault = Vault()
        self.settings = Settings()
        self.service = ProviderService(ProviderRegistry([vendor]), self.vault, self.settings)

    def status(self) -> VendorStatus:
        return self.service.status(VENDOR)

    def save(self, values: Mapping[str, str]) -> None:
        self.service.save(VENDOR, values)

    def remove(self) -> None:
        self.service.remove(VENDOR)

    def stored(self) -> dict[str, str | None]:
        self.vault.recover()
        return {
            field: self.vault.read(f"provider/{VENDOR}/{field}")
            for field in ("api_key", "api_secret", "proxy_key")
        }

    def record_test_result(self) -> None:
        record = self.settings.get(KEY)
        assert record is not None
        self.settings.set(KEY, {**record, "test": PASSED})


NOTHING = {"api_key": None, "api_secret": None, "proxy_key": None}


def secrets_of(values: Mapping[str, str]) -> dict[str, str]:
    return {field: values[field] for field in ("api_key", "api_secret", "proxy_key")}


@pytest.fixture
def setup() -> Setup:
    return Setup(fake_vendor(fields=FIELDS))


@pytest.fixture
def configured(setup: Setup) -> Setup:
    setup.save(OLD)
    setup.record_test_result()
    setup.vault.calls.clear()
    return setup


def assert_old_kept(setup: Setup) -> None:
    assert setup.stored() == secrets_of(OLD)
    status = setup.status()
    assert status.configured
    assert status.values == {"region": "eu", "project": "alpha"}
    assert status.test == ConnectionResult("ok", "The connection works.")


def assert_not_configured_and_empty(setup: Setup) -> None:
    assert setup.status() == VendorStatus(False, {}, {}, None)
    assert setup.stored() == NOTHING
    assert setup.settings.items == {}
    assert not set(SECRET_VALUES) & set(setup.vault.backend.items.values())


# Saving


def test_saving_configures_the_vendor_without_contacting_it() -> None:
    tester = FakeTester()
    setup = Setup(fake_vendor(fields=FIELDS, tester=tester))

    setup.save(OLD)

    assert setup.status() == VendorStatus(
        configured=True,
        values={"region": "eu", "project": "alpha"},
        masked={field: mask(value) for field, value in secrets_of(OLD).items()},
        test=None,
    )
    assert setup.stored() == secrets_of(OLD)
    assert tester.calls == []


def test_settings_never_hold_a_secret(configured: Setup) -> None:
    text = "".join(configured.settings.items.values())

    assert not [value for value in SECRET_VALUES if value in text]


@pytest.mark.parametrize("blank", ["", "  \n"])
def test_a_missing_required_value_is_identified_and_nothing_is_saved(
    setup: Setup, blank: str
) -> None:
    with pytest.raises(MissingFields) as raised:
        setup.save(OLD | {"api_key": blank})

    assert raised.value.fields == ["api_key"]
    assert setup.vault.calls == []
    assert setup.vault.backend.items == {}
    assert setup.settings.items == {}


def test_every_missing_value_is_listed_and_none_is_in_the_message(setup: Setup) -> None:
    with pytest.raises(MissingFields) as raised:
        setup.save({"api_secret": OLD["api_secret"]})

    assert raised.value.fields == ["api_key", "region"]
    assert OLD["api_secret"] not in f"{raised.value!r} {raised.value}"


def test_a_value_the_vendor_does_not_declare_is_not_kept(setup: Setup) -> None:
    setup.save(OLD | {"other": "undeclared-value"})

    assert "undeclared-value" not in str(setup.settings.items)
    assert "undeclared-value" not in str(setup.vault.backend.items)


def test_an_unknown_vendor_is_refused(setup: Setup) -> None:
    for call in (
        lambda: setup.service.save("nobody", OLD),
        lambda: setup.service.remove("nobody"),
        lambda: setup.service.status("nobody"),
    ):
        with pytest.raises(UnknownVendor):
            call()
    assert setup.vault.calls == []


def test_a_vendor_with_only_optional_values_is_configured_once_saved() -> None:
    setup = Setup(fake_vendor(fields=(CredentialField("api_key", "API key", required=False),)))
    assert not setup.status().configured

    setup.save({})

    assert setup.status() == VendorStatus(True, {}, {}, None)


# Replacing


def test_replacing_uses_the_new_values_and_forgets_the_test_result(configured: Setup) -> None:
    configured.save(NEW)

    assert configured.stored() == secrets_of(NEW)
    status = configured.status()
    assert status.values == {"region": "us", "project": "beta"}
    assert status.test is None


def test_an_optional_value_left_blank_on_replacing_is_removed(configured: Setup) -> None:
    configured.save({field: NEW[field] for field in ("api_key", "api_secret", "region")})

    assert configured.stored() == secrets_of(NEW) | {"proxy_key": None}
    status = configured.status()
    assert status.values == {"region": "us"}
    assert set(status.masked) == {"api_key", "api_secret"}


# Failures while saving


def test_a_new_vendor_stays_unconfigured_when_a_secret_cannot_be_stored(setup: Setup) -> None:
    setup.vault.fail("save", API_SECRET)

    with pytest.raises(StoreAccessFailed):
        setup.save(NEW)

    assert_not_configured_and_empty(setup)


@pytest.mark.parametrize("name", [API_KEY, API_SECRET, PROXY_KEY])
def test_the_old_values_are_kept_when_a_secret_cannot_be_stored(
    configured: Setup, name: str, caplog: pytest.LogCaptureFixture
) -> None:
    configured.vault.fail("save", name)

    with pytest.raises(StoreAccessFailed):
        configured.save(NEW)

    assert_old_kept(configured)
    assert caplog.records == []


def test_a_real_store_failure_partway_keeps_the_old_values(configured: Setup) -> None:
    configured.vault.backend.fail_next_write(8)

    with pytest.raises(StoreAccessFailed):
        configured.save(NEW)

    assert_old_kept(configured)


def test_a_secret_that_is_too_long_keeps_the_old_values(configured: Setup) -> None:
    with pytest.raises(SecretRejected) as raised:
        configured.save(NEW | {"api_secret": "x" * (16 * 1024 + 1)})

    assert "xxxx" not in str(raised.value)
    assert_old_kept(configured)


def test_a_failed_removal_of_a_blank_optional_secret_keeps_the_old_values(
    configured: Setup,
) -> None:
    configured.vault.fail("remove", PROXY_KEY)

    with pytest.raises(StoreAccessFailed):
        configured.save(NEW | {"proxy_key": ""})

    assert_old_kept(configured)


@pytest.mark.parametrize("error", [DataUnavailable("The data cannot be used."), OSError("full")])
def test_a_new_vendor_leaves_no_secrets_when_settings_cannot_be_written(
    setup: Setup, error: Exception
) -> None:
    setup.settings.write_error = error

    with pytest.raises(type(error)):
        setup.save(NEW)

    assert_not_configured_and_empty(setup)


@pytest.mark.parametrize("error", [DataUnavailable("The data cannot be used."), OSError("full")])
def test_the_old_values_are_kept_when_settings_cannot_be_written(
    configured: Setup, error: Exception
) -> None:
    configured.settings.write_error = error

    with pytest.raises(type(error)):
        configured.save(NEW)

    configured.settings.write_error = None
    assert_old_kept(configured)


def test_nothing_is_written_to_the_vault_when_the_data_cannot_be_used(setup: Setup) -> None:
    setup.settings.read_error = DataUnavailable("The data cannot be used.")

    with pytest.raises(DataUnavailable):
        setup.save(NEW)

    assert setup.vault.calls == []


def test_nothing_is_changed_when_an_old_secret_cannot_be_read(configured: Setup) -> None:
    configured.vault.fail("read", API_SECRET, error=StoreLocked("The keyring is locked."))

    with pytest.raises(StoreLocked):
        configured.save(NEW)

    assert {operation for operation, _ in configured.vault.calls} == {"read"}
    assert_old_kept(configured)


def test_a_new_vendor_is_not_configured_when_undoing_fails_too(
    setup: Setup, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    setup.vault.fail("save", API_SECRET, error=StoreLocked("The keyring is locked."))
    setup.vault.fail("remove", API_KEY)

    with pytest.raises(StoreLocked):
        setup.save(NEW)

    setup.vault.recover()
    assert not setup.status().configured
    assert setup.settings.items == {}
    assert "could not all be restored" in caplog.text
    assert not [value for value in SECRET_VALUES if value in caplog.text]


def test_the_test_result_is_dropped_when_undoing_fails(configured: Setup) -> None:
    configured.vault.fail("save", API_KEY, after=1)  # the new one is saved, the old one not
    configured.vault.fail("save", API_SECRET)

    with pytest.raises(StoreAccessFailed):
        configured.save(NEW)

    configured.vault.recover()
    status = configured.status()
    assert status.test is None
    assert status.values == {"region": "eu", "project": "alpha"}


def test_one_failure_to_undo_does_not_stop_the_rest(configured: Setup) -> None:
    configured.vault.fail("save", API_KEY, after=1)
    configured.vault.fail("save", PROXY_KEY)

    with pytest.raises(StoreAccessFailed):
        configured.save(NEW)

    assert configured.stored()["api_secret"] == OLD["api_secret"]


# Removing


def test_removing_deletes_the_secrets_and_the_settings(configured: Setup) -> None:
    configured.remove()

    assert configured.status() == VendorStatus(False, {}, {}, None)
    assert configured.stored() == NOTHING
    assert configured.settings.items == {}
    assert not set(SECRET_VALUES) & set(configured.vault.backend.items.values())


def test_removing_reads_no_secret(configured: Setup) -> None:
    configured.remove()

    assert {operation for operation, _ in configured.vault.calls} == {"remove"}


@pytest.mark.parametrize("name", [API_KEY, API_SECRET, PROXY_KEY])
def test_a_failed_removal_leaves_the_vendor_configured(configured: Setup, name: str) -> None:
    configured.vault.fail("remove", name)

    with pytest.raises(StoreAccessFailed):
        configured.remove()

    configured.vault.recover()
    assert configured.status().configured
    configured.remove()
    assert not configured.status().configured
    assert configured.stored() == NOTHING


def test_a_removal_that_cannot_delete_the_settings_leaves_the_vendor_configured(
    configured: Setup,
) -> None:
    configured.settings.delete_error = OSError("full")

    with pytest.raises(OSError):
        configured.remove()

    status = configured.status()
    assert status.configured
    assert status.test is None


def test_saving_after_a_failed_removal_needs_every_secret_again(configured: Setup) -> None:
    configured.vault.fail("remove", API_SECRET)
    with pytest.raises(StoreAccessFailed):
        configured.remove()
    configured.vault.recover()

    configured.save(NEW)
    configured.vault.remove(API_KEY)

    assert not configured.status().configured


def test_a_removal_that_deleted_nothing_changes_nothing(configured: Setup) -> None:
    configured.vault.fail("remove", API_KEY, error=StoreLocked("The keyring is locked."))
    before = dict(configured.settings.items)

    with pytest.raises(StoreLocked):
        configured.remove()

    assert configured.settings.items == before


def test_nothing_is_removed_when_the_data_cannot_be_used(configured: Setup) -> None:
    configured.settings.write_error = DataUnavailable("The data cannot be used.")

    with pytest.raises(DataUnavailable):
        configured.remove()

    assert configured.vault.calls == []


def test_secrets_left_without_settings_are_removed(setup: Setup) -> None:
    setup.vault.save(API_KEY, OLD["api_key"])

    setup.remove()

    assert setup.stored() == NOTHING


def test_a_failed_removal_does_not_configure_an_unsaved_vendor(setup: Setup) -> None:
    setup.vault.fail("remove", API_KEY)

    with pytest.raises(StoreAccessFailed):
        setup.remove()

    assert setup.settings.items == {}


# Status


def test_a_secret_deleted_outside_the_app_is_not_configured(configured: Setup) -> None:
    configured.vault.remove(API_KEY)

    status = configured.status()

    assert not status.configured
    assert set(status.masked) == {"api_secret", "proxy_key"}
    assert status.test is None
    assert status.values == {"region": "eu", "project": "alpha"}


def test_a_secret_without_settings_is_not_configured(setup: Setup) -> None:
    setup.vault.save(API_KEY, OLD["api_key"])
    setup.vault.calls.clear()

    assert setup.status() == VendorStatus(False, {}, {}, None)
    assert setup.vault.calls == []


@pytest.mark.parametrize(
    "error", [StoreLocked("The keyring is locked."), StoreUnavailable("There is no store.")]
)
def test_a_locked_or_missing_store_leaves_the_vendor_configured_and_is_asked_once(
    configured: Setup, error: StoreError
) -> None:
    configured.vault.fail("read", API_KEY, error=error)

    status = configured.status()

    assert status.configured
    assert status.masked == {"api_key": None, "api_secret": None, "proxy_key": None}
    assert configured.vault.calls == [("read", API_KEY)]


def test_one_unreadable_secret_does_not_hide_the_others(configured: Setup) -> None:
    configured.vault.fail("read", API_KEY)

    status = configured.status()

    assert status.configured
    assert status.masked == {
        "api_key": None,
        "api_secret": mask(OLD["api_secret"]),
        "proxy_key": mask(OLD["proxy_key"]),
    }


def test_only_the_saved_secrets_are_read(setup: Setup) -> None:
    setup.save(OLD | {"proxy_key": ""})
    setup.vault.calls.clear()

    setup.status()

    assert setup.vault.calls == [("read", API_KEY), ("read", API_SECRET)]


def test_a_required_value_the_vendor_has_since_added_is_not_configured(
    configured: Setup,
) -> None:
    vendor = fake_vendor(fields=(*FIELDS, CredentialField("added", "Added")))
    service = ProviderService(ProviderRegistry([vendor]), configured.vault, configured.settings)

    assert not service.status(VENDOR).configured


# Concurrency


@pytest.mark.parametrize("other", ["status", "remove", "save"])
def test_operations_on_a_vendor_wait_for_a_save_to_finish(configured: Setup, other: str) -> None:
    halfway, resume = threading.Event(), threading.Event()

    def pause(operation: str, name: str) -> None:
        if (operation, name) == ("save", API_SECRET) and not halfway.is_set():
            halfway.set()
            assert resume.wait(5)

    configured.vault.before = pause
    seen: list[VendorStatus] = []
    action: Callable[[], None] = {
        "status": lambda: seen.append(configured.status()),
        "remove": configured.remove,
        "save": lambda: configured.save(OLD),
    }[other]
    saving = threading.Thread(target=configured.save, args=(NEW,))
    waiting = threading.Thread(target=action)
    saving.start()
    assert halfway.wait(5)

    waiting.start()
    waiting.join(0.2)
    blocked = waiting.is_alive()
    resume.set()
    saving.join(5)
    waiting.join(5)

    assert blocked
    if other == "status":
        assert seen[0].values == {"region": "us", "project": "beta"}
        assert seen[0].masked == {field: mask(value) for field, value in secrets_of(NEW).items()}
    elif other == "remove":
        assert_not_configured_and_empty(configured)
    else:
        assert configured.stored() == secrets_of(OLD)
        assert configured.status().values == {"region": "eu", "project": "alpha"}
