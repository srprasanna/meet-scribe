"""Protocols for every OS-specific or third-party dependency.

Each adapter implements one of these; tests use fakes from tests/fakes.
Add ports here as your OpenSpec changes introduce them.
"""

from typing import Protocol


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
