from pathlib import Path

import pytest

from scribe.core.datadir import DataPaths
from scribe.server.services import build_services
from scribe.storage.database import DataState
from tests.fakes.credentials import FakeBackend


def test_paths_are_laid_out_under_the_root(tmp_path: Path) -> None:
    paths = DataPaths(tmp_path)
    assert paths.db_dir == tmp_path / "db"
    assert paths.database == tmp_path / "db" / "scribe.db"
    assert paths.files == tmp_path / "files"
    assert paths.logs == tmp_path / "logs"


def test_prepare_creates_owned_folders(tmp_path: Path) -> None:
    paths = DataPaths(tmp_path / "data")
    assert paths.prepare() is None
    assert paths.db_dir.is_dir() and paths.files.is_dir() and paths.logs.is_dir()


def test_prepare_keeps_existing_content_and_leaves_no_probe_files(tmp_path: Path) -> None:
    (tmp_path / "files").mkdir()
    (tmp_path / "files" / "kept").write_text("x")
    assert DataPaths(tmp_path).prepare() is None
    left = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
    assert left == ["db", "files", "files/kept", "logs"]


def test_prepare_reports_unwritable_folder_by_name(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    problem = DataPaths(blocker / "data").prepare()
    assert problem is not None and str(blocker / "data") in problem


def test_prepare_reports_existing_folder_that_refuses_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def deny(*args: object, **kwargs: object) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "touch", deny)
    problem = DataPaths(tmp_path).prepare()
    assert problem is not None
    assert str(tmp_path) in problem and "Permission denied" in problem


def test_build_services_prepares_the_data_folder(tmp_path: Path) -> None:
    services = build_services({"SCRIBE_DATA_DIR": str(tmp_path / "data")})
    assert services.paths == DataPaths(tmp_path / "data")
    assert services.data_problem is None
    assert (tmp_path / "data" / "db").is_dir()


def test_unusable_data_dir_is_reported_with_its_location(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    services = build_services({"SCRIBE_DATA_DIR": str(blocker / "data")})
    assert services.paths == DataPaths(blocker / "data")
    assert services.data_problem is not None


@pytest.mark.parametrize("env", [{}, {"SCRIBE_DATA_DIR": ""}])
def test_no_data_dir_is_a_problem_not_a_temp_folder(env: dict[str, str]) -> None:
    services = build_services(env)
    assert services.paths is None and services.data_problem is not None


@pytest.mark.parametrize("name", ["nsis", "msi", "appimage", "deb", "unknown"])
def test_known_install_types_are_kept(name: str) -> None:
    assert build_services({"SCRIBE_INSTALL_TYPE": name}).install_type == name


def test_unknown_install_type() -> None:
    assert build_services({"SCRIBE_INSTALL_TYPE": "rpm"}).install_type == "unknown"
    assert build_services({}).install_type == "unknown"


@pytest.mark.parametrize("blocked", ["db", "files"])
def test_logs_folder_is_made_even_when_another_folder_is_unusable(
    tmp_path: Path, blocked: str
) -> None:
    (tmp_path / blocked).write_text("not a folder")
    paths = DataPaths(tmp_path)
    assert paths.prepare() is not None
    assert paths.logs.is_dir()


def test_build_services_opens_the_database(tmp_path: Path) -> None:
    services = build_services({"SCRIBE_DATA_DIR": str(tmp_path)})
    assert services.db.state is DataState.OK
    assert (tmp_path / "db" / "scribe.db").is_file()
    services.db.close()


def test_build_services_without_a_usable_folder_has_no_database(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    for env in ({}, {"SCRIBE_DATA_DIR": str(blocker / "data")}):
        services = build_services(env)
        assert services.db.state is DataState.UNWRITABLE
        assert services.db.problem == services.data_problem


def test_build_services_survives_a_bad_database(tmp_path: Path) -> None:
    (tmp_path / "db").mkdir()
    (tmp_path / "db" / "scribe.db").write_bytes(b"garbage" * 100)
    services = build_services({"SCRIBE_DATA_DIR": str(tmp_path)})
    assert services.data_problem is None
    assert services.db.state is DataState.DAMAGED


def test_build_services_keeps_a_backend_that_is_falsy() -> None:
    class EmptyBackend(FakeBackend):
        def __len__(self) -> int:
            return len(self.items)

    backend = EmptyBackend()
    build_services({}, backend=backend).vault.save("name", "secret-value")
    assert backend.items


def test_build_services_stores_files_in_the_data_folder(tmp_path: Path) -> None:
    services = build_services({"SCRIBE_DATA_DIR": str(tmp_path)})
    assert services.files is not None and services.files.files_dir == tmp_path / "files"
    assert services.files.list_files() == []
    services.db.close()
    assert build_services({}).files is None
