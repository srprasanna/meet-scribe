# Design

## Context

See proposal.md for why. The foundation gives us: a provider registry for key-based vendors (`core/registry.py`, `core/providers.py`: one set of credentials per vendor, secrets in the vault as `provider/<vendor>/<field>`), background jobs (`jobs/`: kinds with `JobSettings`, recurring schedule, retries, `JobCannotSucceed`), a core event bus (`events/`), notifications with categories and action buttons (`notifications/`, `system/notifications/`), the credential vault, and SQLite with Alembic (revisions 0001, 0002; `user_version` 2). The HTTP client is `httpx2`. There is no wake or network detection yet, no browser or URL opener (only `SystemFolderOpener`), and no UI feature for calendars.

Constraints from CLAUDE.md that shape everything below: business logic only in the Python core; one base class per provider kind with vendor modules adding only hooks; callers see capabilities, never vendor classes; ORM only in `scribe.storage`; secrets only in the vault; UI through TanStack Query, zustand and Chakra.

## Goals / Non-Goals

**Goals:**
- A third calendar vendor is one new module.
- Sync is correct when events move, cancel, repeat or arrive through two accounts.
- A reminder is shown exactly once per meeting and time, even across restarts and wakes.
- Nothing in this change records, or can be mistaken for recording.

**Non-Goals:**
- Not a generic OAuth client for every future kind. The shared code serves calendar now and is placed in `providers/_common/` so a later kind can reuse it.
- No push notifications from the vendors (Graph subscriptions, Google watch channels): both need a public address. Polling every 5 minutes is the design.
- No recording state machine. "Marked for recording" is data only.

## Decisions

### D1. Where behaviour lives

| Behaviour | Layer |
|---|---|
| OAuth flow, tokens, calendar calls, sync, merging, reminders, rules, wake/network detection, opening the browser and join URLs | Python core |
| Agenda, account settings, rules and onboarding screens | UI |
| Window, tray, single instance | Rust shell, unchanged |

Nothing is added to the Rust shell. Wake and network detection could be done by Tauri, but the core already needs to react while the window is closed, and the shell would only forward events. Doing it in the core keeps one place and keeps it testable with fakes.

### D2. The `calendar` provider kind

`ProviderKind.CALENDAR = "calendar"`. `src/scribe/providers/calendar/base.py`:

```python
class CalendarProvider(abc.ABC):
    """One connected account of one vendor. Built per call by the service from the vendor's declaration."""

    # public: callers use only these. Never overridden.
    def sign_in_request(self, registration, redirect_uri) -> SignInRequest      # PKCE, state, scopes
    def complete_sign_in(self, registration, code, verifier, redirect_uri) -> AccountIdentity
    def list_calendars(self, account) -> list[CalendarInfo]
    def sync(self, account, calendar, position, window) -> SyncResult           # incremental or full
    def check_capability(self, name) -> None                                    # raises NotSupported
    def redirect_problem(self, error, subcode) -> VendorProblem | None          # None: user cancelled

    # abstract hooks: the whole of a vendor
    @abc.abstractmethod
    def _authorize_url(self, registration, challenge, state, redirect_uri) -> str
    @abc.abstractmethod
    def _token_request(self, registration, grant: Grant) -> TokenResponse      # code or refresh grant
    @abc.abstractmethod
    def _identity(self, tokens: TokenResponse) -> AccountIdentity               # address and display name
    @abc.abstractmethod
    def _fetch_calendars(self, http, token) -> list[RawCalendar]
    @abc.abstractmethod
    def _fetch_changes(self, http, token, calendar, position, window) -> RawChanges
    @abc.abstractmethod
    def _to_event(self, raw: object) -> CalendarEvent | None                   # None: not an event we keep
    @abc.abstractmethod
    def _classify_error(self, response_or_error) -> VendorProblem               # vendor code -> neutral problem
    # hook with a default: access_denied -> None (cancelled), anything else -> OTHER
    def _classify_redirect_error(self, error, subcode) -> VendorProblem | None
```

