# Tasks

Requirement names refer to the specs in this change. Tests use fakes and recorded HTTP; tasks marked (live) or (hardware) are separate and skipped by default.

## 1. Registry: OAuth sign-in and several accounts

- [x] 1.1 Add `ProviderKind.CALENDAR`, `OAuthSignIn`, `multi_account` and optional `tester` to `core/registry.py`; refuse declarations with both or neither of `fields` and `sign_in`. Satisfies: Calendar is a provider kind; A vendor can declare an OAuth sign-in. Verify: registry unit tests for valid, both, neither and duplicate ids; existing registry tests still pass.
- [x] 1.2 Add `registration_for` with the built-in fallback hook and `registration_source`. Satisfies: A default app registration can be added later. Verify: tests with and without a declared default, and that no caller names the source.
- [x] 1.3 List calendar vendors through the existing vendors route and mention sign-in vs fields in the pydantic model; run `pnpm gen:api`. Satisfies: Vendors are listed by provider kind. Verify: server test lists a fake calendar vendor; `pnpm gen:api` leaves no diff.

## 2. Storage

- [x] 2.1 Add models in `storage/models/calendar.py` (accounts, watched calendars, meetings, sources, rules) and storage functions returning pydantic types. Satisfies: The agenda is stored locally and migrated safely. Verify: storage tests for CRUD, unique keys, cascade, UTC round trip; no model leaves `scribe.storage`.
- [x] 2.2 Draft revision `0003_calendar` with `--autogenerate`, review by hand, set `PRAGMA user_version = 3`. Verify: `alembic check` passes and `downgrade`/`upgrade` run on a copy.
- [x] 2.3 Upgrade tests: from the 0001 and 0002 generations with data, and restore of a backup made by each released version; a failing migration leaves old data untouched. Verify: new tests in `tests/storage/` pass.
- [x] 2.4 Make delete-all and restore handle calendar data and vault entries, and extend the lock-order comment. Verify: wipe test shows no accounts, meetings or `calendar/*` vault names remain.

## 3. Calendar base class and contract suite

- [x] 3.1 Write `providers/calendar/base.py` (public methods, abstract hooks, `VendorProblem`, capability check, window, filters, redaction, token refresh persisted before use). Satisfies: Calendar is a provider kind; Only read-only permissions are requested. Verify: base tests with a fake vendor, including that only GET and the token POST are ever sent.
- [x] 3.2 Write `providers/_common/oauth.py` (PKCE, state, token calls over `httpx2`) and `loopback.py` (127.0.0.1 port 0, one route, state check, 10-minute timeout, Host check). Satisfies: Sign-in uses the system browser and a loopback address. Verify: tests for wrong state, cancel, timeout, wrong Host, port closed afterwards.
- [x] 3.3 Write `providers/_common/join_links.py` (platform table, order: structured data, location, description; https only). Satisfies: Each meeting records its platform and join link. Verify: table-driven tests for Teams, Meet, Zoom, Webex, other, none, non-https.
- [x] 3.4 Write `tests/providers/calendar/test_contract.py`, parametrised over the fake and every registered calendar vendor, using recorded responses. Verify: the suite runs with no network and fails if a vendor sends a write.

## 4. Vendors

- [x] 4.1 `providers/calendar/microsoft.py`: authority handling (common or tenant), scopes `Calendars.Read User.Read offline_access`, Graph `calendarView/delta`, event mapping, error mapping (AADSTS65001/90094, 53003, invalid_grant, 410). Satisfies: Each account uses the user's own app registration; Sign-in and token failures are shown as clear states. Verify: contract suite passes with recorded Graph responses; each error code reaches its `VendorProblem`.
- [x] 4.2 `providers/calendar/google.py`: client ID and secret, scopes `calendar.readonly openid email`, `events.list` with sync tokens and `singleEvents`, calendar list, `invalid_grant` and 410 mapping. Verify: contract suite passes with recorded Google responses.
- [ ] 4.3 Record fixtures once from real accounts, with identities and titles replaced, and document how in `tests/providers/calendar/fixtures/README.md`. Verify: fixtures contain no real address or token (a test scans for them).
- [x] 4.4 (live) Marked `live` tests that sign in by hand and sync a real calendar for each vendor. Verify: skipped by default; documented command runs them.

## 5. Accounts service

