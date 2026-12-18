"""Re-record the calendar recordings from real accounts, sanitised.

Usage (real recording is a manual step, see tests/providers/calendar/fixtures/README.md):

    SCRIBE_LIVE_MS_CLIENT_ID=... SCRIBE_LIVE_MS_REFRESH_TOKEN=... \\
        uv run python scripts/record_calendar_fixtures.py --vendor microsoft [--write]

It runs the real provider classes (sign-in-free, from a refresh token) with a transport hook that
captures each request/response pair, replaces identities, titles, tokens, links and ids with
synthetic values, scans the result with the same scanner `test_recordings_hold_no_real_data`
uses, and only then writes `tests/providers/calendar/recordings/<vendor>/<name>.json`. Without
`--write` nothing is written. It refuses to write anything the scan flags, and never writes
outside the recordings folder. It prints names and counts only, never a value.

A first read that spans several pages records only its last page: it carries the next-sync
position (`nextSyncToken` / `@odata.deltaLink`), so it is a valid `first_sync`, but the earlier
pages are not kept.

Recorded: `token`, `me` (Microsoft), `calendars`, `first_sync`, `empty_delta`. The other
recordings (declined, all-day, recurring, problems, ...) stay hand-built.
"""

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:  # `scripts` is not a package: make `tests` and `scribe` importable
    sys.path.insert(0, str(_ROOT))

from scribe.core.calendar_types import WatchedCalendar, Window  # noqa: E402
from tests.providers.calendar.live_support import (  # noqa: E402
    ENV_VARS,
    LiveCredentials,
    build_provider,
    credentials_from_env,
    describe_missing,
)
from tests.providers.calendar.recording_hygiene import (  # noqa: E402
    RECORDINGS_ROOT,
    RecordingRefused,
    Sanitiser,
    render,
    scan_text,
    write_recordings,
)

__all__ = ["RecordingRefused", "main", "prepare", "record", "write"]

KEPT_HEADERS = ("retry-after",)
_EXIT_REFUSED = 1
_EXIT_NO_CREDENTIALS = 2


def classify(vendor: str, request: httpx2.Request) -> str | None:
    """Which recording a request belongs to (`token`, `me`, `calendars`, `events`), else None."""
    path = request.url.path
    if request.method == "POST":
        return "token" if "token" in path else None
    if request.method != "GET":
        return None
    if vendor == "microsoft":
        if path == "/v1.0/me":
            return "me"
        if path == "/v1.0/me/calendars":
            return "calendars"
        return "events" if path.endswith("/calendarView/delta") else None
    if path == "/calendar/v3/users/me/calendarList":
        return "calendars"
    return (
        "events"
        if path.startswith("/calendar/v3/calendars/") and path.endswith("/events")
        else None
    )


class CapturingTransport(httpx2.BaseTransport):
    """Passes every request to `inner` and keeps what answered, in order, by kind."""

    def __init__(self, vendor: str, inner: httpx2.BaseTransport) -> None:
        self._vendor = vendor
        self._inner = inner
        self.captured: list[tuple[str, dict[str, Any]]] = []

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        response = self._inner.handle_request(request)
        kind = classify(self._vendor, request)
        if kind is not None:
            response.read()
            try:
                body: Any = response.json()
            except ValueError:
                body = None
            headers = {k: v for k, v in response.headers.items() if k.lower() in KEPT_HEADERS}
            self.captured.append(
                (kind, {"status": response.status_code, "headers": headers, "body": body})
            )
        return response

    def last(self, kind: str, since: int = 0) -> dict[str, Any] | None:
        found = [rec for k, rec in self.captured[since:] if k == kind]
        return found[-1] if found else None