The base owns, for every vendor: building the PKCE challenge and state; token refresh, with the refreshed token written to the vault before it is used and refreshes of one account serialised; timeouts; retries with backoff and `Retry-After`; mapping `VendorProblem` to the core's states (below) and to `CredentialsRejected` / `VendorUnreachable` / `VendorFailed`; redaction of anything that may hold a token or title; the 14-day window; dropping declined and all-day events; extracting platform and join URL from an event's fields (D6); turning `CalendarEvent` into the core's own `Meeting`; and the capability check.

`VendorProblem` is an enum the vendor hooks return: `ADMIN_CONSENT_REQUIRED`, `BLOCKED_BY_POLICY`, `ACCESS_REVOKED`, `POSITION_INVALID`, `RATE_LIMITED(retry_after)`, `UNREACHABLE`, `OTHER`. A vendor maps its own codes to these (Microsoft: AADSTS65001 and AADSTS90094 to `ADMIN_CONSENT_REQUIRED`, AADSTS53003 to `BLOCKED_BY_POLICY`, `invalid_grant` and AADSTS70008/50173 to `ACCESS_REVOKED`, 410 `syncStateNotFound` to `POSITION_INVALID`; Google: `invalid_grant` to `ACCESS_REVOKED`, 410 to `POSITION_INVALID`). An error can also arrive on the sign-in redirect instead of the token endpoint: the loopback listener keeps only the redirect's `error` code (when it is a plain code) and a leading `AADSTS<digits>` token of `error_description` (never the text), and the base's `redirect_problem` hands both to `_classify_redirect_error`, which Microsoft overrides for the same AADSTS codes; `access_denied` with nothing more stays a cancel and anything else is a plain sign-in failure. The core turns each problem into an account state (`working`, `needsReconnect`, `adminApprovalNeeded`, `blocked`, `unreachable`) and fixed user-facing text; the vendor's own message text is never kept or shown.

Capabilities a vendor may declare: `delta-sync` (incremental positions; a vendor without it is read fully each time), `multiple-calendars`, `join-link-data` (structured online-meeting data; others fall back to location and description), `response-status` (to leave out declined events). A vendor without `response-status` keeps events whose status is unknown. The base raises `NotSupported` for anything undeclared.

Contract tests: `tests/providers/calendar/test_contract.py`, parametrised over a fake vendor and every vendor in `BUILTIN_VENDORS` of the kind, run against recorded HTTP responses (no network). It covers: sign-in request has PKCE and only the declared scopes; a code exchange yields an identity; refresh is persisted before use; every `VendorProblem` is reached from its recorded response; first sync, empty change, one change, and invalid position followed by a full read; declined, all-day, cancelled and recurring events; no write request is ever made (the test transport fails on any method but GET and the token POST); redaction.

Modules: `providers/calendar/microsoft.py` and `google.py`, each a subclass plus its `VendorDeclaration`, appended to `BUILTIN_VENDORS`. No vendor SDK: both vendors are plain HTTPS with `httpx2`, which the shared OAuth code already needs. The alternative, MSAL and `google-auth`, was rejected: each brings its own token cache and storage (against the vault rule), each would be a vendor SDK that the base class could not wrap uniformly, and only the two token calls are needed.

### D3. Registry: OAuth sign-in and several accounts

`VendorDeclaration` today has `fields` (required, non-empty) and one tester. It gains:

```python
@dataclass(frozen=True)
class OAuthSignIn:
    scopes: tuple[str, ...]
    # client_id, authority, client_secret: each secret or not
    registration: tuple[CredentialField, ...]
    default_registration: Registration | None = None  # built in later; None for now


@dataclass(frozen=True)
class VendorDeclaration:
    ...
    fields: tuple[CredentialField, ...] = ()
    sign_in: OAuthSignIn | None = None
    multi_account: bool = False
    tester: ConnectionTester | None = None
```

