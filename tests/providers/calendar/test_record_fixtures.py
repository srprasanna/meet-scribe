"""The fixture recorder and the live-test support, exercised without any network: the real
provider classes run over the synthetic hand-built recordings.
"""

import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx2
import pytest

from tests.providers.calendar.cases import CASES
from tests.providers.calendar.live_support import (
    ENV_VARS,
    build_provider,
    credentials_from_env,
    describe_missing,
)
from tests.providers.calendar.recording_hygiene import scan_text

SCRIPT = Path(__file__).parents[3] / "scripts" / "record_calendar_fixtures.py"
NOW = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)

MS_ENV = {
    "SCRIBE_LIVE_MS_CLIENT_ID": "synthetic-client",
    "SCRIBE_LIVE_MS_AUTHORITY": "organizations",
    "SCRIBE_LIVE_MS_REFRESH_TOKEN": "synthetic-refresh",
}
GOOGLE_ENV = {
    "SCRIBE_LIVE_GOOGLE_CLIENT_ID": "synthetic-client.example.invalid",
    "SCRIBE_LIVE_GOOGLE_CLIENT_SECRET": "synthetic-secret",
    "SCRIBE_LIVE_GOOGLE_REFRESH_TOKEN": "synthetic-refresh",
}


@pytest.fixture(scope="module")
def script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("record_calendar_fixtures", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # importing must not run anything
    return module


class _Incremental(httpx2.BaseTransport):
    """Serves the recorded first read, or the recorded empty delta once a position is sent."""

    def __init__(self, vendor: str) -> None:
        case = next(c for c in CASES if c.id == vendor)
        self.first = case.transport("first_sync")
        self.delta = case.transport("empty_delta")

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        incremental = any(m in url for m in ("deltatoken", "skiptoken", "syncToken"))
        return (self.delta if incremental else self.first).handle_request(request)


def test_the_documented_variables_are_the_ones_the_code_reads() -> None:
    names = {n for required, optional in ENV_VARS.values() for n in (*required, *optional)}
    assert names == set(MS_ENV) | set(GOOGLE_ENV)
    readme = (Path(__file__).parent / "fixtures" / "README.md").read_text()
    for name in names:
        assert name in readme


def test_credentials_need_every_required_variable() -> None:
    assert credentials_from_env("microsoft", {}) is None
    assert describe_missing("google", {"SCRIBE_LIVE_GOOGLE_CLIENT_ID": "x"}) == [
        "SCRIBE_LIVE_GOOGLE_CLIENT_SECRET",
        "SCRIBE_LIVE_GOOGLE_REFRESH_TOKEN",
    ]
    ms = credentials_from_env(
        "microsoft", {k: v for k, v in MS_ENV.items() if "AUTHORITY" not in k}
    )
    assert ms is not None and "authority" not in ms.registration.values
    assert "synthetic-refresh" not in repr(ms)


def test_the_script_is_importable_without_running(script: ModuleType) -> None:
    assert callable(script.main)


def test_the_script_without_credentials_names_variables_and_exits(
    script: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    assert script.main(["--vendor", "all"], env={}) == 2
    out = capsys.readouterr()
    assert "SCRIBE_LIVE_MS_CLIENT_ID" in out.err + out.out


@pytest.mark.parametrize(
    ("vendor", "env", "expected"),
    [
        ("microsoft", MS_ENV, {"token", "me", "calendars", "first_sync", "empty_delta"}),
        ("google", GOOGLE_ENV, {"token", "calendars", "first_sync", "empty_delta"}),
    ],
)
def test_record_captures_the_real_code_path(
    script: ModuleType, vendor: str, env: dict[str, str], expected: set[str]
) -> None:
    credentials = credentials_from_env(vendor, env)
    assert credentials is not None
    captured = script.record(credentials, transport=_Incremental(vendor), clock=lambda: NOW)
    assert set(captured) == expected
    assert all(rec["status"] == 200 for rec in captured.values())
    assert captured["first_sync"]["body"] != captured["empty_delta"]["body"]


def test_live_support_syncs_without_sign_in(script: ModuleType) -> None:
    credentials = credentials_from_env("google", GOOGLE_ENV)
    assert credentials is not None
    live = build_provider(credentials, transport=_Incremental("google"), clock=lambda: NOW)
    assert [c.id for c in live.provider.list_calendars(live.account)]
    stored = live.secrets.tokens(live.account.id)
    assert stored is not None and stored.access_token  # refreshed from the refresh token


def test_prepare_sanitises_and_keeps_only_the_retry_after_header(script: ModuleType) -> None:
    raw = {
        "token": {
            "status": 200,
            "headers": {
                "retry-after": "3",
                "set-cookie": "session=abcdefabcdefabcdefabcdefabcdefabcdef",
            },
            "body": {"access_token": "A" * 40, "refresh_token": "B" * 40, "expires_in": 3599},
        },
        "calendars": {
            "status": 200,
            "headers": {},
            "body": {"items": [{"id": "jane.roe@corp-fake.test", "summary": "Jane Roe"}]},
        },
    }
    prepared = script.prepare(raw)
    text = json.dumps(prepared)
    assert scan_text(text) == []
    assert prepared["token"]["headers"] == {"retry-after": "3"}
    assert prepared["token"]["body"]["expires_in"] == 3599
    assert "corp-fake" not in text and "Jane" not in text
    assert set(prepared["token"]) == {"status", "headers", "body"}


def test_write_goes_to_the_recordings_folder_and_round_trips(
    script: ModuleType, tmp_path: Path
) -> None:
    credentials = credentials_from_env("google", GOOGLE_ENV)
    assert credentials is not None
    captured = script.record(credentials, transport=_Incremental("google"), clock=lambda: NOW)
    written = script.write(tmp_path, "google", script.prepare(captured))
    assert sorted(p.name for p in written) == [
        "calendars.json",
        "empty_delta.json",
        "first_sync.json",
        "token.json",
    ]
    assert all(p.parent == tmp_path / "google" for p in written)
    body: Any = json.loads((tmp_path / "google" / "first_sync.json").read_text())
    assert set(body) == {"status", "headers", "body"}


def test_the_script_refuses_when_its_own_scan_finds_something(
    script: ModuleType, tmp_path: Path
) -> None:
    dirty = {
        "first_sync": {"status": 200, "headers": {}, "body": {"mail": "jane.roe@corp-fake.test"}}
    }
    with pytest.raises(script.RecordingRefused):
        script.write(tmp_path, "google", dirty)  # not sanitised on purpose
    assert list(tmp_path.rglob("*.json")) == []


def test_the_default_run_writes_nothing(
    script: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = script.main(
        ["--vendor", "google"],
        env=GOOGLE_ENV,
        transport=_Incremental("google"),
        root=tmp_path,
    )
    assert code == 0
    assert list(tmp_path.rglob("*.json")) == []
    code = script.main(
        ["--vendor", "google", "--write"],
        env=GOOGLE_ENV,
        transport=_Incremental("google"),
        root=tmp_path,
    )
    assert code == 0
    assert (tmp_path / "google" / "first_sync.json").exists()
    shown = capsys.readouterr()
    assert "synthetic-refresh" not in shown.out + shown.err
