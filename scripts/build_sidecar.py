"""Freeze the Python core with PyInstaller and place it where Tauri's externalBin expects it:
src-tauri/binaries/scribe-core-<rust target triple>[.exe]

The built-in app registration values are read from the environment and go into a module that
exists only while PyInstaller runs. They are never printed.

Usage: uv run --group build python scripts/build_sidecar.py
"""

import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from types import FrameType

ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS = ROOT / "src" / "scribe" / "storage" / "migrations"

# The same names as scribe.core.builtin_registrations (a test keeps them equal).
MS_CLIENT_ID = "MEET_SCRIBE_MS_CLIENT_ID"
GOOGLE_CLIENT_ID = "MEET_SCRIBE_GOOGLE_CLIENT_ID"
GOOGLE_CLIENT_SECRET = "MEET_SCRIBE_GOOGLE_CLIENT_SECRET"
GOOGLE_VERIFIED = "MEET_SCRIBE_GOOGLE_VERIFIED"
ENV_NAMES = (MS_CLIENT_ID, GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, GOOGLE_VERIFIED)
VALUES_MODULE = "scribe._builtin_values"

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


def builtin_module_source(env: Mapping[str, str]) -> str | None:
    """The values module's text, or None when no registration value is set.

    Stops the build when Google has only one of its two values."""
    values = {name: env.get(name, "").strip() for name in ENV_NAMES}
    google = (GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET)
    unset = [name for name in google if not values[name]]
    if len(unset) == 1:
        raise SystemExit(f"Google's built-in registration is incomplete: {unset[0]} is not set.")
    if not any(values[name] for name in (MS_CLIENT_ID, *google)):
        return None
    return "".join(f"{name} = {value!r}\n" for name, value in values.items() if value)


@contextmanager
def stop_signals_raise() -> Iterator[None]:
    """Turn a request to stop into `SystemExit`, so that `finally` blocks run."""

    def stop(number: int, _frame: FrameType | None) -> None:
        raise SystemExit(128 + number)

    # Windows has no SIGHUP.
    names = ("SIGTERM", "SIGHUP")
    numbers = [getattr(signal, name) for name in names if hasattr(signal, name)]
    previous = [(number, signal.signal(number, stop)) for number in numbers]
    try:
        yield
    finally:
        for number, handler in previous:
            signal.signal(number, handler)


def main(env: Mapping[str, str] | None = None) -> None:
    env = os.environ if env is None else env
    module = ROOT / "src" / f"{VALUES_MODULE.replace('.', '/')}.py"
    # First, so that a build stopped below leaves no earlier build's values behind.
    module.unlink(missing_ok=True)
    source = builtin_module_source(env)
    if source is None:
        print("No built-in registration values: this build offers only your own app registration.")
        freeze([])
    else:
        vendors = [
            vendor
            for vendor, name in (("microsoft", MS_CLIENT_ID), ("google", GOOGLE_CLIENT_ID))
            if env.get(name, "").strip()
        ]
        print(f"Built-in registrations in this build: {', '.join(vendors)}.")
        with stop_signals_raise():
            try:
                module.write_text(source, encoding="utf-8")
                # The core imports it by name, so PyInstaller cannot find it.
                freeze(["--hidden-import", VALUES_MODULE])
            finally:
                module.unlink(missing_ok=True)
    ext = ".exe" if sys.platform == "win32" else ""
    dest = ROOT / "src-tauri" / "binaries" / f"scribe-core-{target_triple()}{ext}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "build" / "sidecar" / f"scribe-core{ext}", dest)
    print(f"sidecar -> {dest.relative_to(ROOT)}")


def freeze(extra_args: list[str]) -> None:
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
            *extra_args,
            str(ROOT / "src" / "scribe" / "__main__.py"),
        ],
        check=True,
    )


if __name__ == "__main__":
    main()
