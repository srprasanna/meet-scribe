import logging
import subprocess
from typing import Any

import pytest

from scribe.system.urlopen import SystemUrlOpener
from tests.fakes.openers import FakeUrlOpener

URL = "https://example.com/j?a=1;b=2&c=x%20y#f"


def _linux(calls: list[tuple[Any, Any]], env: dict[str, str] | None = None) -> SystemUrlOpener:
    return SystemUrlOpener("linux", run=lambda *a, **k: calls.append((a, k)), env=env or {})


def test_windows_uses_startfile_and_runs_nothing() -> None:
    seen: list[str] = []
    ran: list[Any] = []
    SystemUrlOpener("win32", run=lambda *a, **k: ran.append(a), startfile=seen.append).open(URL)
    assert seen == [URL] and ran == []


def test_windows_without_startfile_fails() -> None:
    with pytest.raises(OSError, match=r"^Opening links is not available$"):
        SystemUrlOpener("win32", startfile=None).open(URL)


def test_windows_startfile_failure_is_a_fixed_oserror() -> None:
    def boom(_: str) -> None:
        raise OSError(f"no handler for {URL}")

    with pytest.raises(OSError) as info:
        SystemUrlOpener("win32", startfile=boom).open(URL)
    assert "example.com" not in str(info.value) and info.value.__cause__ is None


def test_linux_passes_one_list_argument() -> None:
    calls: list[tuple[Any, Any]] = []
    env = {"LD_LIBRARY_PATH": "/tmp/_MEI1", "LD_LIBRARY_PATH_ORIG": "/usr/lib/x", "HOME": "/h"}
    _linux(calls, env).open(URL)
    args, kwargs = calls[0]
    assert args == (["xdg-open", URL],)
    assert kwargs["check"] is True and kwargs["timeout"] == 10 and not kwargs.get("shell")
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert kwargs["stdout"] == subprocess.DEVNULL and kwargs["stderr"] == subprocess.DEVNULL
    assert "capture_output" not in kwargs
    assert kwargs["env"]["LD_LIBRARY_PATH"] == "/usr/lib/x"
    assert "LD_LIBRARY_PATH_ORIG" not in kwargs["env"]


def test_scheme_is_normalised_to_lower_case() -> None:
    calls: list[tuple[Any, Any]] = []
    _linux(calls).open("HTTPS://Example.com/Path?Q=A")
    assert calls[0][0] == (["xdg-open", "https://Example.com/Path?Q=A"],)


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "ms-msdt:/id PCWDiagnostic",
        "custom://example.com/",
        "example.com/path",
        "//example.com/path",
        "-https://example.com",
        "--help",
        "https://example.com/\r\nX: y",
        "https://example.com/a\x00b",
        "https://example.com/a\tb",
        "https://example.com/a b",
        " https://example.com/",
        "https://example.com/ ",
        "",
        "   ",
        "https://example.com\\evil.com",
        "https://user@example.com/",
        "https://user:pw@example.com/",
        "https://example.com@evil.com/",
        "https:///path",
        "https://",
        "https://exa mple.com/",
        "https://exämple.com/",
        "https://example.com/a\u00a0b",
        "https://example.com/a\u2028b",
        "https://example.com/a\u2029b",
        "https://example.com/a\u200bb",
        "https://example.com/a\u3000b",
        "https://example.com/a\u202eb",
        "https://example.com/a\ufeffb",
        "https://example.com/" + "a" * 10_000,
        "https://x:99999/",
        "https://x:0/",
        "https://x:abc/",
        "https://-bad/",
        "https://x..y/",
        "https://.x/",
    ],
)
@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_refused_urls_raise_value_error_and_run_nothing(url: str, platform: str) -> None:
    calls: list[Any] = []
    opener = SystemUrlOpener(
        platform, run=lambda *a, **k: calls.append(a), startfile=calls.append, env={}
    )
    with pytest.raises(ValueError) as info:
        opener.open(url)
    assert url.strip() == "" or url not in str(info.value)
    assert calls == []


@pytest.mark.parametrize(
    "error",
    [
        subprocess.CalledProcessError(3, ["xdg-open", URL]),
        subprocess.TimeoutExpired(["xdg-open", URL], 10),
        FileNotFoundError(f"xdg-open {URL}"),
        PermissionError(f"xdg-open {URL}"),
    ],
)
def test_linux_failures_are_fixed_oserrors(error: Exception) -> None:
    def run(*args: Any, **kwargs: Any) -> None:
        raise error

    with pytest.raises(OSError) as info:
        SystemUrlOpener("linux", run=run, env={}).open(URL)
    exc = info.value
    assert "example.com" not in str(exc) and "example.com" not in repr(exc)
    assert exc.__cause__ is None and exc.__suppress_context__


def test_special_characters_stay_one_argument() -> None:
    calls: list[tuple[Any, Any]] = []
    url = "https://example.com/p;rm%20-rf?x=1&y=2;z=$(id)`id`|cat"
    _linux(calls).open(url)
    assert calls[0][0] == (["xdg-open", url],) and len(calls[0][0][0]) == 2


def test_unknown_platform_fails() -> None:
    calls: list[Any] = []
    with pytest.raises(OSError):
        SystemUrlOpener("darwin", run=lambda *a, **k: calls.append(a), env={}).open(URL)
    assert calls == []


def test_the_url_is_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    _linux([]).open(URL)
    SystemUrlOpener("win32", startfile=lambda _: None).open(URL)
    with pytest.raises(ValueError):
        SystemUrlOpener("linux").open("http://example.com/secret")
    assert all("example.com" not in r.getMessage() for r in caplog.records)


def test_fake_records_and_raises() -> None:
    fake = FakeUrlOpener()
    fake.open(URL)
    assert fake.urls == [URL]
    failing = FakeUrlOpener(OSError("x"))
    with pytest.raises(OSError):
        failing.open(URL)
    assert failing.urls == [URL]


@pytest.mark.parametrize("url", ["http://example.com/", "https://x:99999/", "https://a b/", ""])
def test_fake_refuses_what_the_real_opener_refuses(url: str) -> None:
    fake = FakeUrlOpener()
    with pytest.raises(ValueError):
        fake.open(url)
    assert fake.urls == []
