"""Normal use opens no connection beyond this computer (diagnostics: No telemetry)."""

import ipaddress
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.server.conftest import ClientWith


class _Opener:
    """Never a real file manager."""

    def open(self, path: Path) -> None:
        pass


def _is_loopback(address: object) -> bool:
    if not isinstance(address, tuple) or not address:
        return True  # a Unix socket path
    host = address[0]  # pyright: ignore[reportUnknownVariableType]
    try:
        return ipaddress.ip_address(str(host).split("%")[0]).is_loopback  # pyright: ignore[reportUnknownArgumentType]
    except ValueError:
        return str(host) == "localhost"


@pytest.fixture
def loopback_only(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[object]]:
    attempts: list[object] = []
    real = socket.socket.connect

    def connect(self: socket.socket, address: Any) -> None:
        attempts.append(address)
        if not _is_loopback(address):
            raise AssertionError(f"outbound connection to {address!r}")
        real(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", lambda self, address: connect(self, address))
    yield attempts


def test_the_guard_refuses_outside_addresses(loopback_only: list[object]) -> None:
    with pytest.raises(AssertionError), socket.socket() as sock:
        sock.connect(("93.184.216.34", 80))


def test_startup_and_settings_use_no_network(
    loopback_only: list[object], client_with: ClientWith, tmp_path: Path
) -> None:
    client, services = client_with(tmp_path / "data", opener=_Opener())
    assert services.paths
    assert client.get("/data").status_code == 200
    assert client.get("/providers").status_code == 200
    assert client.get("/onboarding").status_code == 200
    assert client.put("/updates/settings", json={"auto_check": False}).status_code == 204
    assert client.get("/updates/settings").json() == {"auto_check": False}
    step = client.post("/onboarding/steps/credential-store", json={"status": "skipped"})
    assert step.status_code == 200
    assert client.post("/diagnostics/open-logs").json()["opened"] is True
    out = tmp_path / "bundle.zip"
    body = {"destination": str(out), "core_status": "ready"}
    assert client.post("/diagnostics/export", json=body).json()["ok"] is True
