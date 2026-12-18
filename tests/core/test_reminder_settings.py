"""The reminder lead-time setting: 0 to 60 whole minutes, 2 until changed."""

import logging
from typing import Any

import pytest

from scribe.core.ports import ChangeArea, DataUnavailable
from scribe.core.reminder_settings import InvalidLeadTime, ReminderSettings
from tests.fakes.settings import FakeSettings

KEY = "reminders.lead_minutes"


class Notifier:
    def __init__(self) -> None:
        self.areas: list[ChangeArea] = []

    def notify(self, area: ChangeArea) -> None:
        self.areas.append(area)


class BrokenNotifier:
    def notify(self, area: ChangeArea) -> None:
        raise RuntimeError("no")


class Unreadable(FakeSettings):
    def get(self, key: str) -> Any | None:
        raise DataUnavailable("no")


class Unwritable(FakeSettings):
    def set(self, key: str, value: Any) -> None:
        raise DataUnavailable("no")


def make() -> tuple[ReminderSettings, FakeSettings, Notifier]:
    store, notifier = FakeSettings(), Notifier()
    return ReminderSettings(store, notifier), store, notifier


def test_default_is_two() -> None:
    assert make()[0].lead_minutes() == 2


@pytest.mark.parametrize("value", [0, 1, 10, 60])
def test_valid_values_are_stored_and_read_back(value: int) -> None:
    settings, store, notifier = make()
    settings.set_lead_minutes(value)
    assert store.get(KEY) == value
    assert settings.lead_minutes() == value
    assert notifier.areas == ["reminders"]


@pytest.mark.parametrize("value", [-1, 61, 2.5, "3", None, True, False, 2.0, [3]])
def test_invalid_values_are_refused_and_the_old_value_kept(value: Any) -> None:
    settings, store, notifier = make()
    settings.set_lead_minutes(10)
    notifier.areas.clear()
    with pytest.raises(InvalidLeadTime):
        settings.set_lead_minutes(value)
    assert settings.lead_minutes() == 10
    assert store.get(KEY) == 10
    assert notifier.areas == []


def test_invalid_lead_time_is_a_value_error() -> None:
    assert issubclass(InvalidLeadTime, ValueError)


@pytest.mark.parametrize("stored", ["3", 2.5, -1, 61, True, None, [1], {"a": 1}, 1e300])
def test_unreadable_stored_value_reads_as_the_default(stored: Any) -> None:
    settings, store, _ = make()
    store.set(KEY, stored)
    assert settings.lead_minutes() == 2


def test_unavailable_store_reads_as_the_default() -> None:
    assert ReminderSettings(Unreadable(), Notifier()).lead_minutes() == 2


def test_failed_write_raises_and_tells_no_one() -> None:
    notifier = Notifier()
    settings = ReminderSettings(Unwritable(), notifier)
    with pytest.raises(DataUnavailable):
        settings.set_lead_minutes(5)
    assert notifier.areas == []


def test_failing_notifier_neither_undoes_the_write_nor_raises(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = FakeSettings()
    settings = ReminderSettings(store, BrokenNotifier())
    with caplog.at_level(logging.INFO):
        settings.set_lead_minutes(7)
    assert store.get(KEY) == 7
    assert settings.lead_minutes() == 7
    assert any(r.levelno == logging.WARNING for r in caplog.records)
