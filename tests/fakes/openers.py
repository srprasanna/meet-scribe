"""A recording `UrlOpener` for tests; it refuses the same URLs the real one does."""

from scribe.system.urlopen import checked_url


class FakeUrlOpener:
    def __init__(self, error: BaseException | None = None) -> None:
        self.urls: list[str] = []
        self.error = error

    def open(self, url: str) -> None:
        checked_url(url)  # ValueError for a refused URL, which is then not recorded
        self.urls.append(url)
        if self.error is not None:
            raise self.error