- [x] 5.1 Add `UrlOpener` and `BrowserOpener` ports in `core/ports.py`, with Windows (`os.startfile`) and Linux (`xdg-open`, URL as the only argument, timeout) implementations and fakes. Satisfies: Sign-in uses the system browser; Reminders offer Join & record. Verify: unit tests for both platforms with injected runners, including a failing opener.
- [x] 5.2 Write `CalendarAccountService`: begin, status, cancel, reconnect (same address check), remove (ordered, retryable, finishes after restart), calendars and watch, states. Vault names `calendar/<account_id>/...`. Satisfies: Accounts are connected per vendor; An account can be reconnected; An account can be removed; The user chooses which calendars are watched. Verify: service tests with the fake vendor covering two accounts, same account twice, secret store failure, removal failure and retry.
- [x] 5.3 Map every `VendorProblem` to a state and fixed text (admin approval names the three permissions; Google text mentions revoked or Testing mode). Satisfies: Sign-in and token failures are shown as clear states. Verify: tests assert text and that vendor error text never appears in state, logs or API output.
- [x] 5.4 Server routes and pydantic models for vendors, sign-ins, accounts, calendars, and `POST /calendar/setup-guide/open` (opens only the fixed guide address through `UrlOpener`; `open_failed` on error; Windows and Linux openers faked); run `pnpm gen:api`. Verify: server tests incl. masked client secret; generated schema committed.

## 6. Sync

- [x] 6.1 `Merger`: dedupe key and series key, sources, declined/all-day exclusion, retention of 7 days. Satisfies: The same meeting seen twice appears once; Declined and all-day events are left out. Verify: table-driven tests for every dedupe scenario, including a series across two accounts.
- [x] 6.2 `CalendarSyncService` and job kind `calendar.sync` (concurrency 1, no duplicate queueing, per-account failure states, no retry for access revoked, Retry-After). Satisfies: Sync is incremental; Failures of one account do not stop the others. Verify: tests for no change, one change, invalid position with full read, interrupted full read, one account failing, outage, offline.
- [x] 6.3 Window handling for Microsoft delta (position stores window end; full read after drift). Satisfies: The agenda covers the next 14 days. Verify: test with a fake clock moving more than a day.
- [x] 6.4 Cancelled and moved events update within one sync, clearing skip and mark-by-rule on a time change. Satisfies: Cancelled and moved events update within one sync. Verify: tests for cancel, move, move after skip.
- [x] 6.5 Schedule: recurring 5 minutes, and immediate runs after connect, reconnect and calendar change. Satisfies: Sync runs on a schedule and when the situation changes. Verify: tests with the job fake showing one queued run for repeated triggers.
- [x] 6.6 `PowerWatcher` and `NetworkWatcher` ports; Windows (`ctypes`) and Linux (`jeepney`) implementations; clock-gap fallback; 30-second debounce; failures logged and ignored. Satisfies: sync on wake and on network return. Verify: unit tests with fake watchers and a fake clock for the gap fallback, one test per platform implementation with a fake backend.
- [ ] 6.7 (hardware) Manual and marked tests for real wake and network events on Windows and on Linux; record steps in `docs/calendar-manual-test.md`. Verify: skipped by default; steps run as written.
- [x] 6.8 Agenda events (`calendar.accounts.changed`, `calendar.agenda.changed`, `calendar.rules.changed`, settings area `reminders`) in `events/models.py`, sent only on real change, no payload data; routes for agenda, mark, skip. Satisfies: Calendar events prompt refetching. Verify: bus tests (sent once on change, not on no change); `pnpm gen:api`.
- [x] 6.9 Log only counts and states. Satisfies: The agenda never exposes sensitive data in logs or events. Verify: a test runs a sync with titles and URLs in the data and scans captured logs at INFO and above.

## 7. Reminders

- [x] 7.1 Raise `MAX_NOTIFICATION_ACTIONS` to 4, update the Windows and Linux senders and the existing tests, add the "reminders" category to `BUILTIN_CATEGORIES`. Satisfies: Reminders are a category; Native notifications with actions. Verify: notification tests with four actions on both senders; category on by default and switchable.
- [x] 7.2 Planner `plan(now)` (pure): lead time, in progress within 10 minutes after wake, overlap, never rule, exactly-once state. Satisfies: A reminder is shown before each meeting; A reminder is shown once per meeting; Meetings already started are reminded as in progress after wake; Overlapping meetings each get a reminder. Verify: table-driven tests for each scenario with a fake clock.
- [x] 7.3 Scheduler thread and notification sending (state written before the send; notification id `reminder:<meeting>:<start>`; body without link). Satisfies: Reminders carry only what the user needs. Verify: tests with a fake sender for restart, moved meeting, refused notification falling back to the banner, and no URL in text.
- [x] 7.4 `ReminderActions`: record, join-record (mark then open), snooze (to at most the start), skip, once per notification, stale after restart. Satisfies: Reminders offer Record, Join & record, Snooze and Skip. Verify: tests per action, double click, URL failing to open, and that no recording code is reachable (import test).
- [x] 7.5 Mark and clear for recording from the agenda API. Satisfies: A meeting can be marked for recording without recording. Verify: API tests; cancelled meeting removes mark.
- [x] 7.6 `RuleService` (series beats organiser; auto-record marks only, created only by the explicit API call; removal clears only rule marks) and routes. Satisfies: The user can set rules per series and per organiser; Auto-record only marks, and only on the user's own rule. Verify: tests for precedence, across accounts, no implicit creation, removal.
- [x] 7.7 Lead time setting (integer 0 to 60, default 2) and routes. Verify: tests for limits and for reminders moving when changed.
- [x] 7.8 Notification body click opens the agenda (page named by the notification). Satisfies: A notification can name the page it opens. Verify: test with the shell-link fake.
- [ ] 7.9 (hardware) Manual test of four-button reminders on Windows, GNOME and KDE, added to `docs/notifications-manual-test.md`. Verify: skipped by default; steps run as written.

