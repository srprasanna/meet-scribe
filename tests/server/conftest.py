from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from scribe.core.registry import VendorDeclaration
from scribe.server.app import create_app
from scribe.server.services import DATA_DIR_ENV, Services, build_services
from tests.fakes.credentials import FakeBackend
from tests.fakes.notifier import FakeNotifier

TOKEN = "test-token"

ClientWith = Callable[..., tuple[TestClient, Services]]


@pytest.fixture
def client_with() -> Iterator[ClientWith]:
    """`client_with(root, **overrides)`: a client with the token set, over services whose data
    folder is `root` (none when `root` is None) and whose credential store is a fake.
    `vendors` are the ones offered; `overrides` replace fields of the services.
    """
    built: list[Services] = []

    def make(
        root: Path | None, vendors: Sequence[VendorDeclaration] | None = None, **overrides: Any
    ) -> tuple[TestClient, Services]:
        env = {DATA_DIR_ENV: str(root)} if root else {}
        services = build_services(
            env, emit=lambda line: None, backend=FakeBackend(), vendors=vendors
        )
        # Never let a server test raise a real notification on a developer machine.
        services = replace(services, **{"sender": FakeNotifier(), **overrides})
        built.append(services)
        app = create_app(TOKEN, services)
        return TestClient(app, headers={"Authorization": f"Bearer {TOKEN}"}), services

    yield make
    for services in built:
        services.db.close()
