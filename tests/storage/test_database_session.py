"""`Database.session()` and the settings read and written through SQLAlchemy (design D1-D3)."""

import json
import sqlite3
import threading
from contextlib import closing
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from scribe.core.ports import DataUnavailable
from scribe.storage.database import DataState
from scribe.storage.models import Setting
from tests.storage.helpers import opened


def test_session_commits_and_closes(tmp_path: Path) -> None:
    db = opened(tmp_path)
    with db.session() as session:
        session.add(Setting(key="k", value=json.dumps({"a": 1})))
        kept: Session = session
    assert db.get("k") == {"a": 1}
    assert not kept.in_transaction()
    assert list(kept) == []  # closed: commit alone would keep the object in the session


def test_session_rolls_back_on_error(tmp_path: Path) -> None:
    db = opened(tmp_path)
    with pytest.raises(RuntimeError), db.session() as session:
        session.add(Setting(key="k", value="1"))
        session.flush()
        raise RuntimeError
    assert db.get("k") is None
    db.set("k", 1)  # still usable
    assert db.get("k") == 1


def test_session_requires_an_open_database(tmp_path: Path) -> None:
    db = opened(tmp_path)
    db.close()
    with pytest.raises(DataUnavailable), db.session():
        pass


def test_session_cannot_be_nested_in_a_transaction(tmp_path: Path) -> None:
    db = opened(tmp_path)
    with db.transaction() as conn, pytest.raises(RuntimeError), db.session():
        conn.execute("SELECT 1")
    db.set("k", 1)
    assert db.get("k") == 1


def test_set_get_delete_round_trip_and_upsert(tmp_path: Path) -> None:
    db = opened(tmp_path)
    assert db.get("missing") is None
    db.set("k", {"a": 1})
    assert db.get("k") == {"a": 1}
    db.set("k", 2)
    assert db.get("k") == 2
    db.delete("k")
    assert db.get("k") is None
    db.delete("k")  # deleting nothing is fine


def test_nan_is_refused_and_writes_nothing(tmp_path: Path) -> None:
    db = opened(tmp_path)
    with pytest.raises(ValueError):
        db.set("k", float("nan"))
    assert db.get("k") is None
    db.set("n", None)
    assert db.get("n") is None


def test_threads_do_not_corrupt_each_other(tmp_path: Path) -> None:
    db = opened(tmp_path)
    errors: list[BaseException] = []

    def work(thread: int) -> None:
        try:
            for i in range(50):
                db.set(f"t{thread}", i)
                assert db.get(f"t{thread}") == i
        except BaseException as error:  # reported by the main thread
            errors.append(error)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    copies = [tmp_path / f"copy{n}.db" for n in range(5)]
    for copy in copies:
        db.snapshot(copy)
    for thread in threads:
        thread.join(timeout=60)
    assert errors == []
    assert {n: db.get(f"t{n}") for n in range(8)} == {n: 49 for n in range(8)}
    for copy in copies:
        with closing(sqlite3.connect(copy)) as conn:
            assert conn.execute("PRAGMA quick_check").fetchall() == [("ok",)]
            for key, value in conn.execute("SELECT key, value FROM settings"):
                assert key in {f"t{n}" for n in range(8)}
                assert json.loads(value) in range(50)


def test_damage_through_the_engine_is_reported(tmp_path: Path) -> None:
    db = opened(tmp_path)
    db.set("k", 1)
    db.close_connection_cache()
    (tmp_path / "scribe.db").write_bytes(b"garbage" * 1000)
    with pytest.raises(DataUnavailable):
        db.get("k")
    assert db.state is DataState.DAMAGED
    assert db.problem and str(tmp_path / "scribe.db") in db.problem
    with pytest.raises(DataUnavailable), db.session():
        pass
