import logging
import threading
from collections.abc import Iterator, Mapping

import pytest

from scribe.core.ports import (
    CredentialsRejected,
    DataUnavailable,
    StoreAccessFailed,
    StoreError,
    StoreLocked,
    StoreUnavailable,
    VendorFailed,
    VendorUnreachable,
)
from scribe.core.providers import (
    ConnectionResult,
    NotConfigured,
    ProviderService,
    UnknownVendor,
)
from scribe.core.registry import CredentialField, ProviderRegistry
from tests.core.test_providers import (
    API_KEY,
    API_SECRET,
    FIELDS,
    KEY,
    NEW,
    OLD,
    PROXY_KEY,
    SECRET_VALUES,
    VENDOR,
    Settings,
    Vault,
    secrets_of,
)
from tests.fakes.vendor import FakeTester, fake_vendor

OK = ConnectionResult("ok", "The connection works.")


class HeldTester:
    """Does not answer until released."""

    def __init__(self, outcome: BaseException | None = None) -> None:
        self.outcome = outcome
        self.calls: list[dict[str, str]] = []
        self.threads: list[threading.Thread] = []
        self.started = threading.Semaphore(0)
        self.release = threading.Event()

    def test(self, credentials: Mapping[str, str], timeout: float) -> None:
        self.calls.append(dict(credentials))
        self.threads.append(threading.current_thread())
        self.started.release()
        self.release.wait(10)
        if self.outcome is not None:
            raise self.outcome

    def finish(self) -> None:
        self.release.set()
        for thread in self.threads:
            thread.join(5)


@pytest.fixture
def held() -> Iterator[HeldTester]:
    tester = HeldTester()
    yield tester
    tester.finish()


class Setup:
    def __init__(
        self, tester: FakeTester | HeldTester, timeout: float = 5, *, save: bool = True
    ) -> None:
        self.tester = tester
        self.vault = Vault()
        self.settings = Settings()
        other = fake_vendor(id="other", fields=FIELDS, tester=FakeTester())
        self.service = ProviderService(
            ProviderRegistry([fake_vendor(fields=FIELDS, tester=tester), other]),
            self.vault,
            self.settings,
            timeout,
        )
        if save:
            self.service.save("other", NEW)
            self.service.save(VENDOR, OLD)
            self.vault.calls.clear()

    def test(self) -> ConnectionResult:
        return self.service.test(VENDOR)

    def shown(self) -> ConnectionResult | None:
        return self.service.status(VENDOR).test

    def stored(self) -> dict[str, str | None]:
        self.vault.recover()
        return {
            field: self.vault.read(f"provider/{VENDOR}/{field}")
            for field in ("api_key", "api_secret", "proxy_key")
        }


class BackgroundTest(threading.Thread):
    """A `test` call running beside the test."""

    def __init__(self, setup: Setup) -> None:
        super().__init__(daemon=True)
        self.setup = setup
        self.result: ConnectionResult | None = None
        self.start()

    def run(self) -> None:
        self.result = self.setup.test()


def assert_no_credential(text: str) -> None:
    assert not [value for value in SECRET_VALUES if value in text]


# Outcomes


def test_accepted_credentials_are_reported_and_remembered() -> None:
    setup = Setup(FakeTester())

    assert setup.test() == OK
    assert setup.shown() == OK


def test_the_vendor_is_given_its_own_credentials_and_the_timeout_and_nothing_else() -> None:
    tester = FakeTester()
    setup = Setup(tester, timeout=7)

    setup.test()

    assert tester.calls == [(OLD, 7)]
    assert all(name.startswith(f"provider/{VENDOR}/") for _, name in setup.vault.calls)


def test_the_default_timeout_is_30_seconds() -> None:
    tester = FakeTester()
    vendor = fake_vendor(tester=tester)
    service = ProviderService(ProviderRegistry([vendor]), Vault(), Settings())
    service.save(VENDOR, {"api_key": "some-key-aaaaaaaa"})

    service.test(VENDOR)

    assert tester.calls == [({"api_key": "some-key-aaaaaaaa"}, 30.0)]


def test_an_optional_value_that_was_not_saved_is_not_sent() -> None:
    tester = FakeTester()
    setup = Setup(tester)
    given = {field: OLD[field] for field in ("api_key", "api_secret", "region")}
    setup.service.save(VENDOR, given)

    setup.test()

    assert tester.calls[0][0] == given


FAILURES: list[tuple[BaseException, str]] = [
    (CredentialsRejected(f"bad key {OLD['api_key']}"), "rejected"),
    (VendorUnreachable(f"no route with {OLD['api_key']}"), "unreachable"),
    (VendorFailed(f"500 for {OLD['api_key']}"), "vendorError"),
    (RuntimeError(f"boom {OLD['api_key']}"), "vendorError"),
    (SystemExit(f"exit {OLD['api_secret']}"), "vendorError"),
    (KeyboardInterrupt(OLD["api_secret"]), "vendorError"),
    (GeneratorExit(OLD["api_secret"]), "vendorError"),
]


