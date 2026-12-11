"""A vendor that exists only in tests."""

import time
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from scribe.core.registry import CredentialField, ProviderKind, VendorDeclaration


class FakeTester:
    """Records each call, waits `delay` seconds, then raises `outcome` if there is one."""

    def __init__(self, outcome: BaseException | None = None, delay: float = 0) -> None:
        self.outcome = outcome
        self.delay = delay
        self.calls: list[tuple[dict[str, str], float]] = []

    def test(self, credentials: Mapping[str, str], timeout: float) -> None:
        self.calls.append((dict(credentials), timeout))
        time.sleep(self.delay)
        if self.outcome is not None:
            raise self.outcome


def fake_vendor(**overrides: Any) -> VendorDeclaration:
    vendor = VendorDeclaration(
        id="fake-llm",
        name="Fake LLM",
        kind=ProviderKind.LLM,
        capabilities=("summaries",),
        fields=(CredentialField("api_key", "API key"),),
        tester=FakeTester(),
    )
    return replace(vendor, **overrides)
