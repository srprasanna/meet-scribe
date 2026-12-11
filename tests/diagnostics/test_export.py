import json
import os
import zipfile
from pathlib import Path

import pytest

from scribe.diagnostics import export
from scribe.diagnostics.export import export_bundle
from scribe.logs.redact import Redactor

INFO = {"app_version": "0.1.0", "os": "Test", "install_type": "deb", "core_status": "ready"}

CORE = (
    "2026-12-10 09:00:00,100 INFO scribe.a kept core\n"
    "2026-12-10 09:00:00,200 DEBUG scribe.a dropped core\n"
    "Traceback (most recent call last):\n"
    "  detail of the debug entry\n"
    "2026-12-10 09:00:01,000 WARNING scribe.b kept warning\n"
    "  continuation of the warning\n"
)
SHELL = (
    "[2026-12-10][09:00:00][meet_scribe_lib][INFO] kept shell\n"
    "[2026-12-10][09:00:01][meet_scribe_lib][DEBUG] dropped shell\n"
    "[2026-12-10][09:00:02][TRACE-ish]\n"
    "[2026-12-10][09:00:03][ERROR] kept error without target\n"
    "[2026-12-10][09:00:04][x][NOTICE] unknown level\n"
    "still the unknown level\n"
)


def _bundle(tmp_path: Path, redactor: Redactor | None = None, **kwargs: object) -> zipfile.ZipFile:
    logs = tmp_path / "data" / "logs"
    out = tmp_path / "out" / "bundle.zip"
    out.parent.mkdir()
    export_bundle(
        logs,
        out,
        kwargs.get("info", INFO),  # type: ignore[arg-type]
        redactor or Redactor(),
        kwargs.get("home", tmp_path / "home" / "alice"),  # type: ignore[arg-type]
        data_dir=kwargs.get("data_dir"),  # type: ignore[arg-type]
    )
    return zipfile.ZipFile(out)


@pytest.fixture
def logs(tmp_path: Path) -> Path:
    folder = tmp_path / "data" / "logs"
    folder.mkdir(parents=True)
    return folder


def test_holds_only_info_and_logs(tmp_path: Path, logs: Path) -> None:
    (logs / "core.log").write_text(CORE, "utf-8")
    (logs / "shell.log").write_text(SHELL, "utf-8")
    (logs / "scribe.db").write_text("database", "utf-8")
    (logs / "notes.txt").write_text("INFO notes", "utf-8")
    (logs / "sub").mkdir()
    (logs / "sub" / "x.log").write_text(CORE, "utf-8")
    bundle = _bundle(tmp_path)
    assert sorted(bundle.namelist()) == ["info.json", "logs/core.log", "logs/shell.log"]
    assert json.loads(bundle.read("info.json")) == INFO


def test_entries_below_info_are_dropped_in_both_formats(tmp_path: Path, logs: Path) -> None:
    (logs / "core.log").write_text(CORE, "utf-8")
    (logs / "shell.log").write_text(SHELL, "utf-8")
    bundle = _bundle(tmp_path)
    core = bundle.read("logs/core.log").decode()
    shell = bundle.read("logs/shell.log").decode()
    assert "kept core" in core and "kept warning" in core and "continuation of the warning" in core
    assert "dropped core" not in core and "Traceback" not in core and "debug entry" not in core
    assert "kept shell" in shell and "kept error" in shell
    assert "dropped shell" not in shell
    # No level, or an unknown one, cannot be known to be safe.
    assert "unknown level" not in shell and "still the" not in shell and "TRACE-ish" not in shell


def test_lines_before_any_entry_are_dropped(tmp_path: Path, logs: Path) -> None:
    (logs / "core.log").write_text("cut start with a secret\n" + CORE, "utf-8")
    assert "cut start" not in _bundle(tmp_path).read("logs/core.log").decode()


@pytest.mark.parametrize("separator", ["/", "\\", "\\\\"])
def test_home_path_is_replaced_in_every_form(tmp_path: Path, logs: Path, separator: str) -> None:
    home = Path("C:/Users/Alice")
    path = separator.join(["C:", "Users", "Alice", "file.txt"])
    (logs / "core.log").write_text(
        f"2026-12-10 09:00:00,100 INFO x opened {path} and {path.lower()}\n", "utf-8"
    )
    text = _bundle(tmp_path, home=home).read("logs/core.log").decode()
    assert "Alice" not in text and "alice" not in text
    assert text.count("<home>") == 2


