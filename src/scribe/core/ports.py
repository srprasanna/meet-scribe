"""Protocols for every OS-specific or third-party dependency.

Each adapter implements one of these; tests use fakes from tests/fakes.
Add ports here as your OpenSpec changes introduce them.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from scribe.core.calendar_types import StoredTokens, VendorProblem


class StoreError(Exception):
    """A credential store operation did not happen. The message is safe to show."""


class StoreUnavailable(StoreError):
    """There is no usable credential store."""


class StoreLocked(StoreError):
    """The credential store is locked and was not unlocked."""


class StoreAccessFailed(StoreError):
    """The credential store denied or failed the operation."""


class CredentialBackend(Protocol):
    """The OS credential store. Operations raise `StoreError`."""

    def problem(self) -> str | None:
        """Say why the store cannot be used, or None when it can. Never prompts."""
        ...

    def get(self, name: str) -> str | None: ...

    def set(self, name: str, value: str) -> None: ...

    def delete(self, name: str) -> None:
        """Remove an entry. An absent entry is not an error."""
        ...


class Vault(Protocol):
    """Secrets by name. Operations raise `StoreError`."""

    def problem(self) -> str | None:
        """Say why the store cannot be used, or None when it can. Never prompts."""
        ...

    def save(self, name: str, secret: str) -> None: ...

    def read(self, name: str) -> str | None:
        """The secret, or None if none is stored."""
        ...

    def remove(self, name: str) -> None:
        """Delete a secret. An absent one is not an error."""
        ...

    def remove_all(self) -> None: ...

    def masked(self, name: str) -> str | None:
        """The stored secret as it may be shown, or None if none is stored."""
        ...


class DataUnavailable(Exception):
    """The app's data cannot be used. The message is safe to show."""


class DataBeingReplaced(Exception):
    """Nothing was saved. The message is safe to show."""

    def __init__(self) -> None:
        super().__init__(
            "Nothing was saved, because your data was being deleted or restored. Try again."
        )


class RecordingState(Protocol):
    """Whether a meeting is being recorded, which some operations must not interrupt."""

    def is_recording(self) -> bool: ...


class NeverRecording:
    """The `RecordingState` of an app that cannot record yet."""

    def is_recording(self) -> bool:
        return False


class SettingsStore(Protocol):
    """Settings by key, with JSON values. Operations raise `DataUnavailable`."""

    def get(self, key: str) -> Any | None:
        """The value, or None if none is stored."""
        ...

    def set(self, key: str, value: Any) -> None: ...

    def delete(self, key: str) -> None:
        """Remove a setting. An absent one is not an error."""
        ...


class CredentialsRejected(Exception):
    """The vendor does not accept the credentials.

    A calendar provider sets `problem` (which says why) and leaves `retry_after` None.
    """

    problem: VendorProblem | None = None
    retry_after: float | None = None


class BuiltinRegistrationMissing(CredentialsRejected):
    """An account uses the built-in app registration and this build has none for its vendor."""

    problem = VendorProblem.ACCESS_REVOKED

    def __init__(self) -> None:
        super().__init__("This build has no built-in registration for this account.")


class VendorUnreachable(Exception):
    """The vendor could not be reached, or did not answer in time.

    A calendar provider sets `problem` and, when the vendor said when to retry, `retry_after`.
    """

    problem: VendorProblem | None = None
    retry_after: float | None = None


class VendorFailed(Exception):
    """The vendor answered with an error that is not about the credentials.

    A calendar provider sets `problem`.
    """

    problem: VendorProblem | None = None
    retry_after: float | None = None


class NotSupported(Exception):
    """The vendor does not declare the capability asked for. The message is safe to show."""

    def __init__(self) -> None:
        super().__init__("This vendor does not support that.")


class AccountSecrets(Protocol):
    """A calendar account's secrets in the vault. Operations raise `StoreError`."""

    def tokens(self, account_id: str) -> StoredTokens | None:
        """The stored tokens, or None when the account has no refresh token."""
        ...

    def save_tokens(self, account_id: str, tokens: StoredTokens) -> None: ...

    def client_secret(self, account_id: str) -> str | None: ...


class AccountVault(AccountSecrets, Protocol):
    """`AccountSecrets` with what connecting and removing an account also need."""

    def save_client_secret(self, account_id: str, secret: str | None) -> None:
        """Store the client secret, or remove it when `secret` is None."""
        ...

    def remove_all(self, account_id: str) -> None:
        """Remove every vault entry of the account. Tries each one, then raises the first error."""
        ...


