import logging
import threading
from dataclasses import replace

import pytest

from scribe.core.ports import CredentialsRejected, DataBeingReplaced, VendorUnreachable
from scribe.jobs.base import JobContext, JobSettings
from scribe.jobs.registry import JobRegistry
from tests.jobs.fake_kind import FakeKind


def ctx(cancelled: bool = False) -> JobContext:
    event = threading.Event()
    if cancelled:
        event.set()
    return JobContext(job_id=1, payload={}, attempt=1, cancelled=event)


def test_retry_delay_doubles_and_caps() -> None:
    kind = FakeKind(settings=JobSettings(id="x", name="X", backoff_base_s=60, backoff_cap_s=300))
    delays = [kind.retry_delay(n, jitter=lambda: 1.0).total_seconds() for n in range(1, 6)]
    assert delays == [60, 120, 240, 300, 300]
    assert kind.retry_delay(1, jitter=lambda: 0.0).total_seconds() == 30
    assert kind.retry_delay(50, jitter=lambda: 5.0).total_seconds() == 300


def test_succeeds() -> None:
    assert FakeKind().execute(ctx()).kind == "succeeded"


def test_credentials_rejected_fails_at_once() -> None:
    outcome = FakeKind(raises=CredentialsRejected("Key rejected.")).execute(ctx())
    assert (outcome.kind, outcome.error) == ("failed", "Key rejected.")


def test_vendor_unreachable_retries_with_its_message() -> None:
    outcome = FakeKind(raises=VendorUnreachable("No answer.")).execute(ctx())
    assert (outcome.kind, outcome.error) == ("retry", "No answer.")


def test_unknown_error_gets_generic_text_and_no_secret(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        outcome = FakeKind(raises=RuntimeError("sk-secret")).execute(ctx())
    assert (outcome.kind, outcome.error) == ("retry", "The job failed unexpectedly.")
    assert "sk-secret" not in caplog.text


def test_data_being_replaced_is_interrupted() -> None:
    assert FakeKind(raises=DataBeingReplaced()).execute(ctx()).kind == "interrupted"


def test_cancel_raised_by_kind_is_cancelled() -> None:
    outcome = FakeKind(block=threading.Event()).execute(ctx(cancelled=True))
    assert outcome.kind == "cancelled"


def test_timeout_sets_cancelled_event() -> None:
    settings = JobSettings(id="slow", name="Slow", timeout_s=0.05)
    context = ctx()
    outcome = FakeKind(block=threading.Event(), settings=settings).execute(context)
    assert context.cancelled.is_set()
    assert (outcome.kind, outcome.error) == ("retry", "The job took too long.")


def test_registry_rejects_isolated_duplicates_and_bad_limits() -> None:
    base = JobSettings(id="a", name="A")
    with pytest.raises(ValueError, match="duplicate"):
        JobRegistry([FakeKind(settings=base), FakeKind(settings=base)])
    with pytest.raises(ValueError, match="isolated jobs are not supported yet"):
        JobRegistry([FakeKind(settings=replace(base, isolated=True))])
    with pytest.raises(ValueError, match="max_attempts"):
        JobRegistry([FakeKind(settings=replace(base, max_attempts=0))])
    with pytest.raises(ValueError, match="concurrency"):
        JobRegistry([FakeKind(settings=replace(base, concurrency=0))])


def test_registry_lookup() -> None:
    kind = FakeKind(settings=JobSettings(id="a", name="A", concurrency=2))
    registry = JobRegistry([kind])
    assert registry.get("a") is kind
    assert registry.get("b") is None
    assert registry.ids() == {"a"}
    assert registry.limits() == {"a": 2}
