import json
import zipfile
from pathlib import Path

import pytest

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


def test_exports_a_bundle(client_with: ClientWith, tmp_path: Path) -> None:
    client, services = client_with(tmp_path / "data")
    assert services.paths
    (services.paths.logs / "core.log").write_text(
        "2026-12-10 09:00:00,100 INFO x kept\n2026-12-10 09:00:00,200 DEBUG x dropped\n", "utf-8"
    )
    out = tmp_path / "out.zip"
    response = client.post(
        "/diagnostics/export", json={"destination": str(out), "core_status": "ready"}
    )
    assert response.json() == {"ok": True, "error": None}
    with zipfile.ZipFile(out) as bundle:
        assert "dropped" not in bundle.read("logs/core.log").decode()
        info = json.loads(bundle.read("info.json"))
    assert info["core_status"] == "ready" and info["install_type"] == "unknown"
    assert set(info) == {"app_version", "os", "install_type", "core_status"}


def test_export_failure_is_reported_without_the_path(
    client_with: ClientWith, tmp_path: Path
) -> None:
    client, _ = client_with(tmp_path / "data")
    out = tmp_path / "missing-folder" / "secret-name.zip"
    response = client.post(
        "/diagnostics/export", json={"destination": str(out), "core_status": "ready"}
    )
    assert response.status_code == 200
    assert response.json()["ok"] is False and "secret-name" not in response.text


@pytest.mark.parametrize(
    "body",
    [
        {"destination": "relative.zip", "core_status": "ready"},
        {"destination": "/a\0b.zip", "core_status": "ready"},
        {"destination": "/ok.zip", "core_status": "x" * 501},
        {"destination": "/ok.zip"},
    ],
)
def test_export_rejects_bad_requests(
    client_with: ClientWith, tmp_path: Path, body: dict[str, str]
) -> None:
    client, _ = client_with(tmp_path)
    assert client.post("/diagnostics/export", json=body).status_code == 422


def test_export_refuses_the_log_folder(client_with: ClientWith, tmp_path: Path) -> None:
    client, services = client_with(tmp_path)
    assert services.paths
    body = {"destination": str(services.paths.logs / "b.zip"), "core_status": "ready"}
    assert client.post("/diagnostics/export", json=body).json()["ok"] is False
    assert not (services.paths.logs / "b.zip").exists()


def test_export_uses_the_services_redactor_and_data_folder(
    client_with: ClientWith, tmp_path: Path
) -> None:
    from scribe.logs.redact import Redactor

    redactor = Redactor()
    redactor.add_secret("route-secret-value")
    client, services = client_with(tmp_path / "data", redactor=redactor)
    assert services.paths
    (services.paths.logs / "core.log").write_text(
        f"2026-12-10 09:00:00,100 INFO x route-secret-value {services.paths.root}/db\n", "utf-8"
    )
    out = tmp_path / "out.zip"
    body = {"destination": str(out), "core_status": "route-secret-value"}
    assert client.post("/diagnostics/export", json=body).json()["ok"] is True
    with zipfile.ZipFile(out) as bundle:
        text = bundle.read("logs/core.log").decode() + bundle.read("info.json").decode()
    assert "route-secret-value" not in text and "<data>/db" in text
