"""The sidecar build writes the built-in registration values into the frozen core only."""

import importlib.util
import signal
import subprocess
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

    def __call__(self, args: list[str], **kwargs: object) -> None:
        self.args = args
        self.seen = self.module.read_text(encoding="utf-8") if self.module.exists() else None
        if self.signal is not None:
            # Without a handler the signal would end the test run itself.
            assert callable(signal.getsignal(self.signal))
            signal.raise_signal(self.signal)
        if self.fails:
            raise subprocess.CalledProcessError(1, "PyInstaller")


@pytest.fixture
def pyinstaller(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakePyInstaller:
    (tmp_path / "src" / "scribe").mkdir(parents=True)
    fake = FakePyInstaller(tmp_path / "src" / "scribe" / "_builtin_values.py")

    def copy(*args: object, **kwargs: object) -> None:
        pass

    monkeypatch.setattr(build_sidecar, "ROOT", tmp_path)
    monkeypatch.setattr(build_sidecar, "target_triple", lambda: "fake-triple")
    monkeypatch.setattr(build_sidecar.subprocess, "run", fake)
    monkeypatch.setattr(build_sidecar.shutil, "copy2", copy)
    return fake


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
