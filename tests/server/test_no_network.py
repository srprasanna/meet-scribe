"""Normal use opens no connection beyond this computer (diagnostics: No telemetry)."""

import contextlib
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


_LOOPBACK_NAMES = {"localhost", "testserver"}


def _loopback_host(host: object) -> bool:
    text = str(host).split("%")[0]
    try:
        return ipaddress.ip_address(text).is_loopback
    except ValueError:
        return text in _LOOPBACK_NAMES


@contextlib.contextmanager
def _guard() -> Iterator[list[object]]:
    """Fails on exit if anything tried a non-loopback connection or lookup, even if the code
    under test swallowed the error it was given.
    """
    violations: list[object] = []
    real_connect = socket.socket.connect
    real_lookup = socket.getaddrinfo

    def connect(self: socket.socket, address: Any) -> None:
        if isinstance(address, tuple) and address and not _loopback_host(address[0]):  # pyright: ignore[reportUnknownArgumentType]
            violations.append(address)
            raise OSError(f"outbound connection to {address!r}")
        real_connect(self, address)

    def lookup(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host is not None and not _loopback_host(host):
            violations.append(host)
            raise OSError(f"lookup of {host!r}")
        return real_lookup(host, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(socket.socket, "connect", connect)
        patch.setattr(socket.socket, "connect_ex", lambda self, address: connect(self, address))
        patch.setattr(socket, "getaddrinfo", lookup)
        yield violations
    assert violations == [], f"outbound network use: {violations}"


@pytest.fixture
def loopback_only() -> Iterator[list[object]]:
    with _guard() as violations:
        yield violations


def test_the_guard_fails_even_when_the_error_is_swallowed() -> None:
    with pytest.raises(AssertionError), _guard():
        try:
            with socket.socket() as sock:
                sock.connect(("93.184.216.34", 80))
        except Exception:
            pass


def test_the_guard_fails_on_a_lookup_that_is_swallowed() -> None:
    with pytest.raises(AssertionError), _guard(), contextlib.suppress(Exception):
        socket.getaddrinfo("example.com", 443)


def test_the_guard_allows_loopback() -> None:
    with _guard() as violations, socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        with socket.socket() as client:
            client.connect(sock.getsockname())
        socket.getaddrinfo("localhost", 80)
    assert violations == []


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
