import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from scribe.core.datadir import InstallType
from scribe.core.ports import DataUnavailable
from scribe.core.tray import TrayMenu
from scribe.core.updates import AvailableUpdate, UpdateService
from tests.fakes.recording import FakeRecording
from tests.fakes.settings import FakeSettings

START = datetime(2026, 1, 1, 12, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


class Unreadable(FakeSettings):
    def get(self, key: str) -> Any | None:
        raise DataUnavailable("no")


class Rig:
    def __init__(
        self,
        install_type: InstallType = "nsis",
        settings: FakeSettings | None = None,
        recording: FakeRecording | None = None,
    ) -> None:
        self.clock = Clock()
        self.settings = settings or FakeSettings()
        self.recording = recording or FakeRecording()
        self.tray_lines: list[str] = []
        self.install_type: InstallType = install_type
        self.service = self.make()

    def make(self) -> UpdateService:
        return UpdateService(
            self.settings,
            self.recording,
            self.install_type,
            TrayMenu(self.tray_lines.append),
            self.clock,
        )

    def tray_ids(self) -> list[str]:
        return [i["id"] for i in json.loads(self.tray_lines[-1].removeprefix("TRAY "))["items"]]


def test_building_the_service_does_not_touch_the_tray() -> None:
    assert Rig().tray_lines == []


def test_unreadable_settings_do_not_raise() -> None:
    view = Rig(settings=Unreadable()).service.view()
    assert view.last_success is None


def test_a_failed_result_keeps_the_last_success_and_the_update() -> None:
    rig = Rig()
    rig.service.record_result(True, AvailableUpdate("0.2.0", "notes"))
    rig.clock.now = START + timedelta(days=2)
    rig.service.record_result(False, None)
    view = rig.service.view()
    assert view.last_success == START
    assert view.available == AvailableUpdate("0.2.0", "notes")
    assert "update" in rig.tray_ids()


def test_an_up_to_date_result_clears_the_update_and_the_tray_item() -> None:
    rig = Rig()
    rig.service.record_result(True, AvailableUpdate("0.2.0", None))
    assert "update" in rig.tray_ids()
    rig.service.record_result(True, None)
    assert rig.service.view().available is None
    assert "update" not in rig.tray_ids()


def test_the_last_success_outlives_the_service() -> None:
    rig = Rig()
    rig.service.record_result(True, None)
    assert rig.make().view().last_success == START


def test_a_success_that_cannot_be_kept_records_nothing() -> None:
    rig = Rig()

    def fail(key: str, value: Any) -> None:
        raise DataUnavailable("no")

    rig.settings.set = fail  # type: ignore[method-assign]
    with pytest.raises(DataUnavailable):
        rig.service.record_result(True, AvailableUpdate("0.2.0", None))
    assert rig.service.view().available is None
    assert rig.tray_lines == []


def test_recording_blocks_the_install_with_a_reason() -> None:
    rig = Rig(recording=FakeRecording(True))
    view = rig.service.view()
    assert view.install_allowed is False
    assert view.blocked_reason and "recording" in view.blocked_reason
    rig.recording.active = False
    view = rig.service.view()
    assert view.install_allowed is True and view.blocked_reason is None


@pytest.mark.parametrize("kind", ["nsis", "msi", "appimage"])
def test_these_installs_update_themselves(kind: InstallType) -> None:
    view = Rig(kind).service.view()
    assert view.self_updating is True and view.install_allowed is True


@pytest.mark.parametrize("kind", ["deb", "unknown"])
def test_these_installs_are_not_updated_by_the_app(kind: InstallType) -> None:
    view = Rig(kind).service.view()
    assert view.self_updating is False
    assert view.install_allowed is False
    assert view.blocked_reason


def test_reset_forgets_the_update() -> None:
    rig = Rig()
    rig.service.record_result(True, AvailableUpdate("0.2.0", None))
    rig.service.reset()
    assert rig.service.view().available is None
    assert "update" not in rig.tray_ids()


def test_a_garbled_last_success_reads_as_none() -> None:
    rig = Rig()
    rig.settings.set("updates.last_success", "yesterday")
    assert rig.service.view().last_success is None


@pytest.mark.parametrize("action", ["record", "reset"])
def test_the_tray_is_told_without_the_service_lock_held(action: str) -> None:
    rig = Rig()
    held: list[bool] = []

    class Watching(TrayMenu):
        def set_update(self, version: str | None) -> None:
            held.append(rig.service._lock.locked())  # pyright: ignore[reportPrivateUsage]
            super().set_update(version)

    rig.service._tray = Watching(rig.tray_lines.append)  # pyright: ignore[reportPrivateUsage]
    if action == "record":
        rig.service.record_result(True, AvailableUpdate("0.2.0", None))
    else:
        rig.service.reset()
    assert held == [False]


class Observer:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def changed(self) -> None:
        self.calls.append("changed")

    def announce(self, update: AvailableUpdate) -> None:
        self.calls.append("announce " + update.version)


def _observed(settings: FakeSettings | None = None) -> tuple[UpdateService, Observer]:
    rig = Rig(settings=settings)
    observer = Observer()
    service = UpdateService(
        rig.settings, rig.recording, "nsis", TrayMenu(rig.tray_lines.append), rig.clock,
        observer=observer,
    )  # fmt: skip
    return service, observer


def test_announces_a_version_once_and_changed_each_time() -> None:
    service, observer = _observed()
    service.record_result(True, AvailableUpdate("2.0.0", None))
    service.record_result(True, AvailableUpdate("2.0.0", None))
    assert observer.calls == ["changed", "announce 2.0.0", "changed"]


def test_a_failed_result_tells_the_observer_nothing() -> None:
    service, observer = _observed()
    service.record_result(False, None)
    assert observer.calls == []


def test_no_update_changes_but_announces_nothing() -> None:
    service, observer = _observed()
    service.record_result(True, None)
    assert observer.calls == ["changed"]


class WriteFails(FakeSettings):
    def set(self, key: str, value: Any) -> None:
        if key == "updates.notified_version":
            raise DataUnavailable("no")
        super().set(key, value)


def test_unkept_notified_version_still_announces_once_per_process() -> None:
    service, observer = _observed(WriteFails())
    service.record_result(True, AvailableUpdate("2.0.0", None))
    service.record_result(True, AvailableUpdate("2.0.0", None))
    assert observer.calls.count("announce 2.0.0") == 1


def test_reset_forgets_the_notified_version_and_tells_the_observer() -> None:
    service, observer = _observed()
    service.record_result(True, AvailableUpdate("2.0.0", None))
    service.reset()
    service.record_result(True, AvailableUpdate("2.0.0", None))
    assert observer.calls.count("announce 2.0.0") == 2
    assert observer.calls[2] == "changed"


def test_updates_view_has_no_check_due() -> None:
    assert not hasattr(Rig().service.view(), "check_due")
