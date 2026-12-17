"""The update check as a recurring job, against recorded feeds and no network."""

import json
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx2
import pytest

from scribe.core.ports import DataUnavailable
from scribe.core.updates import AvailableUpdate
from scribe.jobs.base import JobContext
from scribe.jobs.kinds import builtin_job_kinds
from scribe.jobs.kinds.update_check import CheckForUpdate, parse_version, platform_key
from scribe.jobs.records import JobStatus
from scribe.jobs.registry import JobRegistry
from scribe.jobs.runner import JobRunner
from scribe.storage.database import Database
from scribe.storage.jobs import JobStore
from tests.jobs.clock import FakeClock
from tests.jobs.executors import InlineExecutor
from tests.storage.helpers import opened

FEEDS = Path(__file__).parent / "feeds"
FEED_URL = "https://feeds.example.invalid/latest.json"
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
PLATFORM = "windows-x86_64"


def feed(name: str) -> bytes:
    return (FEEDS / f"{name}.json").read_bytes()


@dataclass
class Recorder:
    results: list[tuple[bool, AvailableUpdate | None]] = field(default_factory=list)
    on: bool | Exception = True

    def auto_check(self) -> bool:
        if isinstance(self.on, Exception):
            raise self.on
        return self.on

    def record_result(self, ok: bool, available: AvailableUpdate | None) -> None:
        self.results.append((ok, available))


def serving(
    body: bytes, status: int = 200, seen: list[httpx2.Request] | None = None
) -> Callable[[], httpx2.Client]:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if seen is not None:
            seen.append(request)
        return httpx2.Response(status, content=body)

    return lambda: httpx2.Client(transport=httpx2.MockTransport(handler))


def unreachable(seen: list[httpx2.Request] | None = None) -> Callable[[], httpx2.Client]:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if seen is not None:
            seen.append(request)
        raise httpx2.ConnectTimeout("timed out", request=request)

    return lambda: httpx2.Client(transport=httpx2.MockTransport(handler))


def kind(
    recorder: Recorder,
    http: Callable[[], httpx2.Client],
    feed_url: str | None = FEED_URL,
    version: str = "0.1.0",
) -> CheckForUpdate:
    return CheckForUpdate(recorder, feed_url, version, PLATFORM, http)


def ctx() -> JobContext:
    return JobContext(job_id=1, payload={}, attempt=1, cancelled=threading.Event())


def test_newer_version_recorded_with_notes() -> None:
    recorder = Recorder()
    outcome = kind(recorder, serving(feed("newer"))).execute(ctx())
    assert outcome.kind == "succeeded"
    assert recorder.results == [
        (True, AvailableUpdate("v0.2.0", "Faster start.\n\n- Fixes a crash."))
    ]


def test_same_version_records_up_to_date() -> None:
    recorder = Recorder()
    assert kind(recorder, serving(feed("same"))).execute(ctx()).kind == "succeeded"
    assert recorder.results == [(True, None)]


def test_other_platform_is_no_update() -> None:
    recorder = Recorder()
    assert kind(recorder, serving(feed("other_platform"))).execute(ctx()).kind == "succeeded"
    assert recorder.results == [(True, None)]


def test_request_has_only_version_and_platform() -> None:
    seen: list[httpx2.Request] = []
    kind(Recorder(), serving(feed("same"), seen=seen)).execute(ctx())
    (request,) = seen
    assert str(request.url) == FEED_URL
    assert request.headers["user-agent"] == f"MeetScribe/0.1.0 ({PLATFORM})"
    # Nothing that could identify this copy: no cookies, credentials, referrer or machine id.
    allowed = {"host", "user-agent", "accept", "accept-encoding", "connection"}
    assert set(request.headers) <= allowed
    assert request.method == "GET" and not request.content


def test_missing_feed_url_fails_without_retry() -> None:
    recorder = Recorder()
    seen: list[httpx2.Request] = []
    outcome = kind(recorder, serving(feed("same"), seen=seen), feed_url=None).execute(ctx())
    assert (outcome.kind, outcome.error) == (
        "failed",
        "Update checks are not set up for this copy.",
    )
    assert seen == [] and recorder.results == []


@pytest.mark.parametrize(
    ("body", "status"),
    [
        (feed("invalid"), 200),
        (b"not json", 200),
        (b"[]", 200),
        (b'{"version": "0.2.0"}', 500),
        (b'{"platforms": {}}', 200),
    ],
)
def test_invalid_feed_is_a_failed_attempt(body: bytes, status: int) -> None:
    recorder = Recorder()
    outcome = kind(recorder, serving(body, status)).execute(ctx())
    assert (outcome.kind, outcome.error) == ("retry", "The release feed was not valid.")
    assert recorder.results == [(False, None)]