## 8. UI

- [x] 8.1 Add Chakra snippets needed (`switch`, `empty-state`, `native-select` if used) with the CLI; add `platformBadge` and `stateAlert` recipes and tokens to `theme/system.ts`. Verify: `pnpm check` passes; both colour modes render in a test with `renderWithProviders`.
- [x] 8.2 `calendar/queries.ts` and `calendar/store.ts` with the keys in design D9, and invalidation mappings for the new events (`events/invalidation.ts` and its test). Satisfies: Calendar events prompt refetching. Verify: hook tests mocking `useCore`; each mutation test asserts the keys it invalidates.
- [x] 8.3 Account settings: vendor choice, registration form (zod, built from the vendor's fields; instructions for redirect URI), sign-in dialog with waiting, cancel and manual URL, account list with state alerts, reconnect, remove, calendar checkboxes. Satisfies: Accounts are connected per vendor; Each account uses the user's own app registration; Sign-in uses the system browser; Accounts are listed with their state. Includes the "How to set up an app registration" button: `SETUP_GUIDE_URL` defined once in `ui/src/calendar/links.ts`, shown on the form and on the admin-approval and reconnect alerts, calling `POST /calendar/setup-guide/open` (no navigation in the webview, no `window.open`, no CSP change), with the address shown as copyable text when the route answers `open_failed`. Satisfies also: Setup help is one click away. Verify: Testing Library tests by role and label for success, admin approval needed, Conditional Access, reconnect needed, missing value, cancel, and the button on the form and on the admin-approval and reconnect alerts (mocking `queries.ts`); a test asserts `SETUP_GUIDE_URL` equals the core's constant and that `tauri.conf.json`'s CSP is unchanged by this change.
- [x] 8.4 Agenda page at `/agenda` with day grouping, platform and mark badges, join, mark, skip, rule actions, empty and no-account states, refetch on event. Satisfies: The agenda screen shows today and the next days. Verify: tests for each scenario including an event-driven refetch.
- [x] 8.5 Reminder settings and rules list (lead time with zod, auto-record created only by a button that explains it only marks for now). Satisfies: A reminder is shown before each meeting; Auto-record only marks. Verify: tests for limits and for no implicit rule creation.
- [x] 8.6 Onboarding steps `calendar-accounts`, `calendar-choose`, `reminder-lead-time`, skippable, not complete when skipped, upgrade notice. Satisfies: Calendar setup steps. Verify: `steps.calendar.test.tsx` and `OnboardingFlow.calendar.test.tsx` cover connect, choose, skipped, sign-in failure, and an existing user after upgrade.
- [x] 8.7 Use the new Chakra stack only; confirm no new `.css`, inline `style`, or raw controls. Verify: oxlint and `pnpm check` pass.

## 9. Documentation and integration checks

- [ ] 9.1 Write `docs/calendar-setup.md` as in design D11: Microsoft app registration (redirect `http://127.0.0.1`, the three permissions, finding client ID and tenant, the admin-consent case with a ready-to-send note to an administrator, and Conditional Access), Google Cloud project and Desktop client (consent screen, scopes, Testing vs In production and the 7-day token limit), and what leaves the machine. Satisfies: Setup help is one click away; Sign-in and token failures are shown as clear states. Verify: each step is followed once from scratch for each vendor, and a test checks that the file exists and that every error state's text agrees with its section headings.
- [x] 9.2 End-to-end check with fakes: connect two accounts, same meeting in both, sync, reminder shown once, Join & record marks and opens the URL, wake shows "in progress", remove an account. Verify: the integration test passes in `pytest` with no network.
- [ ] 9.3 Full local check and strict validation. Verify: `pnpm check` and `openspec validate add-calendar-and-reminders --strict` pass.

## Workflow follow-up

- Write the plan with `superpowers:writing-plans` to `docs/plans/<date>-add-calendar-and-reminders.md`.
- Attach `superpowers:verification-before-completion` evidence to the PR, then `openspec archive add-calendar-and-reminders`.
