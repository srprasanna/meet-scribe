"""The sidecar build writes the built-in registration values into the frozen core only."""

import importlib.util
import platform
import signal
import subprocess
import sysconfig
from pathlib import Path

import pytest

from scribe.core.builtin_registrations import (
    ENV_NAMES,
    GOOGLE_CLIENT_ID,
    GOOGLE_CLIENT_SECRET,
    GOOGLE_VERIFIED,
    MS_CLIENT_ID,
    VALUES_MODULE,
)
from tests.fakes.binaries import ELF_ARM64, ELF_X64, elf
from tests.fakes.builtins import (
    FAKE_BUILTIN_ENV,
    FAKE_GOOGLE_CLIENT_ID,
    FAKE_GOOGLE_SECRET,
    FAKE_MS_CLIENT_ID,
)

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("build_sidecar", ROOT / "scripts/build_sidecar.py")
assert _spec is not None and _spec.loader is not None
build_sidecar = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_sidecar)

NO_VALUES_MESSAGE = (
    "No built-in registration values: this build offers only your own app registration."
)
FAKE_VALUES = (FAKE_MS_CLIENT_ID, FAKE_GOOGLE_CLIENT_ID, FAKE_GOOGLE_SECRET)


class FakePyInstaller:
    """Stands in for `subprocess.run`: records the arguments and the values module it saw."""

    def __init__(self, module: Path) -> None:
        self.module = module
        self.args: list[str] = []
        self.seen: str | None = None
        self.fails = False
        self.signal: int | None = None
        self.result = module.parents[2] / "build" / "sidecar" / build_sidecar.program_name()
        self.output = elf(ELF_X64)

    def __call__(self, args: list[str], **kwargs: object) -> None:
        self.args = args
        self.seen = self.module.read_text(encoding="utf-8") if self.module.exists() else None
        if self.signal is not None:
            # Without a handler the signal would end the test run itself.
            assert callable(signal.getsignal(self.signal))
            signal.raise_signal(self.signal)
        if self.fails:
            raise subprocess.CalledProcessError(1, "PyInstaller")
        self.result.parent.mkdir(parents=True, exist_ok=True)
        self.result.write_bytes(self.output)


