"""Calendar provider tests: every `case` argument runs over all contract cases, and no test
may touch the network, so a vendor that builds its own client fails instead of calling out.
"""

import socket
from collections.abc import Iterator
from typing import Any

import pytest

from tests.providers.calendar.cases import CASES


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "case" in metafunc.fixturenames:
        metafunc.parametrize("case", CASES, ids=[c.id for c in CASES])


@pytest.fixture(autouse=True)
def network_attempts(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[object]]:
    """Makes every real connection fail, and fails the test if one was tried (a test that
    expects the attempt clears the list)."""
    attempts: list[object] = []

    def refuse(*args: Any, **kwargs: Any) -> Any:
        attempts.append(args[:2])
        raise OSError("The network is not available in calendar tests.")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    yield attempts
    assert not attempts, "a calendar test tried to use the network"
