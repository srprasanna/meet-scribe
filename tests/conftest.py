"""Fixtures for every test."""

import sys
from collections.abc import Iterator

import pytest

from scribe.core.builtin_registrations import ENV_NAMES, VALUES_MODULE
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


@pytest.fixture(autouse=True)
def no_builtin_registrations(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test sees the real built-in registrations: not the variables of the machine that runs
    it, nor a generated values module left over from a build."""
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    # None makes the import fail, as if the module did not exist.
    monkeypatch.setitem(sys.modules, VALUES_MODULE, None)
