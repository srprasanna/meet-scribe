"""The job kinds this version knows, checked once when the app starts."""

from collections.abc import Iterable

from scribe.jobs.base import JobKind


class JobRegistry:
    def __init__(self, kinds: Iterable[JobKind]) -> None:
        self._kinds: dict[str, JobKind] = {}
        for kind in kinds:
            s = kind.settings
            if s.id in self._kinds:
                raise ValueError(f"duplicate job kind {s.id!r}")
            if s.max_attempts < 1:
                raise ValueError(f"job kind {s.id!r}: max_attempts must be at least 1")
            if s.concurrency < 1:
                raise ValueError(f"job kind {s.id!r}: concurrency must be at least 1")
            if s.isolated:
                raise ValueError("isolated jobs are not supported yet")
            self._kinds[s.id] = kind

    def get(self, kind_id: str) -> JobKind | None:
        return self._kinds.get(kind_id)

    def ids(self) -> set[str]:
        return set(self._kinds)

    def limits(self) -> dict[str, int]:
        return {k: v.settings.concurrency for k, v in self._kinds.items()}
