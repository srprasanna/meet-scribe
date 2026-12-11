from pathlib import Path

from tests.server.conftest import ClientWith


class FakeOpener:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.opened: list[Path] = []

    def open(self, path: Path) -> None:
        if self.fail:
            raise OSError("no file manager")
        self.opened.append(path)


def test_opens_the_log_folder(client_with: ClientWith, tmp_path: Path) -> None:
    opener = FakeOpener()
    client, _ = client_with(tmp_path, opener=opener)
    response = client.post("/diagnostics/open-logs")
    assert response.json() == {"opened": True, "path": str(tmp_path / "logs")}
    assert opener.opened == [tmp_path / "logs"]


def test_failure_returns_the_path(client_with: ClientWith, tmp_path: Path) -> None:
    client, _ = client_with(tmp_path, opener=FakeOpener(fail=True))
    response = client.post("/diagnostics/open-logs")
    assert response.status_code == 200
    assert response.json() == {"opened": False, "path": str(tmp_path / "logs")}


def test_no_data_folder(client_with: ClientWith) -> None:
    opener = FakeOpener()
    client, _ = client_with(None, opener=opener)
    assert client.post("/diagnostics/open-logs").status_code == 503
    assert opener.opened == []