def test_home_is_found_in_any_case_but_not_inside_a_longer_name(tmp_path: Path, logs: Path) -> None:
    (logs / "core.log").write_text(
        "2026-12-10 09:00:00,100 INFO x /home/alice/a /home/aliceb/a /home/Alice/a\n", "utf-8"
    )
    text = _bundle(tmp_path, home=Path("/home/alice")).read("logs/core.log").decode()
    assert "<home>/a /home/aliceb/a <home>/a" in text


def test_data_folder_is_replaced_before_home(tmp_path: Path, logs: Path) -> None:
    (logs / "core.log").write_text("2026-12-10 09:00:00,100 INFO x /home/u/data/db/x.db\n", "utf-8")
    text = (
        _bundle(tmp_path, home=Path("/home/u"), data_dir=Path("/home/u/data"))
        .read("logs/core.log")
        .decode()
    )
    assert "<data>/db/x.db" in text and "/home/u" not in text


def test_secrets_and_meeting_paths_are_removed(tmp_path: Path, logs: Path) -> None:
    redactor = Redactor()
    redactor.add_secret("hunter2-secret-value")
    redactor.set_private_root(tmp_path / "data" / "files")
    meeting = tmp_path / "data" / "files" / "2026" / "standup.wav"
    (logs / "core.log").write_text(
        f"2026-12-10 09:00:00,100 INFO x key hunter2-secret-value file {meeting}\n", "utf-8"
    )
    info = {**INFO, "core_status": "hunter2-secret-value"}
    bundle = _bundle(tmp_path, redactor, info=info)
    everything = bundle.read("logs/core.log").decode() + bundle.read("info.json").decode()
    assert "hunter2" not in everything and "standup" not in everything


def test_info_values_are_bounded_and_cleaned(tmp_path: Path, logs: Path) -> None:
    info = {**INFO, "core_status": "a\r\nb\x00c" + "x" * 5000}
    value = json.loads(_bundle(tmp_path, info=info).read("info.json"))["core_status"]
    assert len(value) <= 500 and "\n" not in value and "\x00" not in value


def test_invalid_utf8_is_replaced(tmp_path: Path, logs: Path) -> None:
    (logs / "core.log").write_bytes(b"2026-12-10 09:00:00,100 INFO x bad \xff\xfe bytes\n")
    assert "bad" in _bundle(tmp_path).read("logs/core.log").decode()


def test_links_are_not_followed(tmp_path: Path, logs: Path) -> None:
    secret = tmp_path / "secret.log"
    secret.write_text("2026-12-10 09:00:00,100 INFO x outside\n", "utf-8")
    try:
        os.symlink(secret, logs / "link.log")
    except OSError, NotImplementedError:
        pytest.skip("cannot make links here")
    assert "logs/link.log" not in _bundle(tmp_path).namelist()


def test_long_files_keep_their_end(
    tmp_path: Path, logs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(export, "MAX_FILE_BYTES", 200)
    lines = "".join(f"2026-12-10 09:00:00,100 INFO x entry {i:04d}\n" for i in range(100))
    (logs / "core.log").write_text(lines, "utf-8")
    text = _bundle(tmp_path).read("logs/core.log").decode()
    assert "entry 0099" in text and "entry 0000" not in text


def test_never_inside_the_logs_folder(tmp_path: Path, logs: Path) -> None:
    for folder in (logs, logs / "deeper"):
        with pytest.raises(OSError):
            export_bundle(logs, folder / "b.zip", INFO, Redactor(), tmp_path)
    assert not (logs / "b.zip").exists()


def test_destination_must_be_absolute(tmp_path: Path, logs: Path) -> None:
    with pytest.raises(OSError):
        export_bundle(logs, Path("b.zip"), INFO, Redactor(), tmp_path)
    with pytest.raises(OSError):
        export_bundle(logs, tmp_path / "a\0b.zip", INFO, Redactor(), tmp_path)


def test_a_failed_write_leaves_nothing(
    tmp_path: Path, logs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (logs / "core.log").write_text(CORE, "utf-8")
    out = tmp_path / "bundle.zip"

    def fail(*args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        export_bundle(logs, out, INFO, Redactor(), tmp_path)
    assert not out.exists() and not (tmp_path / "bundle.zip.partial").exists()


def test_a_missing_destination_folder_fails_cleanly(tmp_path: Path, logs: Path) -> None:
    with pytest.raises(OSError):
        export_bundle(logs, tmp_path / "none" / "b.zip", INFO, Redactor(), tmp_path)
    assert not (tmp_path / "none").exists()
