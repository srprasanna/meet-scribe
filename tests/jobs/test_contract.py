"""Every job kind, built-in or fake, keeps the same promises."""

import threading
from collections.abc import Callable, Sequence
from datetime import UTC, datetime

import httpx2
import pytest

from scribe.jobs.base import JobContext, JobKind
from scribe.jobs.kinds import builtin_job_kinds
from scribe.jobs.registry import JobRegistry
from tests.jobs.fake_kind import FakeKind

NOW = datetime(2026, 1, 1, tzinfo=UTC)


class FakeStore:
    def __init__(self) -> None:
        self.pruned: list[datetime] = []

    def prune(self, now: datetime, keep_days: int = 30, keep_per_kind: int = 100) -> int:
        self.pruned.append(now)
        return 0


class FakeUpdates:
    def auto_check(self) -> bool:
        return True

    def record_result(self, ok: bool, available: object) -> None:
        pass


def _builtin() -> list[JobKind]:
    return list(
        builtin_job_kinds(
            FakeStore(),  # type: ignore[arg-type]
            lambda: NOW,
            updates=FakeUpdates(),
            feed_url="https://feeds.example.invalid/latest.json",
            http=lambda: httpx2.Client(
                transport=httpx2.MockTransport(
                    lambda request: httpx2.Response(200, json={"version": "0.1.0", "platforms": {}})
                )
            ),
        )
    )


FACTORIES: Sequence[Callable[[], JobKind]] = [lambda k=k: k for k in _builtin()] + [FakeKind]


@pytest.fixture(params=FACTORIES, ids=lambda f: f().settings.id)
def kind(request: pytest.FixtureRequest) -> JobKind:
    return request.param()


def fresh() -> JobContext:
    return JobContext(job_id=1, payload={}, attempt=1, cancelled=threading.Event())


def test_declares_valid_settings(kind: JobKind) -> None:
    registry = JobRegistry([kind])
    assert registry.get(kind.settings.id) is kind
    assert kind.settings.name


def test_can_run_twice_without_error(kind: JobKind) -> None:
    assert kind.execute(fresh()).kind == "succeeded"
    assert kind.execute(fresh()).kind == "succeeded"


def test_stops_when_cancelled(kind: JobKind) -> None:
    if not isinstance(kind, FakeKind):
        pytest.skip("run is instantaneous")
    context = fresh()
    context.cancelled.set()
    blocking = FakeKind(block=threading.Event())
    assert blocking.execute(context).kind == "cancelled"


def test_prune_uses_the_clock() -> None:
    store = FakeStore()
    (prune,) = builtin_job_kinds(store, lambda: NOW)  # type: ignore[arg-type]
    prune.execute(fresh())
    assert store.pruned == [NOW]