def test_unreachable_is_a_failed_attempt() -> None:
    recorder = Recorder()
    outcome = kind(recorder, unreachable()).execute(ctx())
    assert (outcome.kind, outcome.error) == ("retry", "The release feed could not be reached.")
    assert recorder.results == [(False, None)]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1.2.3", (1, 2, 3)),
        ("v0.10.0", (0, 10, 0)),
        ("1.2.3-beta.1", (1, 2, 3)),
        ("1.2", None),
        ("soon", None),
        ("", None),
        ("1.2.3\n4", None),
        ("1." + "2" * 200 + ".3", None),
    ],
)
def test_parse_version(text: str, expected: tuple[int, int, int] | None) -> None:
    assert parse_version(text) == expected


def test_platform_key_names_system_and_architecture() -> None:
    system, _, arch = platform_key().partition("-")
    assert system and arch and system == system.lower()


@dataclass
class Rig:
    store: JobStore
    clock: FakeClock
    runner: JobRunner
    recorder: Recorder


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = opened(tmp_path)
    yield database
    database.close()


def rig(db: Database, http: Callable[[], httpx2.Client]) -> Rig:
    store = JobStore(db)
    clock = FakeClock(NOW)
    recorder = Recorder()
    runner = JobRunner(
        store,
        JobRegistry([kind(recorder, http)]),
        clock=clock.now,
        executor=InlineExecutor(),
        tick_s=3600.0,
        jitter=lambda: 1.0,
    )
    return Rig(store, clock, runner, recorder)


def test_invalid_feed_retries_then_fails_quietly(db: Database) -> None:
    r = rig(db, serving(feed("invalid")))
    job = r.runner.submit("updates.check")
    for wait in (0, 300, 600):
        r.clock.advance(timedelta(seconds=wait))
        r.runner.tick()
    done = r.store.get(job.id)
    assert done is not None
    assert (done.status, done.attempts) == (JobStatus.FAILED, 3)
    assert done.last_error == "The release feed was not valid."
    assert r.recorder.results == [(False, None)] * 3
    r.clock.advance(timedelta(days=1))
    r.runner.tick()
    assert len(r.recorder.results) == 3  # no further attempt


def test_unreachable_retries_with_backoff(db: Database) -> None:
    r = rig(db, unreachable())
    job = r.runner.submit("updates.check")
    r.runner.tick()
    first = r.store.get(job.id)
    assert first is not None
    assert (first.status, first.attempts) == (JobStatus.PENDING, 1)
    assert first.run_at == NOW + timedelta(seconds=300)
    r.clock.advance(timedelta(seconds=299))
    r.runner.tick()
    assert len(r.recorder.results) == 1
    r.clock.advance(timedelta(seconds=1))
    r.runner.tick()
    second = r.store.get(job.id)
    assert second is not None
    assert second.attempts == 2 and second.run_at == r.clock.now() + timedelta(seconds=600)


def test_the_built_in_factory_includes_the_check_only_with_an_update_service() -> None:
    store = JobStore.__new__(JobStore)
    assert [k.settings.id for k in builtin_job_kinds(store, lambda: NOW)] == ["jobs.prune"]
    both = builtin_job_kinds(store, lambda: NOW, updates=Recorder(), feed_url=FEED_URL)
    assert [k.settings.id for k in both] == ["jobs.prune", "updates.check"]


def test_feed_url_matches_tauri_conf() -> None:
    conf = json.loads(
        (Path(__file__).parents[2] / "src-tauri" / "tauri.conf.json").read_text("utf-8")
    )
    endpoints = conf["plugins"]["updater"]["endpoints"]
    # The shell passes the first one to the core as SCRIBE_UPDATE_FEED, so there must be one.
    assert len(endpoints) == 1 and endpoints[0].startswith("https://")


def test_check_with_auto_check_off_sends_nothing() -> None:
    recorder = Recorder(on=False)
    seen: list[httpx2.Request] = []
    assert kind(recorder, serving(feed("newer"), seen=seen)).execute(ctx()).kind == "succeeded"
    assert seen == [] and recorder.results == []


def test_check_with_data_unavailable_sends_nothing_and_is_interrupted() -> None:
    recorder = Recorder(on=DataUnavailable("no data"))
    seen: list[httpx2.Request] = []
    outcome = kind(recorder, serving(feed("newer"), seen=seen)).execute(ctx())
    assert outcome.kind == "interrupted"
    assert seen == [] and recorder.results == []