@pytest.mark.parametrize(("outcome", "status"), FAILURES, ids=lambda v: type(v).__name__)
def test_a_failure_is_reported_without_its_text_and_changes_no_credential(
    outcome: BaseException,
    status: str,
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uncaught: list[object] = []
    monkeypatch.setattr(threading, "excepthook", uncaught.append)
    caplog.set_level(logging.DEBUG)
    setup = Setup(FakeTester(outcome))

    result = setup.test()

    assert result.status == status
    assert result.message
    assert_no_credential(result.message)
    assert setup.shown() == result
    assert setup.stored() == secrets_of(OLD)
    assert uncaught == []
    assert capfd.readouterr() == ("", "")
    assert_no_credential(caplog.text)
    assert all(record.exc_info is None for record in caplog.records)


def test_each_status_has_its_own_message() -> None:
    outcomes = [None, CredentialsRejected(), VendorUnreachable(), VendorFailed()]

    messages = {Setup(FakeTester(outcome)).test().message for outcome in outcomes}

    assert len(messages) == len(outcomes)


# A vendor that does not answer


def test_a_vendor_that_does_not_answer_in_time_is_unreachable(held: HeldTester) -> None:
    setup = Setup(held, timeout=0.05)

    result = setup.test()

    assert result.status == "unreachable"
    assert setup.shown() == result
    assert held.threads[0].is_alive()
    assert held.threads[0].daemon
    held.finish()
    assert setup.shown() == result  # a late answer is not stored over it
    assert setup.stored() == secrets_of(OLD)


def test_tests_that_never_return_do_not_pile_up(held: HeldTester) -> None:
    setup = Setup(held, timeout=0.01)

    results = [setup.test() for _ in range(10)]

    assert len(held.calls) == 3
    assert {result.status for result in results} == {"unreachable"}
    assert "nothing was sent" in results[-1].message


def test_one_vendor_that_never_returns_does_not_stop_another(held: HeldTester) -> None:
    setup = Setup(held, timeout=0.01)
    for _ in range(4):
        setup.test()

    assert setup.service.test("other") == OK


def test_a_vendor_can_be_tested_again_once_earlier_tests_have_ended(held: HeldTester) -> None:
    setup = Setup(held, timeout=0.01)
    for _ in range(3):
        setup.test()
    held.finish()

    assert setup.test() == OK
    assert len(held.calls) == 4


@pytest.mark.parametrize("operation", ["status", "save", "remove"])
def test_other_operations_do_not_wait_for_the_vendor(held: HeldTester, operation: str) -> None:
    setup = Setup(held, timeout=10)
    testing = BackgroundTest(setup)
    assert held.started.acquire(timeout=5)
    action = {
        "status": lambda: setup.service.status(VENDOR),
        "save": lambda: setup.service.save(VENDOR, NEW),
        "remove": lambda: setup.service.remove(VENDOR),
    }[operation]
    other = threading.Thread(target=action, daemon=True)

    other.start()
    other.join(2)

    assert not other.is_alive()
    assert testing.is_alive()
    held.finish()
    testing.join(5)
    assert testing.result == OK


# Credentials that change during a test


@pytest.mark.parametrize("values", [NEW, OLD], ids=["new values", "the same values"])
def test_a_result_is_not_stored_once_the_credentials_are_saved_again(
    held: HeldTester, values: dict[str, str]
) -> None:
    setup = Setup(held)
    testing = BackgroundTest(setup)
    assert held.started.acquire(timeout=5)

    setup.service.save(VENDOR, values)
    held.finish()
    testing.join(5)

    assert testing.result == OK
    assert setup.shown() is None


def test_a_result_is_not_stored_after_removal(held: HeldTester) -> None:
    setup = Setup(held)
    testing = BackgroundTest(setup)
    assert held.started.acquire(timeout=5)

    setup.service.remove(VENDOR)
    held.finish()
    testing.join(5)

    assert testing.result == OK
    assert KEY not in setup.settings.items


def test_a_result_is_not_stored_after_a_removal_that_failed_partway(held: HeldTester) -> None:
    setup = Setup(held)
    testing = BackgroundTest(setup)
    assert held.started.acquire(timeout=5)
    setup.vault.fail("remove", API_SECRET)
    with pytest.raises(StoreAccessFailed):
        setup.service.remove(VENDOR)

    held.finish()
    testing.join(5)

    record = setup.settings.get(KEY)
    assert record is not None
    assert "test" not in record


@pytest.mark.parametrize("change", ["deleted", "replaced"])
def test_a_result_is_not_stored_when_the_settings_change_underneath(
    held: HeldTester, change: str
) -> None:
    """Delete all and restore change the data without going through the service."""
    setup = Setup(held)
    testing = BackgroundTest(setup)
    assert held.started.acquire(timeout=5)

    if change == "deleted":
        setup.settings.delete(KEY)
    else:
        record = setup.settings.get(KEY)
        assert record is not None
        setup.settings.set(KEY, {**record, "values": {"region": "restored"}})
    before = dict(setup.settings.items)
    held.finish()
    testing.join(5)

    assert testing.result == OK
    assert setup.settings.items == before


def test_changing_another_vendor_does_not_discard_the_result(held: HeldTester) -> None:
    setup = Setup(held)
    testing = BackgroundTest(setup)
    assert held.started.acquire(timeout=5)

    setup.service.save("other", OLD)
    setup.service.remove("other")
    held.finish()
    testing.join(5)

    assert setup.shown() == OK


# Data that cannot be used


@pytest.mark.parametrize("operation", ["read", "write"])
@pytest.mark.parametrize("error", [DataUnavailable("The data cannot be used."), OSError("full")])
def test_the_result_is_returned_when_it_cannot_be_stored(
    held: HeldTester, operation: str, error: Exception
) -> None:
    setup = Setup(held)
    testing = BackgroundTest(setup)
    assert held.started.acquire(timeout=5)

    setattr(setup.settings, f"{operation}_error", error)
    held.finish()
    testing.join(5)

    assert testing.result == OK


def test_nothing_is_sent_when_the_data_cannot_be_used() -> None:
    tester = FakeTester()
    setup = Setup(tester)
    setup.settings.read_error = DataUnavailable("The data cannot be used.")

    with pytest.raises(DataUnavailable):
        setup.test()

    assert tester.calls == []
    assert setup.vault.calls == []


# Nothing to send


@pytest.mark.parametrize(
    "error",
    [
        StoreLocked("The keyring is locked."),
        StoreUnavailable("There is no store."),
        StoreAccessFailed("The credential store failed."),
    ],
)
@pytest.mark.parametrize("name", [API_KEY, API_SECRET, PROXY_KEY])
def test_nothing_is_sent_when_a_saved_secret_cannot_be_read(name: str, error: StoreError) -> None:
    tester = FakeTester()
    setup = Setup(tester)
    assert setup.test() == OK
    tester.calls.clear()
    setup.vault.fail("read", name, error=error)
    before = dict(setup.settings.items)

    result = setup.test()

    assert result.status == "unreadable"
    assert "nothing was sent" in result.message
    assert str(error) not in result.message
    assert tester.calls == []
    assert setup.settings.items == before
    assert setup.stored() == secrets_of(OLD)


def test_a_locked_store_is_asked_once() -> None:
    setup = Setup(FakeTester())
    setup.vault.fail("read", API_KEY, error=StoreLocked("The keyring is locked."))

    setup.test()

    assert setup.vault.calls == [("read", API_KEY)]


def test_a_required_secret_that_has_gone_is_unreadable() -> None:
    tester = FakeTester()
    setup = Setup(tester)
    setup.vault.remove(API_SECRET)

    assert setup.test().status == "unreadable"
    assert tester.calls == []


def test_an_optional_secret_that_has_gone_is_left_out() -> None:
    tester = FakeTester()
    setup = Setup(tester)
    setup.vault.remove(PROXY_KEY)

    assert setup.test() == OK
    assert "proxy_key" not in tester.calls[0][0]


def test_nothing_is_sent_while_a_removal_is_unfinished() -> None:
    tester = FakeTester()
    setup = Setup(tester)
    setup.settings.delete_error = OSError("full")
    with pytest.raises(OSError):
        setup.service.remove(VENDOR)
    setup.vault.calls.clear()

    result = setup.test()

    assert result.status == "unreadable"
    assert "Remove" in result.message
    assert tester.calls == []
    assert setup.vault.calls == []


def test_a_vendor_that_was_never_saved_is_not_tested() -> None:
    tester = FakeTester()
    setup = Setup(tester, save=False)
    setup.vault.save(API_KEY, OLD["api_key"])
    setup.vault.calls.clear()

    with pytest.raises(NotConfigured):
        setup.test()

    assert tester.calls == []
    assert setup.vault.calls == []


@pytest.mark.parametrize("secret", [True, False])
def test_a_vendor_missing_a_value_it_has_since_required_is_not_tested(secret: bool) -> None:
    setup = Setup(FakeTester())
    tester = FakeTester()
    vendor = fake_vendor(
        fields=(*FIELDS, CredentialField("added", "Added", secret=secret)), tester=tester
    )
    service = ProviderService(ProviderRegistry([vendor]), setup.vault, setup.settings)

    with pytest.raises(NotConfigured):
        service.test(VENDOR)

    assert tester.calls == []
    assert setup.vault.calls == []


def test_an_unknown_vendor_cannot_be_tested() -> None:
    with pytest.raises(UnknownVendor):
        Setup(FakeTester()).service.test("nobody")
