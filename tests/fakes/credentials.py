"""In-memory `CredentialBackend` with the size limit of a Windows credential."""

from scribe.core.ports import StoreAccessFailed, StoreError, StoreUnavailable


class FakeBackend:
    def __init__(self, limit: int = 1280) -> None:
        self.limit = limit
        self.items: dict[str, str] = {}
        self.unavailable: str | None = None
        self.error: StoreError | None = None
        self._writes_until_failure = 0

    def fail_next_write(self, n: int) -> None:
        """Make the n-th following `set` (1 is the next one) fail, once."""
        self._writes_until_failure = n

    def problem(self) -> str | None:
        return self.unavailable

    def get(self, name: str) -> str | None:
        self._check()
        return self.items.get(name)

    def set(self, name: str, value: str) -> None:
        if self._writes_until_failure:
            self._writes_until_failure -= 1
            if not self._writes_until_failure:
                raise StoreAccessFailed("The stored credential could not be saved.")
        self._check()
        if self.size(value) > self.limit:
            raise StoreAccessFailed("The stored credential could not be saved.")
        self.items[name] = value

    def size(self, value: str) -> int:
        return len(value)

    def delete(self, name: str) -> None:
        self._check()
        self.items.pop(name, None)

    def _check(self) -> None:
        if self.unavailable is not None:
            raise StoreUnavailable(self.unavailable)
        if self.error is not None:
            raise self.error


class FakeUtf16Backend(FakeBackend):
    """Counts the limit in UTF-16 code units, as Credential Manager does."""

    def size(self, value: str) -> int:
        return len(value.encode("utf-16-le")) // 2