`_problem` accepts exactly one of `fields` or `sign_in`. A `sign_in` vendor must declare `multi_account` and has no tester: the call that proves an account works is its first sync, so a "test connection" button is replaced by the account state. Existing vendors declare `fields` and are unchanged, so the `provider/<vendor>/<field>` names and `providers.<vendor>` records they already have stay valid.

Accounts are not a second kind of credential. A new `CalendarAccountService` owns them (D4). The registry only describes vendors. Callers of `ProviderService` do not change.

Default registration: `registration_for(account)` returns the account's own values if it has them, else `vendor.sign_in.default_registration`, else raises `MissingFields`. Every caller asks that function, so adding a built-in registration later means filling one declaration field. Accounts store which one they use (`registration_source: own | builtin`) so a later built-in default never silently changes an existing account.

### D4. Accounts, secrets and OAuth

Vault names: `calendar/<account_id>/refresh_token`, `calendar/<account_id>/access_token`, and for Google `calendar/<account_id>/client_secret`, where `account_id` is a random UUID, never the address (the address is personal data and the vault names are visible in OS tools). Client ID and authority are columns on the account row (they are not secret; the brief calls them account settings). Existing vault code stores long tokens whole (credential-vault spec), which Microsoft refresh tokens need.

`CalendarAccountService` (core, sync class used from the server through the same off-event-loop wrapper `ProviderService` uses because reading a secret can wait for the keyring):

- `begin_sign_in(vendor_id, registration_values) -> SignInSession`: validates required values, starts the loopback listener, returns the authorize URL and a session id, and asks the `BrowserOpener` port to open it. A failure to open leaves the URL for the UI to show.
- `sign_in_status(session_id)`: `waiting | done(account) | failed(state) | cancelled`. The UI polls this through a query while the dialog is open (and an accounts event ends the wait).
- `cancel_sign_in`, `reconnect(account_id)` (same flow, checks the address matches), `remove(account_id)`, `calendars(account_id)`, `watch(account_id, calendar_ids)`.

Loopback listener (`providers/_common/loopback.py`): a `http.server` bound to `127.0.0.1` port 0 with exactly one route; accepts one request with a matching `state`, replies with a fixed static page, then closes; times out after 10 minutes; rejects anything whose `Host` is not `127.0.0.1:<port>`. Redirect URI is `http://127.0.0.1:<port>/`. Microsoft app registrations must list `http://127.0.0.1` as a "Mobile and desktop" redirect (the port is ignored by Microsoft for loopback); Google "Desktop app" clients accept any loopback port. The settings screen says this next to the client ID field. Neither flow is a web server the vendor or the network can reach.

Removing is ordered so that a failure is retryable: mark `removing`, delete vault entries, then delete rows (meetings only supplied by that account are removed in the same transaction), as `ProviderService.remove` does. A restart with a `removing` row finishes it.

Alternatives for the sign-in window: an embedded webview was rejected (many identity providers refuse it, and it would put credentials near the app); device-code flow was rejected as a worse experience on the same computer.

### D5. Data model and migration

New ORM models in `src/scribe/storage/models/calendar.py` and revision `0003_calendar` (autogenerate, then reviewed; sets `PRAGMA user_version = 3`; batch mode not needed for new tables):

- `calendar_accounts(id TEXT pk, vendor_id, address, display_name, client_id, authority NULL, registration_source, state, state_changed_at, last_sync_at NULL, removing BOOL)`. Unique `(vendor_id, lower(address))`.
- `calendar_watched(account_id fk cascade, calendar_id, name, is_primary, watched BOOL, position TEXT NULL, position_kind, synced_through)`. `position` is the delta link or sync token; it is not a secret but is opaque, never logged.
- `meetings(id, ical_uid NULL, join_key, start_utc, end_utc, title, organiser_name, organiser_address, series_key NULL, platform, join_url NULL, marked_for_recording BOOL, marked_by (user|rule), skipped BOOL, remind_state, reminded_for_start_utc NULL, snooze_until NULL, updated_at)`. Unique `(dedupe_key, start_utc)`. Indexes on `start_utc` and `series_key`.
- `meeting_sources(meeting_id fk cascade, account_id fk cascade, calendar_id, event_id, etag NULL)`: one row per account/calendar that supplies the meeting. A meeting with no sources is deleted.
- `reminder_rules(id, scope (series|organiser), key, action (always|never|auto_record), created_at)`. Unique `(scope, key)`.

