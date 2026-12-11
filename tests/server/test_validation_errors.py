"""A refused request must not be answered with what it held, which may be a secret."""

from typing import Annotated, Literal

import pytest
from fastapi.testclient import TestClient
from pydantic import AfterValidator, BaseModel, Field, SecretStr

from scribe.server.app import create_app

TOKEN = "test-token"
SECRET = "hunter2hunter2"


def _refuse(value: str) -> str:
    raise ValueError(f"{value} is not accepted")


class _Cat(BaseModel):
    kind: Literal["cat"]


class _Dog(BaseModel):
    kind: Literal["dog"]


class _Body(BaseModel):
    values: dict[str, SecretStr] = {}
    checked: Annotated[str, AfterValidator(_refuse)] | None = None
    pet: Annotated[_Cat | _Dog, Field(discriminator="kind")] | None = None


@pytest.fixture
def client() -> TestClient:
    app = create_app(TOKEN)

    @app.post("/probe")
    def probe(body: _Body) -> None: ...

    return TestClient(app, headers={"Authorization": f"Bearer {TOKEN}"})


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(f'{{"values": "{SECRET}"}}', id="wrong-type"),
        pytest.param(f'{{"values": {{"api_key": ["{SECRET}"]}}}}', id="wrong-item-type"),
        pytest.param(f'"{SECRET}"', id="not-an-object"),
        pytest.param(f'{{"values": {{"api_key": "{SECRET}"', id="not-json"),
        pytest.param(f'{{"checked": "{SECRET}"}}', id="message-of-a-validator"),
        pytest.param(f'{{"pet": {{"kind": "{SECRET}"}}}}', id="unknown-union-tag"),
    ],
)
def test_a_validation_error_does_not_repeat_the_request(client: TestClient, content: str) -> None:
    response = client.post("/probe", content=content, headers={"Content-Type": "application/json"})

    assert response.status_code == 422
    assert SECRET not in response.text
    for error in response.json()["detail"]:
        assert set(error) == {"type", "loc", "msg"}


def test_a_body_that_is_not_declared_as_json_is_not_repeated(client: TestClient) -> None:
    response = client.post("/probe", content=SECRET, headers={"Content-Type": "text/plain"})

    assert response.status_code == 422
    assert SECRET not in response.text


def test_a_validation_error_says_where_and_what_kind(client: TestClient) -> None:
    response = client.post("/probe", json={"values": {"api_key": 1}})

    assert response.json() == {
        "detail": [
            {"type": "string_type", "loc": ["body", "values", "api_key"], "msg": "Invalid value"}
        ]
    }
