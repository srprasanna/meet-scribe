import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest


def test_sidecar_prints_ready_serves_health_and_exits_on_stdin_close() -> None:
    proc = subprocess.Popen(
        [sys.executable, "-m", "scribe"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "SCRIBE_CORE_TOKEN": "tok"},
    )
    try:
        assert proc.stdout is not None and proc.stdin is not None
        line = proc.stdout.readline()
        assert line.startswith("READY ")
        ready = json.loads(line.removeprefix("READY "))
        assert "token" not in ready
        req = urllib.request.Request(
            f"http://127.0.0.1:{ready['port']}/health", headers={"Authorization": "Bearer tok"}
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            assert json.load(resp)["status"] == "ok"
        proc.stdin.close()
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()


def test_sidecar_exits_when_stdin_is_null_device() -> None:
    # Regression: on Windows, NUL reports isatty() == True, so an isatty-gated watchdog never
    # started and the core ran forever (CI bundle job hit its 60 s timeout).
    proc = subprocess.Popen(
        [sys.executable, "-m", "scribe"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "SCRIBE_CORE_TOKEN": "tok"},
    )
    try:
        assert proc.stdout is not None
        assert proc.stdout.readline().startswith("READY ")
        assert proc.wait(timeout=15) == 0
    finally:
        if proc.poll() is None:
            proc.kill()


@pytest.mark.parametrize("writable", [True, False])
def test_sidecar_prepares_data_folder_and_serves_even_when_it_cannot(
    tmp_path: Path, writable: bool
) -> None:
    root = tmp_path / "data"
    if not writable:
        root.write_text("not a folder")
    proc = subprocess.Popen(
        [sys.executable, "-m", "scribe"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "SCRIBE_CORE_TOKEN": "tok", "SCRIBE_DATA_DIR": str(root)},
    )
    try:
        assert proc.stdout is not None and proc.stdin is not None
        ready = json.loads(proc.stdout.readline().removeprefix("READY "))
        req = urllib.request.Request(
            f"http://127.0.0.1:{ready['port']}/health", headers={"Authorization": "Bearer tok"}
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            assert json.load(resp)["status"] == "ok"
        assert (root / "logs").is_dir() is writable
        proc.stdin.close()
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
