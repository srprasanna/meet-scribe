"""Freeze the Python core with PyInstaller and place it where Tauri's externalBin expects it:
src-tauri/binaries/scribe-core-<rust target triple>[.exe]

Usage: uv run --group build python scripts/build_sidecar.py
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS = ROOT / "src" / "scribe" / "storage" / "migrations"


# windows-toasts is imported lazily (design D8), so name it and its WinRT
# namespace packages explicitly. Not verified in a packaged build yet.
WINDOWS_TOAST_ARGS = (
    ["--hidden-import", "windows_toasts", "--collect-submodules", "winrt"]
    if sys.platform == "win32"
    else []
)
# jeepney is imported lazily by the Linux adapter, so name it.
LINUX_NOTIFY_ARGS = ["--hidden-import", "jeepney"] if sys.platform.startswith("linux") else []


def target_triple() -> str:
    out = subprocess.run(["rustc", "-vV"], check=True, capture_output=True, text=True).stdout
    return next(line.split(": ", 1)[1] for line in out.splitlines() if line.startswith("host: "))


def main() -> None:
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--onefile",
            "--noconfirm",
            "--clean",
            "--name",
            "scribe-core",
            "--distpath",
            str(ROOT / "build" / "sidecar"),
            "--workpath",
            str(ROOT / "build" / "pyinstaller"),
            "--specpath",
            str(ROOT / "build"),
            "--paths",
            str(ROOT / "src"),
            # Alembic loads the revisions as files, not imports (design D11).
            "--add-data",
            f"{MIGRATIONS}{os.pathsep}scribe/storage/migrations",
            "--hidden-import",
            "alembic.ddl.sqlite",
            "--hidden-import",
            "sqlalchemy.dialects.sqlite",
            *WINDOWS_TOAST_ARGS,
            *LINUX_NOTIFY_ARGS,
            str(ROOT / "src" / "scribe" / "__main__.py"),
        ],
        check=True,
    )
    ext = ".exe" if sys.platform == "win32" else ""
    dest = ROOT / "src-tauri" / "binaries" / f"scribe-core-{target_triple()}{ext}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "build" / "sidecar" / f"scribe-core{ext}", dest)
    print(f"sidecar -> {dest.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
