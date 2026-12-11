import pytest
from fastapi.testclient import TestClient

import scribe
from scribe.core.datadir import InstallType
from scribe.server.app import allowed_origins_for, create_app

TOKEN = "test-token"


def client() -> TestClient:
    return TestClient(create_app(TOKEN))


def test_health_requires_token() -> None:
    assert client().get("/health").status_code == 401


def test_health_with_token() -> None:
    r = client().get("/health", headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "version": scribe.__version__}


def test_cors_preflight_from_tauri_origin_is_allowed() -> None:
    r = client().options(
        "/health",
        headers={
            "Origin": "tauri://localhost",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization",
        },
    )
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == "tauri://localhost"


def test_unknown_origin_gets_no_cors_grant() -> None:
    r = client().get(
        "/health", headers={"Authorization": f"Bearer {TOKEN}", "Origin": "https://evil.example"}
    )
    assert "access-control-allow-origin" not in r.headers


def preflight(app_client: TestClient, origin: str) -> str | None:
    r = app_client.options(
        "/health",
        headers={"Origin": origin, "Access-Control-Request-Method": "GET"},
    )
    return r.headers.get("access-control-allow-origin")


def test_the_vite_dev_origin_is_not_allowed_by_default() -> None:
    assert preflight(client(), "http://localhost:5173") is None


@pytest.mark.parametrize("install_type", ["nsis", "msi", "appimage", "deb"])
def test_release_installs_do_not_allow_the_dev_origin(install_type: InstallType) -> None:
    app_client = TestClient(create_app(TOKEN, allowed_origins=allowed_origins_for(install_type)))
    assert preflight(app_client, "http://localhost:5173") is None
    assert preflight(app_client, "tauri://localhost") == "tauri://localhost"


def test_an_unknown_install_is_a_dev_run_and_allows_the_dev_origin() -> None:
    app_client = TestClient(create_app(TOKEN, allowed_origins=allowed_origins_for("unknown")))
    assert preflight(app_client, "http://localhost:5173") == "http://localhost:5173"


def test_a_non_ascii_authorization_is_refused_not_an_error() -> None:
    r = client().get("/health", headers={b"authorization": "Bearer tökén".encode()})
    assert r.status_code == 401


def test_a_non_ascii_token_is_still_compared() -> None:
    c = TestClient(create_app("tökén"))
    assert c.get("/health", headers={b"authorization": "Bearer tökén".encode()}).status_code == 200
    assert c.get("/health", headers={b"authorization": b"Bearer token"}).status_code == 401
