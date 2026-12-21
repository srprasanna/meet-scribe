# Proposal

## Why

Meet Scribe cannot remind the user about a meeting, or later record one, until it knows what meetings there are. People keep their meetings in Microsoft 365 and Google calendars, often several accounts at once. This change connects those calendars read-only, keeps one merged local agenda, and reminds the user shortly before each meeting. It is the first change that gives the foundation's background jobs, events and notifications real work to do, and it gives `add-device-detection-and-capture` the meetings it will record.

## What Changes

- New provider kind `calendar`, with a base class and contract test suite. Microsoft (Graph) and Google (Calendar API) are the first two vendors; a third needs only a new vendor module.
- **BREAKING (internal only)**: the provider registry learns two things the key-based kinds did not need: a vendor may declare an OAuth sign-in instead of credential fields, and a vendor may have several connected accounts instead of one set of credentials. Existing transcription and LLM vendors, and the credentials already saved for them, behave as before.
- Sign-in with OAuth authorization code + PKCE in the system browser, redirected to a loopback address on 127.0.0.1 with a random port. Each account uses an app registration the user supplies (bring your own); a built-in default registration can be added later without changing callers.
- Sign-in and token failures are shown as clear states: administrator approval needed, blocked by Conditional Access, or access revoked (reconnect).
- Incremental sync of the next 14 days into a merged local agenda, as a recurring background job every 5 minutes, and also on wake and on network return. Duplicates across accounts appear once; declined and all-day events are left out; cancelled and moved events update within one sync.
- Meeting reminders: a native notification in a new "reminders" category a configurable time before each meeting, with Record, Join & record, Snooze and Skip. Per-series and per-organiser rules: always remind, never remind, auto-record. Recording itself is not built here: Record, Join & record and auto-record only mark the meeting for recording.
- UI: an agenda screen, calendar account settings (linking to a new `docs/calendar-setup.md` guide), reminder settings and rules, and onboarding steps to connect accounts, choose calendars and set the lead time.
- One reviewed Alembic revision for the accounts, watched calendars, meetings, reminder state and rules, with upgrade tests.

## Capabilities

### New Capabilities

- `calendar-accounts`: connect, list, reconnect and remove calendar accounts per vendor through OAuth sign-in with the user's own app registration; map sign-in and token failures to clear states; choose which calendars of each account are watched.
- `calendar-sync`: keep a merged local agenda of the next 14 days up to date from every watched calendar, incrementally, on a schedule and on wake and network return; remove duplicates; leave out declined and all-day events; record each meeting's platform and join URL.
- `meeting-reminders`: remind the user before each meeting with actions, remind about meetings already in progress after wake, apply per-series and per-organiser rules, and mark meetings for recording (recording itself arrives later).

### Modified Capabilities

- `provider-registry`: adds the `calendar` provider kind, vendors that sign in with OAuth instead of credential fields, and several connected accounts per vendor. The existing requirement that each vendor has one set of credentials stays true for key-based vendors.
- `notifications`: adds the "reminders" category (on by default, like every category), a notification that opens the agenda, and up to four action buttons instead of three.
- `core-events`: adds events for calendar accounts, the agenda and reminder settings.
- `onboarding`: adds the calendar steps (connect accounts, choose calendars, set the lead time), each skippable, shown through the existing "later features can add steps" mechanism.

## What leaves the machine

Only requests to Microsoft (sign-in endpoints and Microsoft Graph) and to Google (sign-in endpoints and the Google Calendar API), made by the user's own computer under the user's own accounts and the user's own app registrations. There is no Meet Scribe server and no shared key. The requests carry the user's OAuth tokens and ask for calendar events (title, time, organiser, attendees' response, join link) and the signed-in account's name and email. Event data is stored only in the local database. Nothing is ever written to a calendar: the requested scopes are read-only (Microsoft `Calendars.Read`, `User.Read`, `offline_access`; Google `calendar.readonly`, `openid`, `email`).

The user controls this by choosing which accounts to connect and which calendars are watched, and by removing an account, which deletes its tokens from the credential vault and its meetings from the local agenda. Local-only mode (a later change) will stop all calendar traffic by turning sync off; until it exists the user can remove accounts.

## Out of scope

Recording, device detection, transcription, and insights (all later changes); writing to or responding to calendar events; Exchange on-premises; CalDAV and iCloud; a shared, built-in app registration (the design leaves room for one); a Linux-specific wake source beyond what the system's login manager reports.

## Impact

- `src/scribe/providers/calendar/` (new): `base.py`, `microsoft.py`, `google.py`, shared OAuth code in `src/scribe/providers/_common/`.
- `src/scribe/core/registry.py`, `core/providers.py`: OAuth declarations and accounts.
- `src/scribe/core/` (new): calendar accounts, sync, deduplication, reminders and rules services; new ports in `core/ports.py` for the system browser, join-URL opening, and wake and network events.
- `src/scribe/system/` (new adapters): browser opener, wake and network watchers for Windows and Linux.
- `src/scribe/jobs/kinds/`: calendar sync and reminder scheduling kinds.
- `src/scribe/storage/`: new models and one Alembic revision (schema generation 3); backup, restore and wipe cover the new tables; account removal deletes vault entries.
- `src/scribe/server/`: routes and pydantic models for accounts, calendars, agenda, reminder settings and rules; new event types; then `pnpm gen:api`.
- `ui/src/`: `calendar/` feature (queries, store, agenda page, account settings, rules), onboarding steps, event invalidation.
- Dependencies: an HTTP client already used by the core; no vendor SDK is required (both vendors are called over HTTPS). If one is chosen, it is imported only in its vendor module.
