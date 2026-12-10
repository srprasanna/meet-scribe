"""The OS credential store through `keyring`: Credential Manager or Secret Service only.

`keyring.get_keyring()` is never used, so an installed plaintext backend cannot be picked up.
"""

import sys
from collections.abc import Callable
from contextlib import suppress
from typing import Protocol, cast

from keyring.backends.Windows import WinVaultKeyring  # importable on every platform
from keyring.errors import InitError, KeyringLocked, PasswordDeleteError

from scribe.core.ports import StoreAccessFailed, StoreError, StoreLocked, StoreUnavailable

_SERVICE = "MeetScribe"
_USERNAME = "meet-scribe"
_PROBE_SERVICE = "MeetScribe/availability-probe"  # only ever read
_LOCKED = "The keyring is locked. Unlock it and try again."
# secretstorage is Linux-only and keyring lets these through, so they are matched by name.
_SECRET_SERVICE_LOCK_ERRORS = ("LockedException", "PromptDismissedException")


class KeyringBackendLike(Protocol):
    def get_password(self, service: str, username: str, /) -> str | None: ...

    def set_password(self, service: str, username: str, password: str, /) -> None: ...

    def delete_password(self, service: str, username: str, /) -> None: ...


class _CredentialManager(WinVaultKeyring):
    """keyring's Windows backend, writing each secret to exactly one entry.

    The inherited `set_password` first copies any existing entry to `{username}@{service}`,
    even for the same username. The replaced secret would stay in the store, and be read
    again if the user removed the visible entry. One write also keeps the old value if it fails.
    """

    def set_password(self, service: str, username: str, password: str) -> None:
        self._set_password(service, username, password)


def _build_store(platform: str) -> KeyringBackendLike:
    """Build the platform's backend, raising if it cannot work here.

    Constructing a backend class proves nothing; reading `priority` is keyring's own
    viability probe. For Secret Service it only asks D-Bus whether a provider is running
    or activatable, so it opens no collection and cannot cause an unlock prompt.
    """
    if platform == "win32":
        Store = _CredentialManager
    elif platform.startswith("linux"):
        from keyring.backends.SecretService import Keyring as Store
    else:
        raise RuntimeError("unsupported platform")
    _ = Store.priority
    # keyring's own annotations for `get_password` are looser than what it returns.
    return cast("KeyringBackendLike", Store())


class KeyringBackend:
    """`CredentialBackend` over the OS store. The store is opened afresh for every call,
    so unlocking or starting it takes effect without a restart.
    """

    def __init__(
        self,
        platform: str = sys.platform,
        factory: Callable[[], KeyringBackendLike] | None = None,
        service: str = _SERVICE,
    ) -> None:
        self._platform = platform
        self._service = service  # entries are `{service}/{name}`
        self._factory = factory or (lambda: _build_store(platform))

    def problem(self) -> str | None:
        try:
            store = self._factory()
            if self._platform == "win32":
                # `priority` only shows that the library loads. Reading an entry that is
                # not there never prompts, and raises if Credential Manager cannot be used.
                # Not done on Linux, where a read can prompt for an unlock.
                store.get_password(_PROBE_SERVICE, _USERNAME)
        except Exception:
            return self._unavailable_message()
        return None

    def get(self, name: str) -> str | None:
        return self._run(lambda s: s.get_password(self._target(name), _USERNAME), "read")

    def set(self, name: str, value: str) -> None:
        self._run(lambda s: s.set_password(self._target(name), _USERNAME, value), "saved")

    def delete(self, name: str) -> None:
        def delete(store: KeyringBackendLike) -> None:
            # Both accepted backends raise this only when there is no such entry.
            with suppress(PasswordDeleteError):
                store.delete_password(self._target(name), _USERNAME)

        self._run(delete, "removed")

    def _target(self, name: str) -> str:
        return f"{self._service}/{name}"

    def _run[T](self, operation: Callable[[KeyringBackendLike], T], done: str) -> T:
        # Errors are raised outside the `except` blocks so that the original, which may
        # quote the secret, is not kept as the new error's cause or context.
        failure: StoreError
        try:
            store = self._factory()
        except Exception:
            failure = StoreUnavailable(self._unavailable_message())
        else:
            try:
                return operation(store)
            except KeyringLocked:
                failure = StoreLocked(_LOCKED)
            except Exception as error:
                # keyring wraps what fails while opening the collection in InitError.
                reason = error.__cause__ if isinstance(error, InitError) else error
                if type(reason).__name__ in _SECRET_SERVICE_LOCK_ERRORS:
                    failure = StoreLocked(_LOCKED)
                else:
                    failure = StoreAccessFailed(f"The stored credential could not be {done}.")
        raise failure from None

    def _unavailable_message(self) -> str:
        if self._platform == "win32":
            return "Windows Credential Manager is unavailable."
        if self._platform.startswith("linux"):
            return (
                "No credential store is available. A Secret Service provider such as "
                "GNOME Keyring or KWallet is required."
            )
        return "There is no supported credential store on this operating system."
