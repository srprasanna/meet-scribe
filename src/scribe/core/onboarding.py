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
from typing import Literal, TypedDict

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


class Onboarding:
    """The app must build exactly one: the lock that keeps changes apart belongs to the instance."""

    def __init__(
        self, settings: SettingsStore, steps: Sequence[OnboardingStep] = FOUNDATION_STEPS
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
        with self._changing():
            state = self._read()
            state["statuses"][step_id] = status
            if state["closed_with"] is None and all(i in state["statuses"] for i in self._ids):
                state["closed_with"] = list(self._ids)
            self._settings.set(_KEY, state)

    def leave(self) -> None:
        """Close setup, so that it does not open by itself again.

        Raises `DataUnavailable` or `DataBeingReplaced`.
        """
        with self._changing():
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
    def _changing(self) -> Generator[None]:
        """One change at a time, as each reads the state and writes all of it back."""
        pauses = self._pauses
        if pauses % 2:
            raise DataBeingReplaced
        with self._lock:
            if pauses != self._pauses:
                raise DataBeingReplaced
            yield

    def _read(self) -> _State:
        state: _State | None = self._settings.get(_KEY)
        return state or _State(statuses={}, closed_with=None)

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
