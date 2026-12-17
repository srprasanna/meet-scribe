"""Restoring while the app is running, and recovering from an interrupted restore at startup."""

import io
import logging
import shutil
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import BinaryIO

import pytest

from scribe.jobs.records import JobStatus
from scribe.jobs.registry import JobRegistry
from scribe.jobs.runner import JobRunner
from scribe.server import services as module
from scribe.server.services import DATA_DIR_ENV, Services, build_services, restore
from scribe.storage.backup import create_backup
from scribe.storage.database import DataState
from scribe.storage.files import FileStore
from scribe.storage.restore import RestoreRefused, stage_restore, swap_in
from tests.fakes.credentials import FakeBackend
from tests.fakes.recording import FakeRecording
from tests.jobs.executors import InlineExecutor
from tests.jobs.fake_kind import FakeKind, Stubborn
from tests.server.conftest import ClientWith


def start(root: Path) -> Services:
    return build_services({DATA_DIR_ENV: str(root)}, emit=lambda line: None, backend=FakeBackend())


def store(services: Services) -> FileStore:
    assert services.files is not None
    return services.files


def state_of(services: Services) -> tuple[object, list[str]]:
    return services.db.get("theme"), [file.path for file in store(services).list_files()]


OLD = ("light", ["old.flac"])
NEW = ("dark", ["new.flac"])


@pytest.fixture
def backup(tmp_path: Path) -> Path:
    services = start(tmp_path / "source")
    services.db.set("theme", "dark")
    store(services).add("recording", "new.flac", io.BytesIO(b"new"))
    path = tmp_path / "b.zip"
    assert create_backup(services.db, store(services), tmp_path / "source", path).ok
    services.db.close()
    return path


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "data"


@pytest.fixture
def services(root: Path) -> Iterator[Services]:
    services = start(root)
    services.db.set("theme", "light")
    store(services).add("recording", "old.flac", io.BytesIO(b"old"))
    yield services
    services.db.close()


def names(root: Path) -> list[str]:
    return sorted(p.name for p in root.iterdir() if p.name != "logs")


def test_restore(services: Services, root: Path, backup: Path) -> None:
    files = services.files
    restore(services, backup)
    assert services.files is files
    assert services.db.state is DataState.OK and services.data_problem is None
    assert state_of(services) == NEW
    assert (root / "files" / "new.flac").read_bytes() == b"new"
    assert names(root) == ["db", "files"]
    store(services).add("recording", "later.flac", io.BytesIO(b"later"))
    assert state_of(services) == ("dark", ["new.flac", "later.flac"])


def test_a_refused_backup(services: Services, root: Path, tmp_path: Path) -> None:
    (tmp_path / "bad.zip").write_bytes(b"not a zip")
    with pytest.raises(RestoreRefused):
        restore(services, tmp_path / "bad.zip")
    assert state_of(services) == OLD
    assert names(root) == ["db", "files"]


def test_the_reason_for_a_refusal_is_logged(
    services: Services, backup: Path, caplog: pytest.LogCaptureFixture
) -> None:
    services.recording = FakeRecording(active=True)
    with pytest.raises(RestoreRefused) as refusal:
        restore(services, backup)
    assert str(refusal.value) in caplog.text


@pytest.mark.parametrize("path", ["a\0b.zip", "\0"])
def test_a_path_with_a_null(services: Services, root: Path, path: str) -> None:
    with pytest.raises(RestoreRefused):
        stage_restore(Path(path), root, DataState.OK, FakeRecording())
    with pytest.raises(RestoreRefused):
        restore(services, Path(path))
    assert state_of(services) == OLD


@pytest.mark.parametrize("folder", ["files", "db", "restore-staging", "files.old", "."])
def test_a_backup_inside_the_data_folder_is_not_deleted(
    services: Services, root: Path, backup: Path, folder: str
) -> None:
    (root / folder).mkdir(exist_ok=True)
    inside = root / folder / "b.zip"
    shutil.copy(backup, inside)
    with pytest.raises(RestoreRefused):
        restore(services, inside)
    assert inside.read_bytes() == backup.read_bytes()


