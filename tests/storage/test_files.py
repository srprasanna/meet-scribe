import errno
import io
import logging
import os
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from scribe.core.ports import DataUnavailable
from scribe.storage.database import DataState
from scribe.storage.files import FileSaveFailed, FileStore
from tests.storage.helpers import opened


@pytest.fixture
def store(tmp_path: Path) -> FileStore:
    for folder in ("db", "files"):
        (tmp_path / folder).mkdir()
    return FileStore(opened(tmp_path / "db"), tmp_path / "files")


class FullDisk(io.BytesIO):
    """Gives some bytes, then fails as a full disk does, with a path in the error."""

    def __init__(self) -> None:
        super().__init__()
        self._reads = 0

    def read(self, size: int | None = -1) -> bytes:
        self._reads += 1
        if self._reads == 1:
            return b"partial"
        raise OSError(errno.ENOSPC, "No space left on device", "/secret/meeting.flac")


def add(store: FileStore, name: str = "a.flac", content: bytes = b"abc"):
    return store.add("recording", name, io.BytesIO(content))


def on_disk(store: FileStore) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in store.files_dir.iterdir()}


def refuse_inserts(store: FileStore) -> None:
    with store._db.transaction() as conn:
        conn.execute(
            "CREATE TRIGGER refuse BEFORE INSERT ON files BEGIN SELECT RAISE(ABORT, 'refused'); END"
        )


def test_added_file_is_on_disk_and_listed(store: FileStore) -> None:
    f = add(store)
    assert (store.files_dir / f.path).read_bytes() == b"abc"
    assert store.list_files() == [f]
    assert (f.kind, f.path, f.size, f.missing) == ("recording", "a.flac", 3, False)
    assert f.created_at.endswith("+00:00")
    assert on_disk(store) == {"a.flac": b"abc"}


def test_details_are_kept(store: FileStore) -> None:
    f = store.add("recording", "a.flac", io.BytesIO(b""), {"seconds": 3, "tags": ["é"]})
    assert f.details == store.list_files()[0].details == {"seconds": 3, "tags": ["é"]}


@pytest.mark.parametrize("details", [{"x": object()}, {"x": float("nan")}])
def test_details_that_cannot_be_kept_write_nothing(
    store: FileStore, details: dict[str, object]
) -> None:
    with pytest.raises((TypeError, ValueError)):
        store.add("recording", "a.flac", io.BytesIO(b"abc"), details)
    assert on_disk(store) == {}


def test_removed_outside_is_missing_not_dropped(store: FileStore) -> None:
    f = add(store)
    (store.files_dir / f.path).unlink()
    assert [(x.missing, x.size) for x in store.list_files()] == [(True, 3)]


def test_a_folder_in_its_place_is_missing(store: FileStore) -> None:
    f = add(store)
    (store.files_dir / f.path).unlink()
    (store.files_dir / f.path).mkdir()
    assert [x.missing for x in store.list_files()] == [True]


def test_unreadable_is_reported(store: FileStore, monkeypatch: pytest.MonkeyPatch) -> None:
    add(store)

    def denied(*args: object, **kwargs: object) -> None:
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(Path, "open", denied)
    assert [x.missing for x in store.list_files()] == [True]


def test_same_name_gets_a_suffix(store: FileStore) -> None:
    paths = [add(store, content=content).path for content in (b"1", b"2", b"3")]
    assert paths == ["a.flac", "a-1.flac", "a-2.flac"]
    assert on_disk(store) == {"a.flac": b"1", "a-1.flac": b"2", "a-2.flac": b"3"}


def test_an_unlisted_file_is_not_overwritten(store: FileStore) -> None:
    (store.files_dir / "a.flac").write_bytes(b"other")
    (store.files_dir / "a-1.flac.part").write_bytes(b"unfinished")
    assert add(store).path == "a-2.flac"
    assert on_disk(store) == {
        "a.flac": b"other",
        "a-1.flac.part": b"unfinished",
        "a-2.flac": b"abc",
    }


@pytest.mark.parametrize("name", ["a.flac", "A.FLAC"])
def test_the_name_of_a_missing_file_is_not_reused(store: FileStore, name: str) -> None:
    (store.files_dir / add(store).path).unlink()
    assert add(store, name).path != name
    assert [x.missing for x in store.list_files()] == [True, False]


def test_concurrent_adds_of_one_name(store: FileStore) -> None:
    count = 8
    started = threading.Barrier(count, timeout=10)

    class Held(io.BytesIO):
        """Every add is in the middle of writing at the same time."""

        waited = False

        def read(self, size: int | None = -1) -> bytes:
            if not self.waited:
                self.waited = True
                started.wait()
            return super().read(size)

    contents = [str(i).encode() for i in range(count)]
    with ThreadPoolExecutor(count) as pool:
        added = list(pool.map(lambda c: store.add("recording", "a.flac", Held(c)), contents))
    assert len({f.path for f in added}) == count == len(on_disk(store))
    assert [(store.files_dir / f.path).read_bytes() for f in added] == contents


def test_repeated_concurrent_adds_of_a_taken_name(store: FileStore) -> None:
    # Each add tries the taken names, creating and removing partial files that the others want.
    with ThreadPoolExecutor(8) as pool:
        for round_ in range(40):
            name = f"{round_}.flac"
            add(store, name)
            added = list(pool.map(lambda _, name=name: add(store, name), range(8)))
            assert len({f.path for f in added}) == 8
    assert len(on_disk(store)) == len(store.list_files()) == 40 * 9


def test_disk_full_lists_nothing(store: FileStore) -> None:
    with pytest.raises(FileSaveFailed):
        store.add("recording", "a.flac", FullDisk())
    assert store.list_files() == [] and list(store.files_dir.rglob("*")) == []