@pytest.fixture
def pyinstaller(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakePyInstaller:
    (tmp_path / "src" / "scribe").mkdir(parents=True)
    (tmp_path / ".python-version").write_text("3.15\n", encoding="utf-8")
    fake = FakePyInstaller(tmp_path / "src" / "scribe" / "_builtin_values.py")
    monkeypatch.setattr(build_sidecar, "ROOT", tmp_path)
    built_for(monkeypatch, "x86_64", "x86_64-unknown-linux-gnu")
    monkeypatch.setattr(build_sidecar.subprocess, "run", fake)
    return fake


def built_for(monkeypatch: pytest.MonkeyPatch, python: str, triple: str) -> None:
    monkeypatch.setattr(build_sidecar, "app_architecture", lambda: python)
    monkeypatch.setattr(build_sidecar, "target_triple", lambda: triple)


def sidecar(tmp_path: Path, triple: str) -> Path:
    """Where the core for `triple` goes, on the system the tests run on."""
    suffix = Path(build_sidecar.program_name()).suffix
    return tmp_path / "src-tauri" / "binaries" / f"scribe-core-{triple}{suffix}"


def values_in(source: str | None) -> dict[str, str]:
    assert source is not None
    namespace: dict[str, str] = {}
    exec(source, namespace)
    return {name: value for name, value in namespace.items() if name != "__builtins__"}


def hidden_imports(args: list[str]) -> list[str]:
    return [args[i + 1] for i, arg in enumerate(args) if arg == "--hidden-import"]


def test_values_are_in_the_module_during_the_build_only(pyinstaller: FakePyInstaller) -> None:
    build_sidecar.main(FAKE_BUILTIN_ENV)

    assert values_in(pyinstaller.seen) == dict(FAKE_BUILTIN_ENV)
    assert not pyinstaller.module.exists()
    assert VALUES_MODULE in hidden_imports(pyinstaller.args)


def test_the_module_is_removed_when_the_build_fails(pyinstaller: FakePyInstaller) -> None:
    pyinstaller.fails = True

    with pytest.raises(subprocess.CalledProcessError):
        build_sidecar.main(FAKE_BUILTIN_ENV)

    assert pyinstaller.seen is not None
    assert not pyinstaller.module.exists()


@pytest.mark.parametrize("env", [{}, {name: "  \n" for name in ENV_NAMES}, {GOOGLE_VERIFIED: "1"}])
def test_without_values_nothing_is_written_and_a_stale_module_goes(
    pyinstaller: FakePyInstaller, capsys: pytest.CaptureFixture[str], env: dict[str, str]
) -> None:
    pyinstaller.module.write_text("stale = 1\n", encoding="utf-8")

    build_sidecar.main(env)

    assert pyinstaller.args
    assert pyinstaller.seen is None
    assert not pyinstaller.module.exists()
    assert VALUES_MODULE not in hidden_imports(pyinstaller.args)
    assert NO_VALUES_MESSAGE in capsys.readouterr().out


@pytest.mark.parametrize(
    ("given", "unset"),
    [(GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET), (GOOGLE_CLIENT_SECRET, GOOGLE_CLIENT_ID)],
)
def test_half_a_google_registration_stops_the_build(
    pyinstaller: FakePyInstaller, given: str, unset: str
) -> None:
    env = {MS_CLIENT_ID: FAKE_MS_CLIENT_ID, given: FAKE_BUILTIN_ENV[given], unset: " "}

    with pytest.raises(SystemExit) as stopped:
        build_sidecar.main(env)

    message = str(stopped.value)
    assert unset in message
    assert given not in message
    assert not any(value in message for value in FAKE_VALUES)
    assert not pyinstaller.args
    assert not pyinstaller.module.exists()


def test_a_stale_module_goes_when_half_a_google_registration_stops_the_build(
    pyinstaller: FakePyInstaller,
) -> None:
    pyinstaller.module.write_text("stale = 1\n", encoding="utf-8")

    with pytest.raises(SystemExit):
        build_sidecar.main({GOOGLE_CLIENT_ID: FAKE_GOOGLE_CLIENT_ID})

    assert not pyinstaller.module.exists()


@pytest.mark.parametrize("name", ["SIGTERM", "SIGHUP"])
def test_the_module_is_removed_when_the_build_is_told_to_stop(
    pyinstaller: FakePyInstaller, name: str
) -> None:
    number = getattr(signal, name, None)
    if number is None:
        pytest.skip(f"no {name} here")
    before = signal.getsignal(number)
    pyinstaller.signal = number

    with pytest.raises(SystemExit) as stopped:
        build_sidecar.main(FAKE_BUILTIN_ENV)

    assert stopped.value.code == 128 + number
    assert pyinstaller.seen is not None
    assert not pyinstaller.module.exists()
    assert signal.getsignal(number) == before


def test_quotes_and_backslashes_survive() -> None:
    value = """a'b"c\\d\\"""
    env = {GOOGLE_CLIENT_ID: value, GOOGLE_CLIENT_SECRET: f"'''{value}"}

    assert values_in(build_sidecar.builtin_module_source(env)) == env


def test_surrounding_whitespace_is_stripped() -> None:
    env = {MS_CLIENT_ID: f"  {FAKE_MS_CLIENT_ID}\r\n"}

    assert values_in(build_sidecar.builtin_module_source(env)) == {MS_CLIENT_ID: FAKE_MS_CLIENT_ID}


@pytest.mark.parametrize(
    ("env", "vendors"),
    [
        (FAKE_BUILTIN_ENV, "microsoft, google"),
        ({MS_CLIENT_ID: FAKE_MS_CLIENT_ID}, "microsoft"),
    ],
)
def test_the_output_names_vendors_and_no_value(
    pyinstaller: FakePyInstaller,
    capsys: pytest.CaptureFixture[str],
    env: dict[str, str],
    vendors: str,
) -> None:
    build_sidecar.main(env)

    captured = capsys.readouterr()
    assert f"Built-in registrations in this build: {vendors}." in captured.out
    assert not any(value in captured.out + captured.err for value in FAKE_VALUES)


def test_the_environment_is_read_by_default(
    pyinstaller: FakePyInstaller, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(MS_CLIENT_ID, FAKE_MS_CLIENT_ID)

    build_sidecar.main()

    assert values_in(pyinstaller.seen) == {MS_CLIENT_ID: FAKE_MS_CLIENT_ID}


def test_the_names_match_the_core() -> None:
    assert build_sidecar.ENV_NAMES == ENV_NAMES
    assert build_sidecar.VALUES_MODULE == VALUES_MODULE


@pytest.mark.parametrize(
    ("python", "triple", "names", "interpreter"),
    [
        ("x86_64", "aarch64-pc-windows-msvc", "x64 ARM64", "cpython-3.15-windows-aarch64-none"),
        ("aarch64", "x86_64-pc-windows-msvc", "ARM64 x64", "cpython-3.15-windows-x86_64-none"),
        ("x86_64", "aarch64-unknown-linux-gnu", "x64 ARM64", "cpython-3.15-linux-aarch64-gnu"),
        ("aarch64", "x86_64-unknown-linux-gnu", "ARM64 x64", "cpython-3.15-linux-x86_64-gnu"),
    ],
)
def test_a_mismatch_stops_before_pyinstaller(
    pyinstaller: FakePyInstaller,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    python: str,
    triple: str,
    names: str,
    interpreter: str,
) -> None:
    built_for(monkeypatch, python, triple)
    earlier = sidecar(tmp_path, triple)
    earlier.parent.mkdir(parents=True)
    earlier.write_bytes(b"earlier build")
    pyinstaller.module.write_text("stale = 1\n", encoding="utf-8")

    with pytest.raises(SystemExit) as stopped:
        build_sidecar.main(FAKE_BUILTIN_ENV)

    found, expected = names.split()
    assert str(stopped.value) == (
        f"Python is {found} but the Rust target is {expected} ({triple}). "
        "The core must match the shell. "
        f"Run `uv python install {interpreter}`, delete `.venv`, "
        f"and run `uv sync --python {interpreter}`."
    )
    assert not pyinstaller.args
    assert not pyinstaller.module.exists()
    assert [f.name for f in earlier.parent.iterdir()] == [earlier.name]
    assert earlier.read_bytes() == b"earlier build"


def test_x64_throughout_on_an_arm64_computer_builds(
    pyinstaller: FakePyInstaller, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The real detection: only the computer is ARM64.
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(platform, "machine", lambda: "ARM64")
    monkeypatch.setattr(sysconfig, "get_platform", lambda: "win-amd64")
    triple = "x86_64-pc-windows-msvc"
    monkeypatch.setattr(build_sidecar, "target_triple", lambda: triple)

    build_sidecar.main({})

    assert sidecar(tmp_path, triple).read_bytes() == pyinstaller.output


@pytest.mark.parametrize(
    ("python", "triple", "named"),
    [
        ("riscv64", "x86_64-unknown-linux-gnu", "riscv64"),
        ("unknown", "x86_64-unknown-linux-gnu", "unknown"),
        ("win32", "i686-pc-windows-msvc", "win32"),
        ("x86_64", "i686-pc-windows-msvc", "i686"),
    ],
)
def test_an_unsupported_architecture_is_named(
    pyinstaller: FakePyInstaller,
    monkeypatch: pytest.MonkeyPatch,
    python: str,
    triple: str,
    named: str,
) -> None:
    built_for(monkeypatch, python, triple)

    with pytest.raises(SystemExit) as stopped:
        build_sidecar.main({})

    assert named in str(stopped.value) and "not supported" in str(stopped.value)
    assert not pyinstaller.args


@pytest.mark.parametrize(("output", "found"), [(elf(ELF_ARM64), "ARM64"), (b"text", "unknown")])
def test_a_result_of_the_wrong_architecture_is_not_copied(
    pyinstaller: FakePyInstaller, tmp_path: Path, output: bytes, found: str
) -> None:
    pyinstaller.output = output
    earlier = sidecar(tmp_path, "x86_64-unknown-linux-gnu")
    earlier.parent.mkdir(parents=True)
    earlier.write_bytes(b"earlier build")

    with pytest.raises(SystemExit) as stopped:
        build_sidecar.main({})

    message = str(stopped.value)
    assert found in message and "x64" in message and pyinstaller.result.name in message
    assert earlier.read_bytes() == b"earlier build"


def test_the_target_is_read_where_cargo_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[object] = []

    def rustc(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen.append(kwargs.get("cwd"))
        return subprocess.CompletedProcess(args, 0, "rustc 1\nhost: aarch64-pc-windows-msvc\n")

    monkeypatch.setattr(build_sidecar.subprocess, "run", rustc)
    assert build_sidecar.target_triple() == "aarch64-pc-windows-msvc"
    assert seen == [ROOT / "src-tauri"]
