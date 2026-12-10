"""The OS credential store through `keyring`: Credential Manager or Secret Service only.

`keyring.get_keyring()` is never used, so an installed plaintext backend cannot be picked up.
"""

import sys
from collections.abc import Callable
from contextlib import suppress
from typing import Protocol, cast

from keyring.errors import KeyringLocked, PasswordDeleteError

from scribe.core.ports import StoreAccessFailed, StoreError, StoreLocked, StoreUnavailable

_USERNAME = "meet-scribe"
_LOCKED = "The keyring is locked. Unlock it and try again."
# secretstorage is Linux-only and keyring lets these through, so they are matched by name.
_SECRET_SERVICE_LOCK_ERRORS = ("LockedException", "PromptDismissedException")


class KeyringBackendLike(Protocol):
    def get_password(self, service: str, username: str, /) -> str | None: ...

    def set_password(self, service: str, username: str, password: str, /) -> None: ...

    def delete_password(self, service: str, username: str, /) -> None: ...


def _build_store(platform: str) -> KeyringBackendLike:
    """Build the platform's backend, raising if it cannot work here.

    Constructing a backend class proves nothing; reading `priority` is keyring's own
    viability probe. For Secret Service it only asks D-Bus whether a provider is running
    or activatable, so it opens no collection and cannot cause an unlock prompt.
    """
    if platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring as Store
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
    ) -> None:
        self._platform = platform
        self._factory = factory or (lambda: _build_store(platform))

    def problem(self) -> str | None:
        try:
            self._factory()
        except Exception:
            return self._unavailable_message()
        return None

    def get(self, name: str) -> str | None:
        return self._run(lambda s: s.get_password(_service(name), _USERNAME), "read")

    def set(self, name: str, value: str) -> None:
        self._run(lambda s: s.set_password(_service(name), _USERNAME, value), "saved")

    def delete(self, name: str) -> None:
        def delete(store: KeyringBackendLike) -> None:
            # Both accepted backends raise this only when there is no such entry.
            with suppress(PasswordDeleteError):
                store.delete_password(_service(name), _USERNAME)

        self._run(delete, "removed")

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
                if type(error).__name__ in _SECRET_SERVICE_LOCK_ERRORS:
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


def _service(name: str) -> str:
    return f"MeetScribe/{name}"
