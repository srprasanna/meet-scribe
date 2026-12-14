"""The job kinds that ship with the app.

Kinds need the store and clock the app owns, so they cannot be built at import time:
`builtin_job_kinds` builds them once the app wiring has both. Adding a kind means one module
here and one line in that function.
"""

from collections.abc import Callable
from datetime import datetime

from scribe.jobs.base import JobKind
from scribe.jobs.kinds.prune import PruneJobs
from scribe.storage.jobs import JobStore


def builtin_job_kinds(store: JobStore, clock: Callable[[], datetime]) -> tuple[JobKind, ...]:
    return (PruneJobs(store, clock),)