Settings (existing key/value store): `reminders.lead_minutes` (default 2). Times are UTC. Titles and addresses are stored in the database only. Large files: none.

Storage functions take and return pydantic types (`Meeting`, `Account`, `Rule`). Backup and restore already copy the database; the wipe path gains the vault entries via `CalendarAccountService.remove_all`, called under `ProviderService.paused`' lock order (the lock order comment in `providers.py` is extended: calendar accounts are taken at the same point as providers). Upgrade tests: from the 0001 and 0002 generations with data, restoring a backup made by each, and `alembic check`.

### D6. Sync

One job kind, `calendar.sync` (`jobs/kinds/calendar_sync.py`), `JobSettings(concurrency=1, max_attempts=3, timeout 120s)`, scheduled every 5 minutes with the existing recurring support (which already runs once, not once per missed slot). Its payload may name one account (after connect or reconnect or a calendar choice); otherwise it syncs all. The job loops over accounts and watched calendars, catching each failure into that account's state (D2), and raises `JobCannotSucceed` only when every account it tried is waiting for the user (reconnect, administrator approval, blocked). At most one job of the kind waits to run and none runs beside another (concurrency 1): a request that a pending job already covers is taken by it, and a request for every account (wake, network) while a sync runs is dropped. Accounts are walked least recently tried first (an in-memory count of when each account's sync last began; after a restart the stored order): a vendor that does not answer can hold one account for about a minute (three tries of 20 seconds), so the 120-second timeout may stop a run early, and the next run then starts with the accounts it did not reach. A run stopped early logs how many accounts it did not try, and a job whose timeout fired ends as a retry, never a success.

Account-specific triggers (connect, reconnect, watched-calendar change) queue at most one follow-up behind a running sync, because the running sync may have read its accounts or watched calendars before the change; the follow-up starts only after it ends. Wake and network triggers while a sync runs are dropped: the running sync already read fresh data, and the 5-minute schedule catches up.

Per calendar:
1. Window `[now, now + 14 days]` (and events still in progress: the window starts at now minus the longest meeting we keep, read from `start`/`end` overlap, not from start alone).
2. Ask the vendor hook for changes since `position`. Microsoft: `calendarView/delta` with `startDateTime`/`endDateTime`; Google: `events.list` with `syncToken`, `singleEvents=true`. A delta query needs a window fixed at the first read, so a Microsoft position also stores the window end; when the window has moved more than a day beyond that end, the next sync does a full read (this is the same code path as an invalid position, so it is tested once).
3. On `POSITION_INVALID` or no position: full read, collected completely before anything is written; then in one transaction the calendar's sources are replaced and the new position saved. An interrupted full read writes nothing.
4. Incremental changes apply in one transaction per calendar: upsert by `(account, calendar, event_id)`; removed or cancelled events delete their source row.
5. After writes, `Merger` recomputes affected meetings, and the service emits one `agenda.changed` event only if something changed, and asks the reminder scheduler to recompute (D8).

Dropping rules in the base `_filter`: all-day (`isAllDay` / a `date` instead of `dateTime`), declined (`responseStatus` `declined`), cancelled. A recurring series' exceptions are handled by the vendors' expanded occurrences (`calendarView` and `singleEvents=true`), so the core never evaluates recurrence rules.

