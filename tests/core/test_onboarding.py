"""Setup steps and the user's progress through them, with in-memory settings."""

import threading
from typing import Any

import pytest

from scribe.core.onboarding import FOUNDATION_STEPS, SETUP_STEPS, Onboarding, OnboardingStep
from scribe.core.ports import DataBeingReplaced, DataUnavailable
from tests.fakes.settings import FakeSettings


def statuses(onboarding: Onboarding) -> dict[str, str]:
    return {step.id: step.status for step in onboarding.view().steps}


def test_first_run() -> None:
    v = Onboarding(FakeSettings()).view()
    assert v.open and v.current == "credential-store" and v.new_steps == []
    assert [x.status for x in v.steps] == ["pending"] * len(SETUP_STEPS)


def test_steps_are_in_their_defined_order() -> None:
    steps = (*FOUNDATION_STEPS, OnboardingStep("devices", 15))
    v = Onboarding(FakeSettings(), steps).view()
    ids = [x.id for x in v.steps]
    assert ids == ["credential-store", "devices", "start-at-login", "update-checks"]


def test_quit_during_setup_resumes_at_first_untouched() -> None:
    s = FakeSettings()
    o = Onboarding(s)
    o.record("credential-store", "done")
    o.record("start-at-login", "skipped")
    assert Onboarding(s).view().current == "update-checks"
    assert Onboarding(s).view().open


def test_setup_closes_when_no_step_is_pending() -> None:
    s = FakeSettings()
    o = Onboarding(s, FOUNDATION_STEPS)
    o.record("credential-store", "done")
    o.record("start-at-login", "skipped")
    o.record("update-checks", "done")
    v = Onboarding(s, FOUNDATION_STEPS).view()
    assert not v.open and v.current == "start-at-login" and v.new_steps == []


def test_a_completed_setup_has_no_current_step() -> None:
    o = Onboarding(FakeSettings(), FOUNDATION_STEPS)
    for step in FOUNDATION_STEPS:
        o.record(step.id, "done")
    assert o.view().current is None


def test_leave_then_resume_goes_to_first_not_done() -> None:
    s = FakeSettings()
    o = Onboarding(s)
    o.record("credential-store", "skipped")
    o.leave()
    v = Onboarding(s).view()
    assert not v.open and v.current == "credential-store"
    assert v.steps[0].status == "skipped"


def test_added_step_is_announced_not_forced() -> None:
    s = FakeSettings()
    Onboarding(s).leave()
    more = (*FOUNDATION_STEPS, OnboardingStep("devices", 15))
    v = Onboarding(s, more).view()
    assert not v.open and v.new_steps == ["devices"] and [x.id for x in v.steps][1] == "devices"


def test_an_added_step_keeps_earlier_progress_and_is_new_until_seen() -> None:
    s = FakeSettings()
    for step in FOUNDATION_STEPS:
        Onboarding(s, FOUNDATION_STEPS).record(step.id, "done")
    more = Onboarding(s, (*FOUNDATION_STEPS, OnboardingStep("devices", 15)))
    assert statuses(more)["credential-store"] == "done"
    assert more.view().current == "devices" and not more.view().open
    more.record("devices", "skipped")
    assert more.view().new_steps == [] and not more.view().open


def test_leaving_again_stops_announcing_added_steps() -> None:
    s = FakeSettings()
    Onboarding(s).leave()
    more = Onboarding(s, (*FOUNDATION_STEPS, OnboardingStep("devices", 15)))
    more.leave()
    assert more.view().new_steps == []


@pytest.mark.parametrize(
    "stored",
    [
        "text",
        [],
        {},
        {"statuses": [], "closed_with": None},
        {"statuses": {}, "closed_with": "all"},
        {"statuses": {"credential-store": "maybe"}, "closed_with": None},
    ],
)
def test_a_malformed_stored_value_is_a_first_run(stored: object) -> None:
    s = FakeSettings()
    s.set("onboarding", stored)
    o = Onboarding(s)
    assert o.view().open and o.view().current == "credential-store"
    o.record("credential-store", "done")
    assert o.view().current == "start-at-login"


def test_unknown_step_rejected() -> None:
    s = FakeSettings()
    with pytest.raises(KeyError):
        Onboarding(s).record("nope", "done")
    assert s.items == {}


class UnusableSettings(FakeSettings):
    def get(self, key: str) -> Any | None:
        raise DataUnavailable("damaged")


def test_setup_does_not_open_when_the_data_cannot_be_used() -> None:
    o = Onboarding(UnusableSettings())
    v = o.view()
    assert not v.open and v.current is None and v.new_steps == []
    with pytest.raises(DataUnavailable):
        o.record("credential-store", "done")
    with pytest.raises(DataUnavailable):
        o.leave()


class SlowSettings(FakeSettings):
    """Holds the first read until a second one arrives, or briefly if none can."""

    def __init__(self) -> None:
        super().__init__()
        self._second = threading.Event()
        self._reads = 0

    def get(self, key: str) -> Any | None:
        value = super().get(key)
        self._reads += 1
        if self._reads == 1:
            self._second.wait(0.2)
        else:
            self._second.set()
        return value


def test_records_made_at_once_both_count() -> None:
    o = Onboarding(SlowSettings(), FOUNDATION_STEPS)
    threads = [
        threading.Thread(target=o.record, args=(step, "done"))
        for step in ("credential-store", "start-at-login")
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert statuses(o) == {
        "credential-store": "done",
        "start-at-login": "done",
        "update-checks": "pending",
    }


def test_nothing_is_recorded_while_the_data_is_being_replaced() -> None:
    s = FakeSettings()
    o = Onboarding(s)
    with o.paused():
        with pytest.raises(DataBeingReplaced):
            o.record("credential-store", "done")
        with pytest.raises(DataBeingReplaced):
            o.leave()
    assert s.items == {}
    o.leave()
    assert not o.view().open


def test_a_record_waiting_for_the_data_to_be_replaced_is_refused() -> None:
    s = FakeSettings()
    o = Onboarding(s)
    reading, release = threading.Event(), threading.Event()
    refused: list[bool] = []

    def hold() -> None:
        with o._lock:  # pyright: ignore[reportPrivateUsage]
            reading.set()
            release.wait(5)

    def record() -> None:
        try:
            o.record("credential-store", "done")
        except DataBeingReplaced:
            refused.append(True)

    holder = threading.Thread(target=hold)
    holder.start()
    assert reading.wait(5)
    waiting = threading.Thread(target=record)
    waiting.start()
    waiting.join(0.1)
    # The pause that happens while the record waits for the lock.
    o._pauses += 2  # pyright: ignore[reportPrivateUsage]
    release.set()
    holder.join()
    waiting.join()
    assert refused == [True] and s.items == {}