def test_a_failed_insert_removes_only_what_was_written(store: FileStore) -> None:
    add(store)
    refuse_inserts(store)
    with pytest.raises(FileSaveFailed):
        add(store, content=b"new")
    assert on_disk(store) == {"a.flac": b"abc"}
    assert len(store.list_files()) == 1


def no_hard_links(*args: object) -> None:
    raise PermissionError(errno.EPERM, "Operation not permitted")


@pytest.mark.parametrize("hard_links", [True, False])
def test_a_file_that_appears_while_writing_is_left_alone(
    store: FileStore, monkeypatch: pytest.MonkeyPatch, hard_links: bool
) -> None:
    monkeypatch.setattr("os.rename", os.replace)  # as on POSIX, where renaming overwrites
    if not hard_links:
        monkeypatch.setattr("os.link", no_hard_links)

    class Intruding(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            (store.files_dir / "a.flac").write_bytes(b"other")
            return super().read(size)

    with pytest.raises(FileSaveFailed):
        store.add("recording", "a.flac", Intruding(b"abc"))
    assert on_disk(store) == {"a.flac": b"other"}
    assert store.list_files() == []


def test_saves_where_hard_links_are_unsupported(
    store: FileStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("os.link", no_hard_links)
    assert add(store).path == "a.flac"
    assert on_disk(store) == {"a.flac": b"abc"}


def test_the_folder_is_synced_before_the_file_is_listed(
    store: FileStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[Path, dict[str, bytes], int]] = []

    def sync(folder: Path) -> None:
        seen.append((folder, on_disk(store), len(store.list_files())))

    monkeypatch.setattr("scribe.storage.files._sync_folder", sync)
    add(store)
    assert seen == [(store.files_dir, {"a.flac": b"abc"}, 0)]


def test_a_failed_folder_sync_lists_nothing(
    store: FileStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing(folder: Path) -> None:
        raise OSError(errno.EIO, "Input/output error", str(folder))

    monkeypatch.setattr("scribe.storage.files._sync_folder", failing)
    with pytest.raises(FileSaveFailed):
        add(store)
    assert on_disk(store) == {} and store.list_files() == []


@pytest.mark.parametrize("failure", ["read", "insert", "folder"])
def test_a_failure_does_not_reveal_a_path(
    store: FileStore, failure: str, caplog: pytest.LogCaptureFixture
) -> None:
    source: io.BytesIO = io.BytesIO(b"abc")
    if failure == "read":
        source = FullDisk()
    elif failure == "insert":
        refuse_inserts(store)
    else:
        store.files_dir.rmdir()
    caplog.set_level(logging.INFO)
    with pytest.raises(FileSaveFailed) as raised:
        store.add("recording", "meeting.flac", source)
    error = raised.value
    assert error.__cause__ is None and error.__context__ is None
    shown = "".join(traceback.format_exception(error)).split("FileSaveFailed:")[-1] + caplog.text
    assert "meeting" not in shown and str(store.files_dir) not in shown


def test_a_cleanup_failure_is_logged_without_the_path(
    store: FileStore, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def locked(path: Path, missing_ok: bool = False) -> None:
        raise PermissionError(errno.EACCES, "Permission denied", str(path))

    monkeypatch.setattr(Path, "unlink", locked)
    caplog.set_level(logging.INFO)
    with pytest.raises(FileSaveFailed):
        store.add("recording", "meeting.flac", FullDisk())
    assert "Permission denied" in caplog.text and "meeting" not in caplog.text
    assert store.list_files() == []


@pytest.mark.parametrize("state", [DataState.NEWER, DataState.DAMAGED, DataState.UNWRITABLE])
def test_unusable_data_gets_no_files(store: FileStore, state: DataState) -> None:
    store._db.state = state
    source = io.BytesIO(b"abc")
    with pytest.raises(DataUnavailable):
        store.add("recording", "a.flac", source)
    with pytest.raises(DataUnavailable):
        store.list_files()
    assert on_disk(store) == {} and source.tell() == 0


def test_data_lost_while_writing_leaves_no_file(store: FileStore) -> None:
    class Closing(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            store._db.close()
            return super().read(size)

    with pytest.raises(DataUnavailable):
        store.add("recording", "a.flac", Closing(b"abc"))
    assert on_disk(store) == {}


@pytest.mark.parametrize(
    "name",
    [
        "",
        ".",
        "..",
        "../x",
        "..\\x",
        "a/b",
        "a\\b",
        "/x",
        "C:\\x",
        "C:x",
        "a.flac:stream",
        "a?.flac",
        "a*",
        'a"b',
        "a<b",
        "a>b",
        "a|b",
        "a\0b",
        "a\nb",
        "a.",
        "a ",
        "CON",
        "nul.flac",
        "Com1.tar.gz",
        "LPT9 .txt",
        "a.part",
        "A.PART",
    ],
)
def test_unsafe_names_rejected(store: FileStore, name: str) -> None:
    with pytest.raises(ValueError):
        add(store, name)
    assert on_disk(store) == {} and store.list_files() == []


def test_a_name_that_is_not_text_is_rejected(store: FileStore) -> None:
    source = io.BytesIO(b"abc")
    with pytest.raises(ValueError, match="Not a usable file name") as raised:
        store.add("recording", "a\udcff.flac", source)
    assert type(raised.value) is ValueError and raised.value.__context__ is None
    assert source.tell() == 0


@pytest.mark.parametrize(
    "name", ["a..b.flac", ".hidden", "console.flac", "réunion 1.flac", "noext"]
)
def test_ordinary_names_accepted(store: FileStore, name: str) -> None:
    assert add(store, name).path == name