Dedupe key: `ical_uid` if present, else the normalised join URL, else `account:event_id` (never merged). The unique key is `(dedupe_key, start_utc)`: a series shares one iCalUID across occurrences, so start time is part of identity. `series_key` is the iCalUID (or Microsoft's series master id mapped to it) so rules match across accounts. The brief says "iCalUID, then join URL plus start time"; we read it as the two keys in that order, both with start time, which also stops a recurring series from collapsing into one meeting.

Platform and join URL (`_common/join_links.py`, in the base): take the vendor's structured URL if declared, else the first https URL in location then description whose host matches a table (`teams.microsoft.com`, `teams.live.com` → Teams; `meet.google.com` → Meet; `zoom.us` and `*.zoom.us` → Zoom; `*.webex.com` → Webex), else a known "other" video host list, else none. Non-https is dropped. Links are normalised (no tracking query) only for dedupe comparison, never for opening.

Wake and network: two ports in `core/ports.py`, `PowerWatcher` and `NetworkWatcher`, each with `on_event(callback)`.
- Windows: `PowerWatcher` listens for `WM_POWERBROADCAST` / `PBT_APMRESUMEAUTOMATIC` on a hidden message-only window through `ctypes` (no new dependency); `NetworkWatcher` uses `NotifyIpInterfaceChange` through `ctypes`.
- Linux: both over D-Bus with `jeepney` (already a dependency for notifications): `org.freedesktop.login1.Manager.PrepareForSleep(false)` for wake, and `org.freedesktop.NetworkManager.StateChanged` (with systemd-networkd's `org.freedesktop.network1` as a second source) for the network.
- Fallback (also what the tests cover): a monotonic-vs-wall-clock gap detector in the scheduler tick. If a 30-second tick is late by more than 60 seconds, it is a wake. This covers a desktop with no login manager and any watcher that fails to start, and satisfies the "wake cannot be detected" scenario.
A watcher failure is logged at WARNING and never stops the app. Events are debounced to one sync trigger per 30 seconds.

### D7. Reminders

A `ReminderScheduler` in the core is a pure planner plus one timer thread; it does not run inside the HTTP threads or the job runner.

- `plan(now) -> list[Due]` is a pure function over meetings, rules and settings, so tests need no clock or threads. A meeting is due at `start - lead` if `remind_state` is `pending` and no `never` rule applies; an `in_progress` reminder is due when `start <= now < start + 10 min`, `now < end`, and `remind_state` is `pending`.
- The timer thread sleeps until the next due time or until woken (sync changed the agenda, settings changed, wake) and then asks `plan` again. Nothing is held in memory that is not also in the database, so restarts lose nothing.
- Exactly-once: the transition `pending → shown` and `reminded_for_start_utc = start` is written in one transaction before the notification is sent. A crash between the write and the send loses one reminder rather than repeating it; that choice is deliberate. A moved meeting (start changed) resets `remind_state` and `skipped`.
- Snooze sets `snooze_until = min(now + 1 min, start)` and `remind_state = snoozed`; the planner treats a due snooze as due.
- Overlap and simultaneous starts: one `Due` per meeting; each gets its own notification id (`reminder:<meeting_id>:<start_epoch>`), so nothing merges.
- The notification: category `reminders`; title is the meeting title, body the start time (and "in progress" when it is); actions `record`, `join-record` (only with a join URL), `snooze`, `skip`. That is four, and `MAX_NOTIFICATION_ACTIONS` is three, so this change raises it to four in `core/ports.py` and the `notifications` delta spec says "up to four". Windows toasts allow it. On Linux the freedesktop spec sets no limit but servers differ; the Linux sender already reports `actions=False` for a server without the `actions` capability, which sends the reminder to the in-app banner with all four actions. A server that advertises actions but shows fewer buttons is a known gap, covered by the manual test in `docs/notifications-manual-test.md` (GNOME and KDE).
- Actions are routed by the existing activation handler to `ReminderActions`: `record` and `join-record` call `MeetingService.mark_for_recording(meeting_id, by="user")`; `join-record` additionally calls `UrlOpener.open(join_url)`; `snooze`, `skip` update the row. Opening a URL is a port, `UrlOpener` in `core/ports.py`, with a Windows implementation (`os.startfile(url)`, which uses the default handler and no shell) and a Linux one (`xdg-open` with the URL as the only argument and a timeout, as `SystemFolderOpener` does). Only `https` URLs from `meetings.join_url` are ever opened; an action never carries the URL itself. The same `UrlOpener` opens the sign-in page.
- After wake or start the scheduler runs `plan` immediately, so "in progress" reminders for the last 10 minutes appear.
- Rules: `RuleService` resolves `series > organiser > default` for a meeting. `auto_record` on a meeting applies `marked_for_recording = true, marked_by = rule` when the meeting is merged or a rule is created; removing the rule clears only `marked_by = rule`. The service has no code path that creates a rule except the explicit API call from the rules screen, which the UI only calls from a button labelled for that purpose.
- Nothing here calls recording code. The follow-up change replaces `mark_for_recording`'s effect by starting capture; the mark remains the same column.

### D8. API and events

`scribe.server` pydantic models and routes (thin over `scribe.core`): `GET /calendar/vendors`; `GET /calendar/accounts`; `POST /calendar/sign-ins` (vendor id, registration values) returning session id and URL; `GET /calendar/sign-ins/{id}`; `DELETE /calendar/sign-ins/{id}`; `POST /calendar/accounts/{id}/reconnect`; `DELETE /calendar/accounts/{id}`; `GET`/`PUT /calendar/accounts/{id}/calendars`; `GET /calendar/agenda?from&to`; `PUT /calendar/meetings/{id}/mark`, `/skip`; `POST /calendar/meetings/{id}/join` (no body; opens the meeting's own link in the system browser and does not mark it; `no_join_url` for a meeting without one, `open_failed` if it cannot open); `GET`/`POST`/`DELETE /calendar/rules`; `POST /calendar/meetings/{id}/rules` (scope `series` or `organiser`, action; the core takes the key from the meeting, so none is sent, and answers `unknown_meeting` or `no_rule_key` for a meeting without a series key or organiser address); each rule carries a server-computed `label` (an organiser's address, or the title of the series' latest stored meeting, else null; never stored); `GET`/`PUT /settings/reminders`; `POST /calendar/setup-guide/open` (no body; opens the fixed setup-guide address in the system browser, answers `open_failed` if it cannot). Errors use the existing coded error shape, with codes `missing_registration`, `admin_approval_needed`, `blocked_by_policy`, `reconnect_needed`, `different_account`, `sign_in_cancelled`, `sign_in_timeout`, `sign_in_failed`, `vendor_unreachable`, `store_locked`, `store_unavailable`, `store_failed`, `data_unavailable`, `no_rule_key`, and the codes below, each with its HTTP status: 404 `unknown_vendor`, `unknown_account`, `unknown_sign_in`, `unknown_meeting`, `no_join_url`, `unknown_rule`; 409 `data_busy` (the data is being replaced by a restore or delete-all; `data_unavailable` is also 409); 422 `invalid_rule`, `invalid_lead_time`, `invalid_range` (an agenda window that is empty or longer than 31 days), `invalid_registration`, `no_rule_key`, `missing_registration`; 503 `services_unavailable`, `sign_in_unavailable`, `open_failed`, `store_locked`, `store_unavailable`, `store_failed`. Clients treat a code they do not know as a generic failure. Nothing returns a token, client secret or vendor error text; the client secret is returned masked.

New event types in `events/models.py`: `calendar.accounts.changed`, `calendar.agenda.changed`, `calendar.rules.changed`, and `settings.changed` gains area `reminders`. No payload beyond the type. Then `pnpm gen:api`, committing `schema.d.ts` and the generated zod events.

### D9. UI

Feature folder `ui/src/calendar/`.

- Pages: `AgendaPage` (route `/agenda`, the page reminder clicks open), `CalendarAccounts` section inside Settings, `ReminderSettings` (the lead time), `RulesList`. The "reminders" category switch is not in `ReminderSettings`: it is one more category in the existing `NotificationSettings`, which lists every notification category.
- Chakra: `Stack`, `Heading`, `Text`, `Badge` (platform, state, recording mark), `Button`, `Card`, `Field` + `Input` + `NativeSelect` (registration form), `Checkbox` (calendar choice, from `components/ui/checkbox`), `Dialog` (sign-in progress and rule editing, from `components/ui/dialog`), `Alert` (account state and the admin-approval text, from `components/ui/alert`), `Switch`, `Skeleton`, `EmptyState`. Snippets that are missing (`switch`, `empty-state`, `native-select` as needed) are added with the Chakra CLI, not hand-written. Platform badges use `colorPalette` through a recipe `platformBadge` and the account state through `stateAlert`, both added to `theme/system.ts` with semantic tokens; no fixed colours.
- Queries in `calendar/queries.ts`: `useVendors` `['calendar','vendors']`; `useAccounts` `['calendar','accounts']`; `useAccountCalendars(id)` `['calendar','accounts',id,'calendars']`; `useAgenda(range)` `['calendar','agenda', range]`; `useRules` `['calendar','rules']`; `useReminderSettings` `['settings','reminders']`; `useSignInStatus(sessionId)` `['calendar','sign-ins',sessionId]` polled every second while the dialog is open. Mutations: `useStartSignIn` (invalidates nothing until done), `useCancelSignIn`, `useReconnect`, `useRemoveAccount`, `useWatchCalendars` (each invalidates `['calendar','accounts']` and `['calendar','agenda']`), `useMarkMeeting` and `useSkipMeeting` (`['calendar','agenda']`), `useCreateRule` and `useDeleteRule` (`['calendar','rules']` and `['calendar','agenda']`), `useSaveReminderSettings` (`['settings','reminders']`). All unwrap with `orThrow`.
- `invalidation.ts` maps `calendar.accounts.changed` to `[['calendar','accounts']]`, `calendar.agenda.changed` to `[['calendar','agenda']]`, `calendar.rules.changed` to `[['calendar','rules'],['calendar','agenda']]`, and `settings.changed` area `reminders` to `[['settings','reminders']]`.
- zustand `calendar/store.ts`: `useSignInStore` holds the open sign-in session id and dialog step so the onboarding step and the settings screen share one in-progress sign-in. No registration value, token or title is kept in a store. Everything else (form fields, selected day) is local `useState`.
- zod: `registrationFormSchema(vendor)` builds the schema from the vendor's declared fields (required, GUID-shaped Microsoft client ID, authority either `common`, `organizations`, `consumers` or a GUID or a domain), and `leadTimeSchema` (integer 0–60). The agenda's day range comes from the URL (`/agenda?day=`) and is validated with zod.
- Onboarding: three entries added to `onboarding/steps.tsx` (`calendar-accounts`, `calendar-choose`, `reminder-lead-time`), reusing the same components as settings.
- Setup help: the registration form and the account state alerts for administrator approval and reconnect show a link, "How to set up an app registration", that opens the repository's setup guide in the system browser. The address is defined once, in `ui/src/calendar/links.ts`: `SETUP_GUIDE_URL = 'https://github.com/srprasanna/meet-scribe/blob/main/docs/calendar-setup.md'` (repository `srprasanna/meet-scribe`, default branch `main`). The link is a `Button`, not an anchor with an `href`, and never navigates the webview or uses `window.open`, so the Content Security Policy gains nothing (no new `connect-src`, `frame-src` or `navigate-to` entry; the page is never loaded by the webview). Pressing it calls `POST /calendar/setup-guide/open`, and the core opens the address through its `UrlOpener` (D7), the same port that opens sign-in pages and join URLs, so Windows and Linux behave as in D10. The core holds the same address as a constant and opens only that one; the route takes no URL, so the UI cannot ask the core to open anything else. A test fails if the two constants differ. If the opener fails, the route answers with an error code and the UI shows `SETUP_GUIDE_URL` as text to copy. The app does not ship or render the file.
- Accessibility: each control has a label; the sign-in `Dialog` uses Chakra's focus handling; state is text, never colour alone.

### D10. Windows and Linux differences, in one place

| Concern | Windows | Linux |
|---|---|---|
| Open the browser / join URL | `os.startfile(url)` | `xdg-open <url>` with the user's desktop environment |
| Wake | message-only window, `PBT_APMRESUMEAUTOMATIC` | `login1.PrepareForSleep(false)` |
| Network return | `NotifyIpInterfaceChange` | NetworkManager `StateChanged` / systemd-networkd |
| Reminder notification | toast, installed copy only; four buttons | freedesktop; in-app banner if the server lacks `actions` |
| Loopback | same on both | same on both |

### D11. Setup guide: `docs/calendar-setup.md`

A repository file, so it can be corrected without a release, and linked from the account settings screen (D9). It holds, separately for each vendor:
- **Microsoft:** registering an app in Microsoft Entra (single tenant or multi-tenant, "Mobile and desktop applications" platform with redirect `http://127.0.0.1`, no client secret needed); delegated permissions `Calendars.Read`, `User.Read`, `offline_access`; where to find the client ID and tenant for the authority field; and the **admin-consent case**: a managed work tenant (for example a consultancy such as BeeHyv) where users may not consent to apps. It explains that AADSTS65001 or AADSTS90094 means an administrator must approve the app, gives a short text the user can send to the administrator naming the app, the three permissions and that they are read-only and delegated, and how the administrator grants tenant-wide consent. It also covers AADSTS53003 (Conditional Access), where the answer is to ask the administrator and not to retry.
- **Google:** a Google Cloud project, enabling the Google Calendar API, the OAuth consent screen, a "Desktop app" client (loopback redirect on any port, no redirect URI to list), the scopes `calendar.readonly`, `openid`, `email`, where to copy the client ID and client secret, and **Testing vs In production**: an app left in Testing mode ends refresh tokens after 7 days and limits sign-in to listed test users, so the guide says to set the publishing status to "In production" (an unverified app shows a warning screen the user clicks through; for personal use no verification is needed for the user's own account) to avoid weekly reconnects, which is what Google `invalid_grant` usually means here.
- What leaves the machine, in the same words as the proposal.

Alternatives: in-app help text (rejected: it needs a release to fix and duplicates the vendors' changing consoles) and a wiki (rejected: outside the repository, so the docs and the code can drift apart).

## Risks / Trade-offs

- **Users cannot always register an app** (corporate tenants, Google "Testing" mode ends refresh tokens after 7 days) → clear states with text for each (D2); the account settings screen links to `docs/calendar-setup.md`, a repository file (D11); the built-in registration hook (D3) is the long-term fix.
- **Polling every 5 minutes** means a new or moved meeting may take up to 5 minutes to appear → accepted; wake, network and account events trigger an immediate sync, and a reminder uses what the agenda holds at that moment.
- **Reminder lost in a crash between write and send** → accepted in favour of never repeating (D7).
- **Four notification actions** exceed the existing limit of three and some Linux servers show fewer → the limit is raised to four, the existing capability fallback shows the banner, and manual tests cover GNOME and KDE (D7).
- **Delta queries are window-bound on Microsoft** → full read when the window drifts (D6), at most once a day per calendar.
- **Dedupe could merge two different meetings** that share a join link and start (a recurring "standing" link used by two teams at the same time) → merged only when iCalUID is absent; a rare accepted case.
- **Wake/network watchers use platform APIs through `ctypes` and D-Bus** that cannot be exercised on CI → covered by fakes, plus the clock-gap fallback, plus `hardware`-marked tests.
- **Tokens in memory** during a sync → short-lived, never logged; the access token is also kept in the vault only so a restart within its lifetime does not need a refresh, and can be dropped without loss of function.
- **Vendor API changes** (Graph delta behaviour, Google sync-token expiry) → contract tests use recorded responses; `live` tests (marked, skipped by default) run against real accounts by hand.

## Migration Plan

Revision `0003_calendar` creates only new tables; no existing data changes. Rollback of the app version is covered by the existing "data from a newer version is refused" rule: an older app will refuse a generation-3 database rather than corrupt it, and the pre-migration backup (existing behaviour) is the way back. The change ships dark in effect: with no account connected nothing is requested and no reminder appears.
