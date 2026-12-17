"""The platform services fit together: a scheduled update check ends in a notification whose
Install action brings the window forward, with fakes for the feed, the notifier and the shell."""

import json
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from scribe.core.ports import NotificationAction
from scribe.events.models import CoreEvent, NoticesChanged, UpdateChanged
from scribe.jobs.records import JobStatus
from scribe.server.app import create_app
from scribe.server.services import (
    DATA_DIR_ENV,
    INSTALL_TYPE_ENV,
    Services,
    build_services,
)
from tests.fakes.credentials import FakeBackend
from tests.fakes.notifier import FakeNotifier
from tests.fakes.recording import FakeRecording
from tests.jobs.clock import FakeClock
from tests.jobs.test_update_check import FEED_URL, NOW, feed, serving

TOKEN = "e2e-token"
TITLE = "Update ready to install"


class Rig:
    def __init__(
        self,
        root: Path,
        notifier: FakeNotifier,
        recording: FakeRecording | None = None,
    ) -> None:
        self.lines: list[str] = []
        self.notifier = notifier
        self.events: list[CoreEvent] = []
        env = {DATA_DIR_ENV: str(root), INSTALL_TYPE_ENV: "msi"}
        built = build_services(env, emit=self.lines.append, backend=FakeBackend())
        overrides: dict[str, object] = {
            "sender": notifier,
            "clock": FakeClock(NOW).now,
            "update_feed": FEED_URL,
            "http": serving(feed("newer")),
        }
        if recording is not None:
            overrides["recording"] = recording
        self.services: Services = replace(built, **overrides)
        self.services.events.publish = self.events.append  # type: ignore[method-assign]
        self.client = TestClient(
            create_app(TOKEN, self.services), headers={"Authorization": f"Bearer {TOKEN}"}
        )

    def check_now(self) -> None:
        """Runs the scheduled update check that is due, as the runner's tick would."""
        self.services.schedule_jobs()
        self.services.jobs.start()
        self.services.jobs.tick()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            jobs = self.services.job_store.list(limit=100)
            if jobs and all(job.status is not JobStatus.RUNNING for job in jobs):
                return
            time.sleep(0.01)
        raise AssertionError("the update check did not finish")

    def show_lines(self) -> list[str]:
        return [line for line in self.lines if line.startswith("SHOW ")]

    def close(self) -> None:
        self.services.jobs.stop()
        self.services.db.close()


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    made = Rig(tmp_path, FakeNotifier())
    yield made
    made.close()


def test_update_found_notifies_publishes_and_install_shows_the_window(rig: Rig) -> None:
    rig.check_now()

    [sent] = rig.notifier.sent
    assert sent.title == TITLE
    assert sent.actions == (NotificationAction("install_update", "Install"),)
    assert UpdateChanged() in rig.events
    assert rig.events.count(UpdateChanged()) == 1

    body = rig.client.get("/updates").json()
    assert body["available"]["version"] == "v0.2.0"

    assert rig.show_lines() == []
    rig.notifier.activate(sent.id, "install_update")
    assert rig.show_lines() == ['SHOW {"page": "/settings/updates?install=1"}']
    assert json.loads(rig.show_lines()[0][5:]) == {"page": "/settings/updates?install=1"}


def test_install_while_recording_does_not_show_and_posts_a_notice_with_the_reason(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path, FakeNotifier(), FakeRecording(True))
    try:
        rig.check_now()
        [sent] = rig.notifier.sent
        rig.notifier.activate(sent.id, "install_update")
        assert rig.show_lines() == []
        [blocked] = [n for n in rig.notifier.sent if n.title == "Update not installed"]
        assert "recording" in blocked.body
        assert blocked.body == rig.services.updates.view().blocked_reason
    finally:
        rig.close()


def test_category_off_sends_nothing_but_the_update_is_still_recorded(rig: Rig) -> None:
    assert (
        rig.client.put("/notifications/settings/updates", json={"enabled": False}).status_code
        == 204
    )
    rig.check_now()
    assert rig.notifier.sent == []
    assert rig.client.get("/updates").json()["available"]["version"] == "v0.2.0"
    assert UpdateChanged() in rig.events


def test_unavailable_notifier_falls_back_to_a_notice_and_publishes_notices_changed(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path, FakeNotifier(available=False))
    try:
        rig.check_now()
        assert rig.notifier.sent == []
        [notice] = rig.services.notifications.notices()
        assert notice.title == TITLE
        assert NoticesChanged() in rig.events
    finally:
        rig.close()
