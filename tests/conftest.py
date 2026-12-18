"""Fixtures for every test."""

from collections.abc import Iterator

import pytest

from scribe.core.ports import NetworkWatcher, PowerWatcher
from scribe.server import services
from tests.fakes.watchers import FakeNetworkWatcher, FakePowerWatcher


@pytest.fixture(autouse=True)
def no_real_watchers(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No test listens to the computer's real sleep, wake or network events: services built
    without watchers of their own (by `build_services`, `run.serve`) get fakes. The platform
    watchers are tested on their own, through `scribe.system.events`."""

    def fakes() -> tuple[PowerWatcher, NetworkWatcher]:
        return FakePowerWatcher(), FakeNetworkWatcher()

    monkeypatch.setattr(services, "default_watchers", fakes)
    yield
