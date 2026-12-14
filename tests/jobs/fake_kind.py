"""A job kind for tests: succeeds, raises a given error, or blocks until released."""

import threading
from typing import ClassVar

from scribe.jobs.base import JobCancelled, JobContext, JobKind, JobSettings


class FakeKind(JobKind):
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
