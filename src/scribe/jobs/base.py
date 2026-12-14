"""The base class of every kind of background job (design D2).

A kind implements `run`; the base class owns what is shared: turning every way a run can end into
an `Outcome` with a text that is safe to store and show, and the delay before a retry. The runner
decides what an outcome means for the stored job (for example `retry` becoming `failed` once the
attempts are used up). Public methods are not overridden by kinds.
"""

import abc
import logging
import random
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, ClassVar, Literal

from scribe.core.ports import (
    CredentialsRejected,
    DataBeingReplaced,
    VendorFailed,
    VendorUnreachable,
)

_log = logging.getLogger(__name__)

_TOO_LONG = "The job took too long."
_UNEXPECTED = "The job failed unexpectedly."


class JobCannotSucceed(Exception):
    """The job can never succeed, so retrying is pointless. The message is safe to show."""


class JobCancelled(Exception):
    """Raised by a kind that stopped early because `ctx.cancelled` was set."""


@dataclass(frozen=True)
class JobSettings:
    id: str
    name: str
    max_attempts: int = 3
    backoff_base_s: float = 60.0
    backoff_cap_s: float = 3600.0
    concurrency: int = 1
    timeout_s: float | None = None
    isolated: bool = False


@dataclass
class JobContext:
    job_id: int
    payload: Mapping[str, Any]
    attempt: int
    cancelled: threading.Event


@dataclass(frozen=True)
class Outcome:
    kind: Literal["succeeded", "retry", "failed", "cancelled", "interrupted"]
    error: str | None = None


class JobKind(abc.ABC):
    settings: ClassVar[JobSettings]

    @abc.abstractmethod
    def run(self, ctx: JobContext) -> None:
        """Do the work. Raise `JobCancelled` to stop early once `ctx.cancelled` is set."""

    def execute(self, ctx: JobContext) -> Outcome:
        """Run once and map how it ended to an `Outcome`. Never raises."""
        timeout = self.settings.timeout_s
        timer: threading.Timer | None = None
        timed_out = threading.Event()
        if timeout is not None:

            def expire() -> None:
                timed_out.set()
                ctx.cancelled.set()

            timer = threading.Timer(timeout, expire)
            timer.daemon = True
            timer.start()
        try:
            self.run(ctx)
        except (CredentialsRejected, JobCannotSucceed) as error:
            return self._ended(timed_out, Outcome("failed", str(error)))
        except (VendorUnreachable, VendorFailed) as error:
            return self._ended(timed_out, Outcome("retry", str(error)))
        except DataBeingReplaced:
            return Outcome("interrupted")
        except JobCancelled:
            if timed_out.is_set():
                return Outcome("retry", _TOO_LONG)
            if ctx.cancelled.is_set():
                return Outcome("cancelled")
            return self._unexpected(ctx)
        except Exception:
            if timed_out.is_set():
                return Outcome("retry", _TOO_LONG)
            return self._unexpected(ctx)
        finally:
            if timer is not None:
                timer.cancel()
        if timed_out.is_set():
            return Outcome("retry", _TOO_LONG)
        return Outcome("succeeded")

    def retry_delay(self, attempt: int, jitter: Callable[[], float] = random.random) -> timedelta:
        """Wait before the next try: doubles each attempt up to the cap, never above it."""
        s = self.settings
        base = min(s.backoff_cap_s, s.backoff_base_s * 2 ** max(attempt - 1, 0))
        seconds = min(s.backoff_cap_s, base * (0.5 + jitter() / 2))
        return timedelta(seconds=seconds)

    @staticmethod
    def _ended(timed_out: threading.Event, outcome: Outcome) -> Outcome:
        return Outcome("retry", _TOO_LONG) if timed_out.is_set() else outcome

    def _unexpected(self, ctx: JobContext) -> Outcome:
        _log.info(
            "job %s (%s) attempt %s failed unexpectedly",
            ctx.job_id,
            self.settings.id,
            ctx.attempt,
        )
        _log.debug("job %s traceback", ctx.job_id, exc_info=True)
        return Outcome("retry", _UNEXPECTED)
