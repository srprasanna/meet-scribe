import json
import platform
import sysconfig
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
    assert set(info) == {
        "app_version",
        "os",
        "app_architecture",
        "computer_architecture",
        "install_type",
        "core_status",
    }


def x64_python_on(monkeypatch: pytest.MonkeyPatch, machine: str) -> None:
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(sysconfig, "get_platform", lambda: "win-amd64")
    monkeypatch.setattr(platform, "machine", lambda: machine)


@pytest.mark.parametrize(
    ("machine", "computer", "in_the_bundle"),
    [("AMD64", "x64", "x64"), ("ARM64", "ARM64", "ARM64"), ("", None, "unknown")],
)
def test_both_architectures_are_reported(
    client_with: ClientWith,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine: str,
    computer: str | None,
    in_the_bundle: str,
) -> None:
    client, _ = client_with(tmp_path / "data")
    x64_python_on(monkeypatch, machine)
    assert client.get("/diagnostics/system").json() == {
        "app_architecture": "x64",
        "computer_architecture": computer,
    }
    out = tmp_path / "out.zip"
    body = {"destination": str(out), "core_status": "ready"}
    assert client.post("/diagnostics/export", json=body).json()["ok"] is True
    with zipfile.ZipFile(out) as bundle:
        info = json.loads(bundle.read("info.json"))
    assert (info["app_architecture"], info["computer_architecture"]) == ("x64", in_the_bundle)


def test_a_native_arm64_build(client_with: ClientWith, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _ = client_with(None)  # no data folder is needed
    x64_python_on(monkeypatch, "ARM64")
    monkeypatch.setattr(sysconfig, "get_platform", lambda: "win-arm64")
    response = client.get("/diagnostics/system")
    assert response.json() == {"app_architecture": "ARM64", "computer_architecture": "ARM64"}


def test_the_system_information_needs_the_token(client_with: ClientWith, tmp_path: Path) -> None:
    client, _ = client_with(tmp_path)
    response = client.get("/diagnostics/system", headers={"Authorization": "Bearer wrong"})
    assert response.status_code == 401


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
