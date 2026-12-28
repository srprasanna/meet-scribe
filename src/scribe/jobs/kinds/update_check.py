"""Checks the release feed for a newer version, on a schedule (design D3).

The request carries the app version and platform in its User-Agent and nothing else that
identifies this copy: no cookies, no account, no machine id. What was found goes to the
`UpdateService`, which owns when the next check is due and what the tray shows.
"""

import json
import logging
import platform
import re
from collections.abc import Callable
from typing import Any, ClassVar, Protocol, cast

import httpx2

from scribe.core.ports import DataBeingReplaced, DataUnavailable, VendorFailed, VendorUnreachable
from scribe.core.updates import AvailableUpdate
from scribe.jobs.base import JobCannotSucceed, JobContext, JobKind, JobSettings
from scribe.system.architecture import app_architecture

_log = logging.getLogger(__name__)

_NOT_SET_UP = "Update checks are not set up for this copy."
_UNREACHABLE = "The release feed could not be reached."
_INVALID = "The release feed was not valid."
_MAX_FEED_BYTES = 1_000_000
_MAX_NOTES = 100_000
_MAX_VERSION = 100
_VERSION = re.compile(r"v?(\d{1,9})\.(\d{1,9})\.(\d{1,9})(?:[-+][0-9A-Za-z.+-]*)?")


class UpdateRecorder(Protocol):
    def auto_check(self) -> bool: ...

    def record_result(self, ok: bool, available: AvailableUpdate | None) -> None: ...


def parse_version(text: str) -> tuple[int, int, int] | None:
    """`1.2.3` or `v1.2.3` (a pre-release or build suffix is ignored); None if it is neither."""
    if len(text) > _MAX_VERSION:
        return None
    match = _VERSION.fullmatch(text.strip())
    if match is None:
        return None
    major, minor, patch = (int(part) for part in match.groups())
    return major, minor, patch


def platform_key() -> str:
    """The updater's name for the installed build's platform, for example `windows-x86_64`.

    The build's architecture, not the computer's: an x64 build on an ARM64 computer needs x64."""
    return f"{platform.system().lower()}-{app_architecture()}"


def default_client() -> httpx2.Client:
    return httpx2.Client(timeout=20.0, follow_redirects=True)


class CheckForUpdate(JobKind):
    settings: ClassVar[JobSettings] = JobSettings(
        id="updates.check",
        name="Check for updates",
        max_attempts=3,
        backoff_base_s=300,
        concurrency=1,
        timeout_s=30,
    )

    def __init__(
        self,
        updates: UpdateRecorder,
        feed_url: str | None,
        app_version: str,
        platform_key: str,
        http: Callable[[], httpx2.Client] = default_client,
        install_type: str = "unknown",
    ) -> None:
        self._updates = updates
        self._feed_url = feed_url
        self._app_version = app_version
        self._platform = platform_key
        self._http = http
        # The entries the Tauri updater looks for, so both find the same update (design D2).
        self._entries = [platform_key]
        if install_type != "unknown":
            self._entries.insert(0, f"{platform_key}-{install_type}")

    def run(self, ctx: JobContext) -> None:
        if not self._feed_url:
            raise JobCannotSucceed(_NOT_SET_UP)
        try:
            on = self._updates.auto_check()
        except DataUnavailable:
            raise DataBeingReplaced from None  # interrupted: it runs again when the data is back
        if not on:
            return  # the user's choice may have changed since this was scheduled
        try:
            found = self._fetch()
        except VendorUnreachable, VendorFailed:
            # A failed check changes only when the next one is due.
            try:
                self._updates.record_result(False, None)
            except DataUnavailable, DataBeingReplaced:
                _log.debug("The failed check could not be recorded", exc_info=True)
            raise
        self._updates.record_result(True, found)
        _log.info("job %s checked for updates: %s", ctx.job_id, "found" if found else "none")

    def _fetch(self) -> AvailableUpdate | None:
        assert self._feed_url is not None
        headers = {
            "User-Agent": f"MeetScribe/{self._app_version} ({self._platform})",
            "Accept": "application/json",
        }
        try:
            with self._http() as client:
                response = client.get(self._feed_url, headers=headers)
        except httpx2.InvalidURL:
            raise VendorFailed(_INVALID) from None
        except httpx2.HTTPError:
            raise VendorUnreachable(_UNREACHABLE) from None
        if response.status_code != 200 or len(response.content) > _MAX_FEED_BYTES:
            raise VendorFailed(_INVALID)
        return self._newer(response.content)

    def _newer(self, body: bytes) -> AvailableUpdate | None:
        try:
            parsed: object = json.loads(body)
        except ValueError:
            raise VendorFailed(_INVALID) from None
        if not isinstance(parsed, dict):
            raise VendorFailed(_INVALID)
        feed = cast("dict[str, Any]", parsed)
        version = feed.get("version")
        latest = parse_version(version) if isinstance(version, str) else None
        current = parse_version(self._app_version)
        if not isinstance(version, str) or latest is None or current is None:
            raise VendorFailed(_INVALID)
        platforms = feed.get("platforms")
        if latest <= current or not isinstance(platforms, dict):
            return None
        if not any(entry in platforms for entry in self._entries):
            return None
        notes = feed.get("notes")
        return AvailableUpdate(
            version.strip(), notes[:_MAX_NOTES] if isinstance(notes, str) and notes else None
        )