def test_without_a_data_folder(backup: Path) -> None:
    with pytest.raises(RestoreRefused):
        restore(build_services({}, backend=FakeBackend()), backup)


class RecordingSoon:
    """Not recording when first asked, and recording from then on."""

    def __init__(self, free: int) -> None:
        self.free = free

    def is_recording(self) -> bool:
        self.free -= 1
        return self.free < 0


@pytest.mark.parametrize("free", [0, 1, 2])
def test_recording_that_starts_during_a_restore(
    services: Services, root: Path, backup: Path, free: int
) -> None:
    services.recording = RecordingSoon(free)
    with pytest.raises(RestoreRefused, match="recording"):
        restore(services, backup)
    assert state_of(services) == OLD
    assert names(root) == ["db", "files"]


def test_a_swap_that_fails(
    services: Services, root: Path, backup: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reached: list[str] = []

    def fail(name: str) -> None:
        reached.append(name)
        if name == "db-in":
            raise PermissionError(13, "denied", str(root / "files" / "old.flac"))

    monkeypatch.setattr(
        module, "swap_in", lambda root, keep_damaged: swap_in(root, keep_damaged, fail)
    )
    with pytest.raises(RestoreRefused) as refusal:
        restore(services, backup)
    assert reached[-1] == "db-in"
    assert str(root) not in str(refusal.value)
    assert services.db.state is DataState.OK
    assert state_of(services) == OLD
    assert names(root) == ["db", "files"]


def test_an_interrupted_restore_reopens_the_database(
    services: Services, backup: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupt(name: str) -> None:
        if name == "db-in":
            raise KeyboardInterrupt

    monkeypatch.setattr(
        module, "swap_in", lambda root, keep_damaged: swap_in(root, keep_damaged, interrupt)
    )
    with pytest.raises(KeyboardInterrupt):
        restore(services, backup)
    assert state_of(services) == OLD


def damage(root: Path) -> bytes:
    content = b"damaged" * 100
    (root / "db" / "scribe.db").write_bytes(content)
    return content


def test_restore_over_a_damaged_database(services: Services, root: Path, backup: Path) -> None:
    services.db.close()
    content = damage(root)
    damaged = start(root)
    assert damaged.db.state is DataState.DAMAGED
    restore(damaged, backup)
    assert damaged.db.state is DataState.OK
    assert state_of(damaged) == NEW
    (kept,) = root.glob("db.damaged-*")
    assert (kept / "scribe.db").read_bytes() == content
    damaged.db.close()


def test_a_refusal_does_not_forget_damage_found_while_running(
    services: Services, tmp_path: Path
) -> None:
    services.db.mark_damaged("found while running")
    with pytest.raises(RestoreRefused):
        restore(services, tmp_path / "absent.zip")
    assert services.db.state is DataState.DAMAGED


def test_newer_data_is_not_restored_over(services: Services, root: Path, backup: Path) -> None:
    with services.db.transaction() as conn:
        conn.execute("PRAGMA user_version = 99")
    services.db.open()
    assert services.db.state is DataState.NEWER
    before = (root / "db" / "scribe.db").read_bytes()
    with pytest.raises(RestoreRefused, match="newer"):
        restore(services, backup)
    assert (root / "db" / "scribe.db").read_bytes() == before


def interrupted(services: Services, root: Path, backup: Path, stop_at: str) -> None:
    services.db.close()
    stage_restore(backup, root, DataState.OK, FakeRecording())

    def crash(name: str) -> None:
        if name == stop_at:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        swap_in(root, False, crash)


@pytest.mark.parametrize("stop_at", ["db-aside", "files-aside", "db-in", "commit"])
def test_startup_recovers_before_opening(
    services: Services, root: Path, backup: Path, stop_at: str
) -> None:
    interrupted(services, root, backup, stop_at)
    after = start(root)
    assert after.db.state is DataState.OK
    assert state_of(after) == (NEW if stop_at == "commit" else OLD)
    assert names(root) == ["db", "files"]
    after.db.close()


@pytest.mark.parametrize("stop_at", ["db-aside", "files-aside"])
def test_a_recovery_that_fails_leaves_the_data_unusable(
    services: Services,
    root: Path,
    backup: Path,
    stop_at: str,
    monkeypatch: pytest.MonkeyPatch,
    client_with: ClientWith,
) -> None:
    interrupted(services, root, backup, stop_at)

    def locked(*args: object) -> None:
        raise PermissionError(13, "denied")

    with monkeypatch.context() as patch:
        patch.setattr("os.rename", locked)
        for client, broken in (client_with(root), client_with(root)):  # two starts
            assert broken.db.state is DataState.UNWRITABLE
            assert broken.data_problem is not None and "restore" in broken.data_problem
            assert not (root / "db" / "scribe.db").exists()
            assert (root / "db.old" / "scribe.db").exists()
            assert (root / "logs").is_dir()
            assert client.get("/data").json()["state"] == "unwritable"
        with pytest.raises(RestoreRefused):
            restore(broken, backup)
        assert broken.db.state is DataState.UNWRITABLE

    # Once whatever held the files lets go, a restore finishes the old business first.
    restore(broken, backup)
    assert broken.db.state is DataState.OK and broken.data_problem is None
    assert state_of(broken) == NEW


def test_a_garbled_journal_never_leads_to_an_empty_database(
    services: Services, root: Path, backup: Path
) -> None:
    interrupted(services, root, backup, "files-aside")
    (root / "restore.journal").write_bytes(b"garbled")
    for broken in (start(root), start(root)):
        assert broken.db.state is DataState.UNWRITABLE
        assert not (root / "db").exists() and not (root / "files").exists()
    broken = start(root)
    with pytest.raises(RestoreRefused):
        restore(broken, backup)
    assert (root / "restore.journal").read_bytes() == b"garbled"
    assert (root / "restore-staging" / "db" / "scribe.db").exists()


def test_cleanup_still_pending_refuses_another_restore(
    services: Services, root: Path, backup: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked(*args: object, **kwargs: object) -> None:
        raise PermissionError(13, "denied")

    with monkeypatch.context() as patch:
        patch.setattr("shutil.rmtree", locked)
        restore(services, backup)
        assert state_of(services) == NEW
        with pytest.raises(RestoreRefused, match="earlier restore"):
            restore(services, backup)
        assert state_of(services) == NEW
    restore(services, backup)
    assert names(root) == ["db", "files"]


class Blocked(io.BytesIO):
    """A source that does not finish until it is let."""

    def __init__(self) -> None:
        super().__init__(b"slow")
        self.started = threading.Event()
        self.release = threading.Event()

    def read(self, size: int | None = -1) -> bytes:
        self.started.set()
        assert self.release.wait(10)
        return super().read(size)


def in_thread(work: Callable[[], object]) -> tuple[threading.Thread, list[object]]:
    done: list[object] = []
    thread = threading.Thread(target=lambda: done.append(work()), daemon=True)
    thread.start()
    return thread, done


def add(services: Services, name: str, source: BinaryIO) -> str:
    return store(services).add("recording", name, source).path


def test_restore_waits_for_a_file_being_saved(services: Services, backup: Path) -> None:
    source = Blocked()
    saving, saved = in_thread(lambda: add(services, "slow.flac", source))
    assert source.started.wait(10)
    restoring, restored = in_thread(lambda: restore(services, backup))
    restoring.join(0.3)
    assert restoring.is_alive()
    source.release.set()
    saving.join(10)
    restoring.join(10)
    assert saved == ["slow.flac"] and restored == [None]
    assert state_of(services) == NEW


def pause_in_staging(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[threading.Event, threading.Event, list[str]]:
    entered, release, calls = threading.Event(), threading.Event(), list[str]()

    def staging(*args: object) -> None:
        calls.append("stage")
        entered.set()
        assert release.wait(10)
        stage_restore(*args)  # pyright: ignore[reportArgumentType]

    monkeypatch.setattr(module, "stage_restore", staging)
    return entered, release, calls


def test_other_work_waits_for_a_restore(
    services: Services, backup: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release, calls = pause_in_staging(monkeypatch)
    first, _ = in_thread(lambda: restore(services, backup))
    assert entered.wait(10)
    second, _ = in_thread(lambda: restore(services, backup))
    saving, saved = in_thread(lambda: add(services, "later.flac", io.BytesIO(b"x")))
    reading, read = in_thread(lambda: services.db.get("theme"))
    for thread in (second, saving, reading):
        thread.join(0.2)
        assert thread.is_alive()
    assert calls == ["stage"]
    release.set()
    for thread in (first, second, saving, reading):
        thread.join(10)
        assert not thread.is_alive()
    assert calls == ["stage", "stage"]
    assert saved == ["later.flac"] and read == ["dark"]


def test_restore_waits_for_a_backup(
    services: Services, backup: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release, calls = pause_in_staging(monkeypatch)
    release.set()
    with services.db.locked():  # as a backup in progress holds it
        restoring, _ = in_thread(lambda: restore(services, backup))
        assert not entered.wait(0.3)
    restoring.join(10)
    assert calls == ["stage"]


def test_success_is_logged_without_paths(
    services: Services, root: Path, backup: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    restore(services, backup)
    assert "restored" in caplog.text and str(root) not in caplog.text


def test_restore_resumes_jobs_on_restored_data(services: Services, tmp_path: Path) -> None:
    source = start(tmp_path / "jobs-source")
    now = services.clock()
    added = source.job_store.add_job("fake", {}, now, now)
    assert added is not None
    source.job_store.claim_due(now, {"fake": 1})  # running when the backup was made
    path = tmp_path / "jobs.zip"
    assert create_backup(source.db, store(source), tmp_path / "jobs-source", path).ok
    source.db.close()

    kind = FakeKind()
    services.jobs = JobRunner(
        services.job_store, JobRegistry([kind]), services.clock, executor=InlineExecutor()
    )
    services.jobs.schedule_every("fake", "poll", minutes=30)
    restore(services, path)

    recovered = services.job_store.get(added.id)
    assert recovered is not None
    assert (recovered.status, recovered.attempts) == (JobStatus.PENDING, 0)
    assert [(s.kind, s.key) for s in services.job_store.list_schedules()] == [("fake", "poll")]
    services.jobs.tick()
    done = services.job_store.get(added.id)
    assert done is not None and done.status is JobStatus.SUCCEEDED


def test_restore_refused_while_job_stuck(services: Services, backup: Path) -> None:
    kind = Stubborn()
    services.jobs = JobRunner(
        services.job_store, JobRegistry([kind]), services.clock, pause_timeout_s=0.2
    )
    services.jobs.start()
    try:
        services.jobs.submit("stubborn")
        services.jobs.tick()
        assert kind.started.wait(5)
        with pytest.raises(RestoreRefused, match="A background task is still running"):
            restore(services, backup)
        assert state_of(services) == OLD
    finally:
        kind.release.set()
        services.jobs.stop()


def test_restore_waits_for_a_backup_while_jobs_wait_for_the_database(
    services: Services, backup: Path
) -> None:
    release = threading.Event()
    services.jobs = JobRunner(
        services.job_store,
        JobRegistry([FakeKind(block=release)]),
        services.clock,
        tick_s=3600.0,
        pause_timeout_s=0.2,
    )
    services.jobs.start()
    try:
        services.jobs.submit("fake")
        services.jobs.tick()
        with services.db.locked():  # as a backup in progress holds it
            release.set()
            ticking, _ = in_thread(services.jobs.tick)
            ticking.join(0.1)
            restoring, restored = in_thread(lambda: restore(services, backup))
            restoring.join(0.6)
            assert restoring.is_alive() and restored == []
        restoring.join(10)
        ticking.join(10)
    finally:
        services.jobs.stop()
    assert restored == [None]
    assert state_of(services) == NEW