def record(
    credentials: LiveCredentials,
    *,
    transport: httpx2.BaseTransport | None = None,
    clock: Any = lambda: datetime.now(UTC),
) -> dict[str, dict[str, Any]]:
    """Run a sign-in-free token refresh, calendar list and first and incremental reads through
    the real provider and return the raw (unsanitised) answers by recording name."""
    capture = CapturingTransport(credentials.vendor, transport or httpx2.HTTPTransport())
    live = build_provider(credentials, transport=capture, clock=clock)
    now = clock()
    window = Window(start=now, end=now + timedelta(days=14))

    calendars = live.provider.list_calendars(live.account)
    if not calendars:
        raise RuntimeError("The account lists no calendars.")
    chosen = next((c for c in calendars if c.is_primary), calendars[0])
    watched = WatchedCalendar(
        account_id=live.account.id,
        calendar_id=chosen.id,
        name="recording",
        is_primary=chosen.is_primary,
        watched=True,
        position=None,
        position_kind=None,
        synced_through=None,
    )
    before_first = len(capture.captured)
    first = live.provider.sync(live.account, watched, None, window)
    first_events = capture.last("events", before_first)
    if first.position:
        before_delta = len(capture.captured)
        live.provider.sync(live.account, watched, first.position, window)
        delta_events = capture.last("events", before_delta)
    else:
        delta_events = None

    if credentials.vendor == "microsoft":
        stored = live.secrets.tokens(live.account.id)
        if stored is not None and stored.access_token:
            live.http.get(
                "https://graph.microsoft.com/v1.0/me",
                headers={"Authorization": f"Bearer {stored.access_token}"},
            )
    found = {
        "token": capture.last("token"),
        "me": capture.last("me"),
        "calendars": capture.last("calendars"),
        "first_sync": first_events,
        "empty_delta": delta_events,
    }
    return {name: rec for name, rec in found.items() if rec is not None and rec["body"] is not None}


def prepare(raw: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Sanitise raw answers into recordings (`{"status", "headers", "body"}`). One `Sanitiser`
    serves all of a vendor's files so the same real value becomes the same synthetic one."""
    sanitiser = Sanitiser()
    return {
        name: {
            "status": rec["status"],
            "headers": {k: v for k, v in rec["headers"].items() if k.lower() in KEPT_HEADERS},
            "body": sanitiser.sanitise(rec["body"]),
        }
        for name, rec in raw.items()
    }


def write(root: Path, vendor: str, recordings: Mapping[str, Mapping[str, Any]]) -> list[Path]:
    """Write the recordings, after the scan of `write_recordings` (raises `RecordingRefused`)."""
    return write_recordings(root, vendor, recordings)


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    transport: httpx2.BaseTransport | None = None,
    root: Path = RECORDINGS_ROOT,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    parser.add_argument("--vendor", choices=["microsoft", "google", "all"], default="all")
    parser.add_argument("--write", action="store_true", help="write the files (default: dry run)")
    args = parser.parse_args(argv)
    environment = os.environ if env is None else env
    vendors = list(ENV_VARS) if args.vendor == "all" else [args.vendor]

    credentials: list[LiveCredentials] = []
    for vendor in vendors:
        found = credentials_from_env(vendor, environment)
        if found is None:
            names = ", ".join(describe_missing(vendor, environment))
            print(f"{vendor}: set these environment variables first: {names}", file=sys.stderr)
            return _EXIT_NO_CREDENTIALS
        credentials.append(found)

    for found in credentials:
        try:
            prepared = prepare(record(found, transport=transport))
            problems = [f.kind for name in prepared for f in scan_text(render(prepared[name]))]
            if problems:
                print(
                    f"{found.vendor}: refused, the scan flagged {len(problems)} item(s)",
                    file=sys.stderr,
                )
                return _EXIT_REFUSED
            if args.write:
                paths = write(root, found.vendor, prepared)
                print(f"{found.vendor}: wrote {', '.join(sorted(p.name for p in paths))}")
            else:
                print(f"{found.vendor}: would write {', '.join(sorted(prepared))} (dry run)")
        except RecordingRefused as refused:
            print(f"{found.vendor}: refused ({refused})", file=sys.stderr)
            return _EXIT_REFUSED
        except Exception as problem:  # names only: a vendor error may hold data
            print(f"{found.vendor}: failed with {type(problem).__name__}", file=sys.stderr)
            return _EXIT_REFUSED
    return 0


if __name__ == "__main__":
    sys.exit(main())
