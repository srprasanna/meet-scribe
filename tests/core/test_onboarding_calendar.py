"""The calendar setup steps: added after the foundation steps, skippable, never inferred."""

from scribe.core.onboarding import FOUNDATION_STEPS, Onboarding
from tests.fakes.settings import FakeSettings

CALENDAR = ["calendar-accounts", "calendar-choose", "reminder-lead-time"]
FOUNDATION = ["credential-store", "start-at-login", "update-checks"]


def statuses(onboarding: Onboarding) -> dict[str, str]:
    return {step.id: step.status for step in onboarding.view().steps}


def test_a_new_user_gets_the_calendar_steps_in_order_after_the_foundation_steps() -> None:
    v = Onboarding(FakeSettings()).view()
    assert [s.id for s in v.steps] == [*FOUNDATION, *CALENDAR]
    assert v.open and v.current == "credential-store" and v.new_steps == []


def test_a_new_user_reaches_the_calendar_steps_after_the_foundation_steps() -> None:
    o = Onboarding(FakeSettings())
    for step in FOUNDATION:
        o.record(step, "done")
    v = o.view()
    assert v.open and v.current == "calendar-accounts"


def test_a_user_who_finished_setup_is_told_of_the_steps_and_not_taken_through_them() -> None:
    s = FakeSettings()
    before = Onboarding(s, FOUNDATION_STEPS)
    for step in FOUNDATION:
        before.record(step, "done")
    v = Onboarding(s).view()
    assert not v.open
    assert v.new_steps == CALENDAR
    assert v.current == "calendar-accounts"
    assert {s.status for s in v.steps if s.id in CALENDAR} == {"pending"}


def test_a_user_who_left_setup_early_is_told_of_the_steps_too() -> None:
    s = FakeSettings()
    Onboarding(s, FOUNDATION_STEPS).leave()
    v = Onboarding(s).view()
    assert not v.open and v.new_steps == CALENDAR


def test_skipping_the_accounts_marks_neither_that_step_nor_the_choice_complete() -> None:
    o = Onboarding(FakeSettings())
    o.record("calendar-accounts", "skipped")
    got = statuses(o)
    assert got["calendar-accounts"] == "skipped"
    assert got["calendar-choose"] == "pending"
    assert "done" not in {got["calendar-accounts"], got["calendar-choose"]}


def test_the_core_never_marks_a_calendar_step_done_by_itself() -> None:
    s = FakeSettings()
    o = Onboarding(s)
    o.leave()
    assert {k: v for k, v in statuses(o).items() if k in CALENDAR} == dict.fromkeys(
        CALENDAR, "pending"
    )
    stored = s.get("onboarding")
    assert stored is not None and stored["statuses"] == {}


def test_each_calendar_step_is_recorded_on_its_own() -> None:
    o = Onboarding(FakeSettings())
    o.record("reminder-lead-time", "done")
    got = statuses(o)
    assert got["reminder-lead-time"] == "done"
    assert got["calendar-accounts"] == got["calendar-choose"] == "pending"
