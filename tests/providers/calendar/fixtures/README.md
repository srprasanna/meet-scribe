# Calendar recordings: how they are made and re-made

`../recordings/<vendor>/*.json` are the HTTP answers the calendar contract tests replay
(`{"status", "headers", "body"}`). They hold **synthetic data only**. Today they are
hand-built from the vendors' documented response shapes.

**Real recording has not been done.** It needs real Microsoft 365 and Google accounts and a
network, neither of which exists in the development sandbox. It is a manual step for the
person who owns those accounts (design Risks, "Vendor API changes"): run the live tests, then
the recorder, then review the diff.

## Environment variables

Credentials are read from these variables only, never from a file, and never printed.

| Vendor | Variable | Needed |
| --- | --- | --- |
| Microsoft | `SCRIBE_LIVE_MS_CLIENT_ID` | yes |
| Microsoft | `SCRIBE_LIVE_MS_REFRESH_TOKEN` | yes |
| Microsoft | `SCRIBE_LIVE_MS_AUTHORITY` | no (`common`, `organizations`, `consumers`, or a tenant) |
| Google | `SCRIBE_LIVE_GOOGLE_CLIENT_ID` | yes |
| Google | `SCRIBE_LIVE_GOOGLE_CLIENT_SECRET` | yes |
| Google | `SCRIBE_LIVE_GOOGLE_REFRESH_TOKEN` | yes |

Get a refresh token by connecting the account in the app once (read-only scopes, as in
`docs/calendar-setup.md`), then take it from your own OS keyring entry; use a test account where
you can. Microsoft may rotate the refresh token on use: if a later run is rejected, sign in again.
Google refresh tokens for an app in Testing mode end after 7 days.

## Live tests (skipped by default)

    uv run pytest -m live tests/providers/calendar/test_live.py

Each does a sign-in-free sync through the real provider class (refresh token, calendar list, a
full read, then an incremental read from the position it returned) and checks the answers still
parse to the core's types and that a position is present. They skip, naming the missing
variables, when the variables are not set. No assertion message holds a token, title, address
or link.

## Recorder

    uv run python scripts/record_calendar_fixtures.py --vendor microsoft          # dry run
    uv run python scripts/record_calendar_fixtures.py --vendor google --write

It records `token`, `me` (Microsoft only), `calendars`, `first_sync` and `empty_delta` (an
incremental read right after the first; if your calendar changed in between it is a
`one_change`, rename it by hand). A first read that spans several pages records only its last page: it carries the position
(`nextSyncToken` / `@odata.deltaLink`), so it is a valid `first_sync`, but the earlier pages are
not kept. Everything else (declined, all-day, cancelled, recurring,
endless pages, the problem answers) stays hand-built because it needs events or failures a
real account will not give on demand.

Sanitising is an allow-list: a string survives only under a structural key (status, kind,
enums such as `responseStatus` or `entryPointType`, `contentType`, timestamps, `timeZone`) and
with that key's value shape; every other string, whatever its key, becomes `synthetic-text-N`.
Lists keep their length; numbers and booleans are kept. Specifically it replaces addresses (`user-N@example.com`), names, titles, descriptions, locations,
tokens (`synthetic-access-N`, `-refresh-`, `-sync-`, `-page-`, `-token-`; the Google ID token
becomes one fixed unsigned token), ids, tenant and attendee GUIDs (`00000000-0000-4000-8000-…`),
and join links (Teams and Meet keep their host, so the platform is still recognised; other
links go to `example.invalid`). Only a `Retry-After` header is kept.

The recorder runs the same scanner as the tests on its own output and refuses to write
anything it flags. It writes only `tests/providers/calendar/recordings/<vendor>/<name>.json`.
After recording, **read the diff yourself**: a scanner cannot know a real meeting title.
Then run `uv run pytest tests/providers/calendar`.

## The scan

`test_recordings_hold_no_real_data` scans every recording for:

- addresses outside `example.com`, `example.invalid` (and subdomains) and
  `example.onmicrosoft.com`; `@google.com` only for the synthetic event ids the recordings use;
- JWT-shaped strings (`eyJ…`), except the fixed unsigned token whose signature is
  `synthetic-signature` and whose payload is clean;
- runs of 32 or more base64/hex-like characters, except short `synthetic-*` placeholders, known
  path words and the few fixed synthetic ids (anchored: a real value that merely contains
  "synthetic" or "Example" is flagged).
