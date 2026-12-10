"""No test here touches a real credential store: every backend is a stub or is never called."""

import traceback
from types import SimpleNamespace

import keyring
import keyring.errors
import pytest
from keyring.backends import SecretService, Windows

from scribe.core.ports import StoreAccessFailed, StoreLocked, StoreUnavailable
from scribe.secrets.keyring_backend import KeyringBackend
from tests.fakes.credentials import FakeBackend

SECRET = "hunter2hunter2"


class Stub:
    def __init__(
        self,
        get_raises: Exception | None = None,
        set_raises: Exception | None = None,
        delete_raises: Exception | None = None,
    ) -> None:
        self.items: dict[tuple[str, str], str] = {}
        self.get_raises = get_raises
        self.set_raises = set_raises
        self.delete_raises = delete_raises

    def get_password(self, service: str, username: str) -> str | None:
        if self.get_raises:
            raise self.get_raises
        return self.items.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        if self.set_raises:
            raise self.set_raises
        self.items[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        if self.delete_raises:
            raise self.delete_raises
        del self.items[(service, username)]


def no_store():
    raise RuntimeError("no D-Bus service")


def test_linux_without_secret_service():
    problem = KeyringBackend("linux", no_store).problem()
    assert problem is not None
    assert "Secret Service" in problem and "GNOME Keyring" in problem and "KWallet" in problem


def test_windows_unavailable_message():
    def none():
        raise ImportError

    problem = KeyringBackend("win32", none).problem()
    assert problem is not None and "Windows Credential Manager is unavailable" in problem


def test_other_platform_has_no_store():
    assert KeyringBackend("darwin").problem() is not None


def test_usable_store_has_no_problem():
    assert KeyringBackend("linux", Stub).problem() is None


@pytest.mark.parametrize("platform", ["win32", "linux", "darwin"])
def test_operations_without_a_store_are_refused(platform: str):
    backend = KeyringBackend(platform, no_store)
    for operation in (
        lambda: backend.get("n"),
        lambda: backend.set("n", SECRET),
        lambda: backend.delete("n"),
    ):
        with pytest.raises(StoreUnavailable) as e:
            operation()
        assert str(e.value) == backend.problem()


def test_entry_naming_round_trip():
    stub = Stub()
    backend = KeyringBackend("linux", lambda: stub)
    backend.set("openai", SECRET)
    assert stub.items == {("MeetScribe/openai", "meet-scribe"): SECRET}
    assert backend.get("openai") == SECRET
    backend.delete("openai")
    assert stub.items == {}
    assert backend.get("openai") is None


def test_deleting_an_absent_entry_is_not_an_error():
    stub = Stub(delete_raises=keyring.errors.PasswordDeleteError("No such password!"))
    KeyringBackend("linux", lambda: stub).delete("n")


def test_backend_is_built_afresh_for_every_call():
    stubs = [Stub(get_raises=keyring.errors.KeyringLocked("x")), Stub()]
    backend = KeyringBackend("linux", lambda: stubs.pop(0))
    with pytest.raises(StoreLocked):
        backend.get("n")
    assert backend.get("n") is None


def test_locked_is_distinct():
    stub = Stub(get_raises=keyring.errors.KeyringLocked("x"))
    with pytest.raises(StoreLocked, match="locked"):
        KeyringBackend("linux", lambda: stub).get("n")


@pytest.mark.parametrize("name", ["LockedException", "PromptDismissedException"])
def test_secret_service_lock_errors_are_locked(name: str):
    # secretstorage is Linux-only, and keyring lets these two through unwrapped.
    error = type(name, (Exception,), {})
    stub = Stub(delete_raises=error("x"))
    with pytest.raises(StoreLocked):
        KeyringBackend("linux", lambda: stub).delete("n")


@pytest.mark.parametrize(
    ("operation", "message"),
    [
        ("get", "could not be read"),
        ("set", "could not be saved"),
        ("delete", "could not be removed"),
    ],
)
def test_other_errors_hide_details(operation: str, message: str):
    error = OSError(f"value={SECRET}")
    stub = Stub(get_raises=error, set_raises=error, delete_raises=error)
    backend = KeyringBackend("win32", lambda: stub)
    args = ("n", SECRET) if operation == "set" else ("n",)
    with pytest.raises(StoreAccessFailed, match=message) as e:
        getattr(backend, operation)(*args)
    assert e.value.__cause__ is None and e.value.__context__ is None
    assert SECRET not in "".join(traceback.format_exception(e.value))


# The default factory, with the OS libraries underneath keyring replaced.


@pytest.fixture(autouse=True)
def never_autoselect(monkeypatch: pytest.MonkeyPatch):
    """keyring.get_keyring() could hand out a plaintext backend, so it must never be used."""

    def forbidden(*_: object) -> None:
        raise AssertionError("automatic backend selection was used")

    for name in ("get_keyring", "get_password", "set_password", "delete_password"):
        monkeypatch.setattr(keyring, name, forbidden)
        monkeypatch.setattr(keyring.core, name, forbidden)


class _SecretStorageError(Exception):
    pass


def fake_secretstorage(monkeypatch: pytest.MonkeyPatch, *, running: bool, bus: bool = True):
    """Only the availability calls exist: touching a collection (which can prompt) would fail."""

    def dbus_init():
        if not bus:
            raise _SecretStorageError("Environment variable DBUS_SESSION_BUS_ADDRESS is unset")
        return SimpleNamespace(close=lambda: None)

    module = SimpleNamespace(
        __name__="secretstorage",
        __version_tuple__=(3, 5, 0),
        dbus_init=dbus_init,
        check_service_availability=lambda _: running,
    )
    exceptions = SimpleNamespace(SecretStorageException=_SecretStorageError)
    monkeypatch.setattr(SecretService, "secretstorage", module, raising=False)
    monkeypatch.setattr(SecretService, "exceptions", exceptions, raising=False)


@pytest.mark.parametrize(("running", "bus"), [(False, True), (False, False)])
def test_default_linux_store_is_probed(monkeypatch: pytest.MonkeyPatch, running: bool, bus: bool):
    fake_secretstorage(monkeypatch, running=running, bus=bus)
    backend = KeyringBackend("linux")
    assert "Secret Service" in (backend.problem() or "")
    with pytest.raises(StoreUnavailable):
        backend.set("n", SECRET)


def test_default_linux_store_available_without_opening_it(monkeypatch: pytest.MonkeyPatch):
    fake_secretstorage(monkeypatch, running=True)
    assert KeyringBackend("linux").problem() is None


def test_default_windows_store_needs_its_library(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(Windows, "missing_deps", True)
    assert "unavailable" in (KeyringBackend("win32").problem() or "")
    monkeypatch.setattr(Windows, "missing_deps", False)
    assert KeyringBackend("win32").problem() is None


# The fake used by later tasks.


def test_fake_rejects_values_over_its_limit():
    fake = FakeBackend(limit=4)
    fake.set("n", "abcd")
    with pytest.raises(StoreAccessFailed):
        fake.set("n", "abcde")
    assert fake.items == {"n": "abcd"}


def test_fake_fails_the_nth_following_write_once():
    fake = FakeBackend()
    fake.set("a", "1")
    fake.fail_next_write(2)
    fake.set("b", "2")
    with pytest.raises(StoreAccessFailed):
        fake.set("c", "3")
    fake.set("c", "3")
    assert fake.items == {"a": "1", "b": "2", "c": "3"}


def test_fake_unavailable_and_error():
    fake = FakeBackend()
    fake.delete("absent")
    fake.unavailable = "no store"
    assert fake.problem() == "no store"
    with pytest.raises(StoreUnavailable):
        fake.get("n")
    fake.unavailable = None
    fake.error = StoreLocked("locked")
    with pytest.raises(StoreLocked):
        fake.set("n", "v")
    assert fake.items == {}
