"""Freeze the Python core with PyInstaller and place it where Tauri's externalBin expects it:
src-tauri/binaries/scribe-core-<rust target triple>[.exe]

The built-in app registration values are read from the environment and go into a module that
exists only while PyInstaller runs. They are never printed.

The core must have the shell's architecture: the build stops before PyInstaller when this Python
has another one, and checks the finished file before copying it.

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

from scribe.system.architecture import (
    UNKNOWN,
    app_architecture,
    display_name,
    file_architecture,
)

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


SUPPORTED = ("x86_64", "aarch64")


def program_name() -> str:
    return "scribe-core.exe" if sys.platform == "win32" else "scribe-core"


def target_triple() -> str:
    # In Cargo's folder, so that a toolchain override there counts.
    out = subprocess.run(
        ["rustc", "-vV"], check=True, capture_output=True, text=True, cwd=ROOT / "src-tauri"
    ).stdout
    return next(line.split(": ", 1)[1] for line in out.splitlines() if line.startswith("host: "))


def interpreter_name(triple: str) -> str:
    """uv's name for the Python that matches a Rust target."""
    version = (ROOT / ".python-version").read_text(encoding="utf-8").strip()
    arch = triple.split("-")[0]
    system, libc = ("windows", "none") if "-windows-" in triple else ("linux", "gnu")
    return f"cpython-{version}-{system}-{arch}-{libc}"


def check_interpreter(triple: str) -> None:
    """Stops the build unless this Python has the Rust target's architecture. The computer's own
    does not count: an x64 build on an ARM64 computer is fine."""
    python, target = app_architecture(), triple.split("-")[0]
    for what, arch in (("Python interpreter", python), ("Rust target", target)):
        if arch not in SUPPORTED:
            raise SystemExit(f"The {what}'s architecture is not supported: {arch}.")
    if python != target:
        name = interpreter_name(triple)
        raise SystemExit(
            f"Python is {display_name(python)} but the Rust target is {display_name(target)} "
            f"({triple}). The core must match the shell. Run `uv python install {name}`, "
            f"delete `.venv`, and run `uv sync --python {name}`."
        )


def check_result(path: Path, triple: str) -> None:
    found, expected = file_architecture(path) or UNKNOWN, triple.split("-")[0]
    if found != expected:
        raise SystemExit(
            f"{path.name} was built for {display_name(found)}, not {display_name(expected)}. "
            "It was not copied."
        )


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
    triple = target_triple()
    check_interpreter(triple)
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
    result = ROOT / "build" / "sidecar" / program_name()
    check_result(result, triple)
    dest = ROOT / "src-tauri" / "binaries" / f"scribe-core-{triple}{result.suffix}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(result, dest)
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
