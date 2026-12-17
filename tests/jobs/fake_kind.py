"""Job kinds for tests."""

import threading
from typing import ClassVar

from scribe.core.updates import AvailableUpdate
from scribe.jobs.base import JobCancelled, JobContext, JobKind, JobSettings
from scribe.server.services import Services

WAIT_S = 5.0


class FakeKind(JobKind):
    """Succeeds, raises a given error, or blocks until released."""

    settings: ClassVar[JobSettings] = JobSettings(id="fake", name="Fake")

    def __init__(
        self,
        *,
        raises: BaseException | None = None,
        block: threading.Event | None = None,
        settings: JobSettings | None = None,
    ) -> None:
        if settings is not None:
            self.settings = settings  # pyright: ignore[reportAttributeAccessIssue]
        self.raises = raises
        self.block = block
        self.runs = 0

    def run(self, ctx: JobContext) -> None:
        self.runs += 1
        if self.block is not None:
            while not self.block.wait(0.01):
                if ctx.cancelled.is_set():
                    raise JobCancelled
        if ctx.cancelled.is_set() and self.block is not None:
            raise JobCancelled
        if self.raises is not None:
            raise self.raises


class Stubborn(JobKind):
    """Ignores being asked to stop until released."""

    settings: ClassVar[JobSettings] = JobSettings(id="stubborn", name="Stubborn")

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()

    def run(self, ctx: JobContext) -> None:
        self.started.set()
        self.release.wait(WAIT_S)


class TouchesSettings(JobKind):
    """Writes settings inside `onboarding.changing()`, then records an update check."""

    settings: ClassVar[JobSettings] = JobSettings(id="touch", name="Touch")

    def __init__(self) -> None:
        self.services: Services | None = None
        self.inside = threading.Event()
        self.release = threading.Event()

    def run(self, ctx: JobContext) -> None:
        services = self.services
        assert services is not None
        with services.onboarding.changing():
            self.inside.set()
            # As a slow call that the request to stop aborts.
            while not ctx.cancelled.wait(0.01):
                if self.release.is_set():
                    break
            services.db.set("touched", ctx.attempt)
        services.updates.record_result(True, AvailableUpdate("9.9.9", None))
        if ctx.cancelled.is_set():
            raise JobCancelled
