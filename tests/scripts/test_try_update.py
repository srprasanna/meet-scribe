"""The parts of the update test that do not need Windows."""

import importlib.util
import json
import platform
import shutil
import sys
import tomllib
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("try_update", ROOT / "scripts/try_update.py")
assert _spec is not None and _spec.loader is not None
try_update = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = try_update
_spec.loader.exec_module(try_update)


def test_a_version_is_changed_everywhere_it_is_compared(tmp_path: Path) -> None:
    for name in ("src/scribe/__init__.py", "pyproject.toml", "src-tauri/tauri.conf.json"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, tmp_path / name)
    for version in ("7.8.9", "7.8.10"):
        try_update.set_version(tmp_path, version)
        project = tomllib.loads((tmp_path / "pyproject.toml").read_text(encoding="utf-8"))
        config = json.loads((tmp_path / "src-tauri/tauri.conf.json").read_text(encoding="utf-8"))
        assert project["project"]["version"] == config["version"] == version
        code = (tmp_path / "src/scribe/__init__.py").read_text(encoding="utf-8")
        assert f'__version__ = "{version}"' in code


def test_the_feed_offers_each_build_its_own_file(tmp_path: Path) -> None:
    files = tmp_path / "files"
    files.mkdir()
    for item in try_update.BUILDS.values():
        (files / item.installer("0.1.1")).write_bytes(item.arch.encode())
        (files / f"{item.installer('0.1.1')}.sig").write_text(f"signed {item.arch}")
    try_update.write_feed(tmp_path, "0.1.1")
    server, asked = try_update.serve(files, port=0)
    here = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(f"{here}/latest.json") as response:
            platforms = json.load(response)["platforms"]
        assert len(platforms) == 11
        for item in try_update.BUILDS.values():
            entry = platforms[f"windows-{item.rust}-nsis"]
            assert entry["signature"] == f"signed {item.arch}"
            assert entry["url"].startswith(f"{try_update.SERVER}/")
            with urllib.request.urlopen(entry["url"].replace(try_update.SERVER, here)) as response:
                assert response.read() == item.arch.encode()
    finally:
        server.shutdown()
        server.server_close()
    assert asked == ["latest.json", *(b.installer("0.1.1") for b in try_update.BUILDS.values())]


def test_both_builds_use_exactly_this_python() -> None:
    # "3.15" alone is also satisfied by an alpha that was installed long ago.
    names = {item.python for item in try_update.BUILDS.values()}
    version = platform.python_version()
    assert names == {
        f"cpython-{version}-windows-aarch64-none",
        f"cpython-{version}-windows-x86_64-none",
    }


def test_only_finished_builds_are_kept(tmp_path: Path) -> None:
    item = try_update.BUILDS["arm64"]
    old, new = try_update.versions()
    names = [f"{item.installer(v)}{ending}" for v in (old, new) for ending in ("", ".sig")]
    for name in names:
        assert not try_update.is_built(tmp_path, item)
        (tmp_path / name).touch()
    assert try_update.is_built(tmp_path, item)
    assert not try_update.is_built(tmp_path, try_update.BUILDS["x64"])


def test_it_runs_on_windows_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(SystemExit):
        try_update.main(["clean"])


def test_the_uv_that_runs_the_script_is_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An older uv earlier on PATH does not know the newest versions of Python.
    name = "uv.exe" if sys.platform == "win32" else "uv"
    for folder in ("old", "new"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / name).touch(mode=0o755)
    monkeypatch.setenv("PATH", str(tmp_path / "old"))
    monkeypatch.setenv("UV", str(tmp_path / "new" / name))
    try_update.put_this_uv_first()
    found = shutil.which("uv")
    assert found is not None and Path(found).parent == tmp_path / "new"
