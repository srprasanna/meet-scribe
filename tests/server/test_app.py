from fastapi.testclient import TestClient

import scribe
from scribe.server.app import create_app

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
