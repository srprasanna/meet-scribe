"""The job kinds that ship with the app.

Kinds need what the app owns (the store, the clock, the update service), so they cannot be built
at import time: `builtin_job_kinds` builds them once the app wiring has these. Adding a kind means
one module here and one line in that function.
"""

from collections.abc import Callable
from datetime import datetime

import httpx2

from scribe.jobs.base import JobKind
from scribe.jobs.kinds.prune import PruneJobs
from scribe.jobs.kinds.update_check import (
    CheckForUpdate,
    UpdateRecorder,
    default_client,
    platform_key,
)
from scribe.storage.jobs import JobStore


def builtin_job_kinds(
    store: JobStore,
    clock: Callable[[], datetime],
    *,
    updates: UpdateRecorder | None = None,
    feed_url: str | None = None,
    app_version: str = "0.0.0",
    http: Callable[[], httpx2.Client] = default_client,
    update_changed: Callable[[], None] | None = None,
) -> tuple[JobKind, ...]:
    """Without `updates` there is no update check (a test of other kinds needs none)."""
    kinds: list[JobKind] = [PruneJobs(store, clock)]
    if updates is not None:
        kinds.append(
            CheckForUpdate(updates, feed_url, app_version, platform_key(), http, update_changed)
        )
    return tuple(kinds)
