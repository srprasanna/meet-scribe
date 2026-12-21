"""The real wake and network watchers on this machine. Skipped by default.

    uv run pytest -m hardware tests/system/test_events_hardware.py -s

Each test starts the platform's real watcher and waits up to 120 s for one event while the
tester suspends and resumes the machine, or turns the network off and on. Steps and the
results table are in docs/calendar-manual-test.md. Event contents are never read or printed.
"""

import pytest

from scribe.system.events import UnavailableWatcher, default_watchers
from tests.system.event_wait import WatcherSkipped, wait_for_event

pytestmark = pytest.mark.hardware

TIMEOUT_S = 120.0


def _run(
    which: int,
    prompt: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    watcher = default_watchers()[which]
    name = ("Wake", "Network")[which]
    if isinstance(watcher, UnavailableWatcher):
        pytest.skip(f"{name} watching is not implemented on this platform")

    def say(text: str) -> None:
        with capsys.disabled():
            print(f"\n[{name}] {text}", flush=True)

    try:
        got = wait_for_event(watcher, prompt, TIMEOUT_S, say)
    except WatcherSkipped as exc:
        pytest.skip(f"{name} watcher unavailable here: {exc}")
    say("Event received." if got else "No event within the time limit.")
    assert got, f"no {name.lower()} event within {TIMEOUT_S:.0f} s"


def test_power_watcher_reports_resume_from_sleep(capsys: pytest.CaptureFixture[str]) -> None:
    _run(
        0,
        "Now put this machine to sleep (suspend), wait about 10 s, then wake it.",
        capsys,
    )


def test_network_watcher_reports_network_return(capsys: pytest.CaptureFixture[str]) -> None:
    _run(
        1,
        "Now turn the network off (Wi-Fi off or unplug the cable), wait about 10 s, "
        "then turn it back on and wait for it to connect.",
        capsys,
    )