type ChangeArea = Literal["accounts", "agenda", "rules", "reminders"]


class ChangeNotifier(Protocol):
    """Tells the UI that what the core holds in one area changed (it then reads it again)."""

    def notify(self, area: ChangeArea) -> None: ...


class NullNotifier:
    """A `ChangeNotifier` that tells no one."""

    def notify(self, area: ChangeArea) -> None:
        return None


type RedirectOutcome = Literal["code", "denied", "timeout", "cancelled"]


class RedirectResult(Protocol):
    """How a sign-in redirect ended. `code` is a secret.

    For `denied`: `error` is the redirect's OAuth error code when it is a plain code,
    `error_subcode` a leading vendor detail code of its description (such as `AADSTS65001`) and
    `error_description` the start of that description (vendor text); any may be None. All are
    only handed to the vendor's classification hook: never logged, stored or shown.
    """

    @property
    def outcome(self) -> RedirectOutcome: ...

    @property
    def code(self) -> str | None: ...

    @property
    def error(self) -> str | None: ...

    @property
    def error_subcode(self) -> str | None: ...

    @property
    def error_description(self) -> str | None: ...


class RedirectListener(Protocol):
    """Receives one OAuth redirect on a loopback address (the shell's `LoopbackListener`)."""

    def start(self) -> str:
        """Start listening; return the redirect URI."""
        ...

    def expect_state(self, state: str) -> None:
        """The `state` to accept; until it is set every request is refused."""
        ...

    def wait(self) -> RedirectResult:
        """Block until a result, `cancel()`, `close()` or the deadline; then stop listening."""
        ...

    def cancel(self) -> None: ...

    def close(self) -> None:
        """Stop listening and free the port. Idempotent, safe from any thread."""
        ...


class ConnectionTester(Protocol):
    """Asks one vendor whether it accepts the credentials. Sends no meeting content."""

    def test(self, credentials: Mapping[str, str], timeout: float) -> None:
        """Return if they are accepted, within `timeout` seconds.

        Otherwise raise `CredentialsRejected`, `VendorUnreachable` or `VendorFailed`.
        """
        ...


class FolderOpener(Protocol):
    """Shows a folder in the desktop's file manager."""

    def open(self, path: Path) -> None:
        """Raise `OSError` if the folder could not be opened."""
        ...


class UrlOpener(Protocol):
    """Opens an https URL in the default browser (sign-in, join links, help pages)."""

    def open(self, url: str) -> None:
        """Raise `ValueError` for anything but a plain https URL, `OSError` if it did not open."""
        ...


MAX_NOTIFICATION_ACTIONS = 4


@dataclass(frozen=True)
class NotificationAction:
    id: str
    label: str


@dataclass(frozen=True)
class Notification:
    id: str
    title: str
    body: str
    actions: tuple[NotificationAction, ...] = ()

    def __post_init__(self) -> None:
        if len(self.actions) > MAX_NOTIFICATION_ACTIONS:
            raise ValueError(f"A notification has at most {MAX_NOTIFICATION_ACTIONS} actions")


@dataclass(frozen=True)
class SenderCapabilities:
    available: bool
    actions: bool
    reason: str | None = None


SendResult = Literal["sent", "refused", "unavailable"]


class NotificationSender(Protocol):
    """Shows desktop notifications and reports what the user did with them."""

    def capabilities(self) -> SenderCapabilities: ...

    def send(self, notification: Notification) -> SendResult: ...

    def set_activation_handler(self, handler: Callable[[str, str | None], None]) -> None:
        """`handler(notification_id, action_id)`; `action_id` is None for a body click."""
        ...

    def close(self) -> None: ...


class WatcherUnavailable(Exception):
    """A watcher's platform mechanism is not available. Raised by `start`."""


class PowerWatcher(Protocol):
    """Reports that the machine woke from sleep."""

    def start(self, on_event: Callable[[], None]) -> None:
        """Begin watching. Raises `WatcherUnavailable` when the platform cannot."""
        ...

    def stop(self) -> None: ...


class NetworkWatcher(Protocol):
    """Reports that the network came back or changed."""

    def start(self, on_event: Callable[[], None]) -> None:
        """Begin watching. Raises `WatcherUnavailable` when the platform cannot."""
        ...

    def stop(self) -> None: ...
