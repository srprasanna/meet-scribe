"""The setup steps and the user's progress through them (design D14).

A later change adds a step here, as an `OnboardingStep` whose `order` places it among the others,
and in `ui/src/onboarding/steps.tsx`, under the same id, with the component and name it is shown
with. Progress already saved is kept, and a user who is past setup is told of the new step rather
than taken through the flow. Ids are saved, so one is never changed or used again.
"""

import threading
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal, TypedDict, cast

from scribe.core.ports import DataBeingReplaced, DataUnavailable, SettingsStore

type StepOutcome = Literal["done", "skipped"]
type StepStatus = Literal["pending", "done", "skipped"]


@dataclass(frozen=True)
class OnboardingStep:
    id: str
    order: int


FOUNDATION_STEPS = (
    OnboardingStep("credential-store", 10),
    OnboardingStep("start-at-login", 20),
    OnboardingStep("update-checks", 30),
)

CALENDAR_STEPS = (
    OnboardingStep("calendar-accounts", 40),
    OnboardingStep("calendar-choose", 50),
    OnboardingStep("reminder-lead-time", 60),
)
"""Skippable, and complete only when the user says so: nothing here is inferred from calendar data.
The choice of calendars is not applicable without a connected account; the UI says so, and the
step stays pending or skipped, never done.
"""

SETUP_STEPS = (*FOUNDATION_STEPS, *CALENDAR_STEPS)


@dataclass(frozen=True)
class StepView:
    id: str
    status: StepStatus


@dataclass(frozen=True)
class OnboardingView:
    open: bool
    """The flow is to be shown without being asked for."""
    current: str | None
    """Where the flow starts: while open, the first step neither done nor skipped; otherwise the
    first not done. None when there is no such step.
    """
    new_steps: list[str]
    """Steps added since setup was left or completed, which the user has not been through."""
    steps: list[StepView]
    """In their defined order."""


class UnknownStep(KeyError):
    def __str__(self) -> str:
        return "There is no such setup step."


class _State(TypedDict):
    statuses: dict[str, StepOutcome]
    closed_with: list[str] | None
    """The steps there were when setup was last left or completed. None until then."""


_KEY = "onboarding"


def _parse(stored: object) -> _State | None:
    """The saved state, or None if it is not in the form this module writes."""
    if not isinstance(stored, dict):
        return None
    saved = cast(dict[str, object], stored)
    raw_statuses, raw_closed = saved.get("statuses"), saved.get("closed_with")
    if not isinstance(raw_statuses, dict):
        return None
    statuses: dict[str, StepOutcome] = {}
    for step, status in cast(dict[object, object], raw_statuses).items():
        if not isinstance(step, str) or status not in ("done", "skipped"):
            return None
        statuses[step] = status
    closed: list[str] | None = None
    if raw_closed is not None:
        if not isinstance(raw_closed, list):
            return None
        closed = []
        for step in cast(list[object], raw_closed):
            if not isinstance(step, str):
                return None
            closed.append(step)
    return _State(statuses=statuses, closed_with=closed)


class Onboarding:
    """The app must build exactly one: the lock that keeps changes apart belongs to the instance."""

    def __init__(
        self, settings: SettingsStore, steps: Sequence[OnboardingStep] = SETUP_STEPS
    ) -> None:
        self._settings = settings
        self._ids = [step.id for step in sorted(steps, key=lambda step: step.order)]
        self._lock = threading.Lock()
        # Raised on entering and on leaving `paused`, so odd while inside it.
        self._pauses = 0

    def view(self) -> OnboardingView:
        """Never raises for data that cannot be used: setup then does not open."""
        try:
            state = self._read()
        except DataUnavailable:
            steps = [StepView(step, "pending") for step in self._ids]
            return OnboardingView(False, None, [], steps)
        return self._view(state)

    def record(self, step_id: str, status: StepOutcome) -> None:
        """Raises `UnknownStep`, `DataUnavailable` or `DataBeingReplaced`."""
        if step_id not in self._ids:
            raise UnknownStep(step_id)
        with self.changing():
            state = self._read()
            state["statuses"][step_id] = status
            if state["closed_with"] is None and all(i in state["statuses"] for i in self._ids):
                state["closed_with"] = list(self._ids)
            self._settings.set(_KEY, state)

    def leave(self) -> None:
        """Close setup, so that it does not open by itself again.

        Raises `DataUnavailable` or `DataBeingReplaced`.
        """
        with self.changing():
            state = self._read()
            state["closed_with"] = list(self._ids)
            self._settings.set(_KEY, state)

    @contextmanager
    def paused(self) -> Generator[None]:
        """Keeps changes out while the stored data is deleted or replaced.

        Waits for one under way. A change asked for before the block ends is refused, or progress
        made with the old data would be written into the new. For the lock order, see
        `ProviderService.paused`.
        """
        with self._lock:
            self._pauses += 1
            try:
                yield
            finally:
                self._pauses += 1

    @contextmanager
    def changing(self) -> Generator[None]:
        """One change at a time, as each reads the state and writes all of it back.

        Raises `DataBeingReplaced` if the data is, or was since the call, being deleted or
        replaced. Other settings writers use it too, so that they cannot land in new data.
        """
        pauses = self._pauses
        if pauses % 2:
            raise DataBeingReplaced
        with self._lock:
            if pauses != self._pauses:
                raise DataBeingReplaced
            yield

    def _read(self) -> _State:
        # Unreadable progress is none: the user is offered setup, rather than the app failing.
        return _parse(self._settings.get(_KEY)) or _State(statuses={}, closed_with=None)

    def _view(self, state: _State) -> OnboardingView:
        statuses, closed_with = state["statuses"], state["closed_with"]
        steps = [StepView(step, statuses.get(step, "pending")) for step in self._ids]
        pending = [step.id for step in steps if step.status == "pending"]
        is_open = closed_with is None and bool(pending)
        not_done = pending if is_open else [step.id for step in steps if step.status != "done"]
        new = (
            []
            if closed_with is None
            else [i for i in self._ids if i not in closed_with and i not in statuses]
        )
        return OnboardingView(is_open, next(iter(not_done), None), new, steps)
