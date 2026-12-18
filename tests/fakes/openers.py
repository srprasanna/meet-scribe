"""A recording `UrlOpener` for tests."""


class FakeUrlOpener:
    def __init__(self, error: BaseException | None = None) -> None:
        self.urls: list[str] = []
        self.error = error

    def open(self, url: str) -> None:
        self.urls.append(url)
        if self.error is not None:
            raise self.error
