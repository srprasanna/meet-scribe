# Calendar Accounts, Sync and Meeting Reminders Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Change id:** `add-calendar-and-reminders`

**Goal:** Connect Microsoft 365 and Google calendars read-only through OAuth, keep a merged local agenda of the next 14 days, and remind the user before each meeting, without recording anything.

**Architecture:** A new `calendar` provider kind (one base class, two vendor modules) behind an extended provider registry; accounts, sync, merge, reminders and rules are core services over new SQLite tables (revision 0003); sync is a recurring background job; wake and network events arrive through ports; the UI reads everything through TanStack Query and is refreshed by core events.

**Tech Stack:** Python 3.15, `uv`, SQLAlchemy 2.1 + Alembic, `httpx2`, `jeepney` (Linux D-Bus), `ctypes` (Windows), pydantic, FastAPI; React 19, Chakra UI v3, TanStack Query v5, zustand, zod 4, Vitest + Testing Library.

**Spec:** `openspec/changes/add-calendar-and-reminders/` — `proposal.md`, `design.md` (decisions D1–D11), `tasks.md`, and `specs/{calendar-accounts,calendar-sync,meeting-reminders,provider-registry,notifications,core-events,onboarding}/spec.md`. Requirement names below are those of the specs. Per CLAUDE.md the OpenSpec change owns WHAT; this plan owns HOW and changes no requirement.

## Global Constraints

- Python 3.15; `uv`; `ruff` (lint + format, line length 100); `pyright` strict on `src/scribe/core` and `src/scribe/providers`; `pytest`. UI: TypeScript strict (`~5.9`), oxlint, Vitest.
- **Every task ends with `pnpm check` passing** (ruff, pyright, pytest, UI typecheck/lint/test, cargo). A task that changes a pydantic model in `scribe.server` also runs `pnpm gen:api` and commits `ui/src/api/schema.d.ts` and the generated `ui/src/api/events.zod.ts`.
- **Tests first** in every task: write the test, see it fail for the stated reason, implement, see it pass. No test calls Microsoft, Google or any network; no test needs real audio, a real calendar or real OS wake/network events. Live and hardware tests are separate tasks marked `@pytest.mark.live` / `@pytest.mark.hardware` and skipped by default.
- Commit messages end with the attribution line the harness gives (`Co-Authored-By: ...`). Commit once per task.
- Provider kind `calendar`; vendor ids `microsoft`, `google`; vendor SDKs are not used (plain HTTPS through `httpx2`); vendor modules never import each other; shared code lives in `src/scribe/providers/_common/`. Callers use the base class and declared capabilities only, never `isinstance` of a vendor class.
- OAuth: authorization code + PKCE (S256), loopback redirect `http://127.0.0.1:<random port>/`, system browser, `state` checked, loopback closes after the sign-in ends or after **10 minutes**.
- Scopes, exactly: Microsoft `Calendars.Read`, `User.Read`, `offline_access`; Google `https://www.googleapis.com/auth/calendar.readonly`, `openid`, `email`. Nothing is ever written to a calendar: the only non-GET request is the token POST.
- Microsoft app registration values: client ID and authority (`common`, `organizations`, `consumers`, or a tenant GUID/domain). Google: client ID and client secret. Client ID and authority are account columns; client secret, refresh token and access token go only in the vault as `calendar/<account_id>/client_secret`, `calendar/<account_id>/refresh_token`, `calendar/<account_id>/access_token` (`account_id` is a random UUID, never the address).
- Error mapping: Microsoft AADSTS65001 and AADSTS90094 → administrator approval needed (text names `Calendars.Read`, `User.Read`, `offline_access`); AADSTS53003 → blocked by Conditional Access; Google `invalid_grant` → reconnect needed (text: access revoked, or app left in Testing mode where Google ends sign-ins after 7 days). Vendor error text is never stored, shown, or logged at INFO or above.
- Window: now to **+14 days**, plus meetings in progress; ended meetings kept **7 days**. Sync every **5 minutes**, plus wake, network return, account connect/reconnect and calendar-choice change; wake/network triggers debounced to one per **30 seconds**; no second sync while one runs.
- Dedupe: same iCalUID **and start time**; without iCalUID, same normalised join URL and start time. Declined and all-day events are left out; unanswered and tentative are kept.
- Reminders: lead time integer **0–60**, default **2**, setting `reminders.lead_minutes`; category id `reminders` (on by default); "in progress" reminders for meetings that started within the last **10 minutes** and not ended; snooze = `min(now + 1 minute, start)`; at most once per meeting and start time; four actions `record`, `join-record` (only with a join URL), `snooze`, `skip`; `MAX_NOTIFICATION_ACTIONS` becomes 4. Record, Join & record and auto-record only set `marked_for_recording`; no recording code exists or is reachable. Rules: scope `series` or `organiser`, action `always`, `never`, `auto_record`; series beats organiser; auto-record rules are created only by an explicit API call.
- Database: SQLAlchemy ORM models only inside `scribe.storage`; Alembic revision `0003` drafted with `--autogenerate`, reviewed by hand, sets `PRAGMA user_version = 3`; times stored UTC; secrets never in the database.
- Never log tokens, titles, attendees, join URLs, client secrets or position tokens at INFO or above. Events and notification text carry no tokens and no join URL.
- Windows and Linux differences (browser/URL opening, wake, network, notifications) each have their own implementation behind a `Protocol` in `scribe/core/ports.py` and their own test.
- The setup-guide address is `https://github.com/srprasanna/meet-scribe/blob/main/docs/calendar-setup.md`, defined in `ui/src/calendar/links.ts` and as one constant in the core; the route takes no URL; a test fails if they differ; the webview never navigates there and the CSP does not change.

## Review Focus

The spec says what must work; these are inputs it implies but no requirement names. Each has a test in the task named.

1. A vendor returns many pages, a next-page link that never ends, or an event with no start/end/id: pages are capped and the bad event is skipped, the sync still succeeds (Task 9, Task 11).
2. Two syncs (or a sync and a reconnect) refresh the same account's token at once: one refresh, the second reuses it (Task 9).
3. An account is removed while its sync is running: nothing is written back for it and no vault entry is recreated (Task 17, Task 18).
4. A meeting spans a daylight-saving change, or the user changes time zone: instants, reminder times and agenda days stay right (Task 3, Task 26, Task 38).
5. A title that is empty, very long, or holds markup/newlines: the notification and agenda show a bounded plain-text title (Task 27, Task 38).

---

## Group 1 — Storage (revision 0003)

### Task 1: Domain types, ORM models and revision 0003

**Satisfies:** calendar-sync *The agenda is stored locally and migrated safely*; design D5.

**Files:**
- Create: `src/scribe/core/calendar_types.py`, `src/scribe/storage/models/calendar.py`, `src/scribe/storage/migrations/versions/0003_calendar.py`, `tests/storage/test_calendar_migration.py`
- Modify: `src/scribe/storage/models/__init__.py`

**Interfaces:**
- Produces (`scribe.core.calendar_types`, pydantic `BaseModel`s with `frozen=True`, StrEnums): `Platform` (`teams meet zoom webex other none`), `AccountState` (`working needsReconnect adminApprovalNeeded blocked unreachable`), `RemindState` (`pending shown snoozed skipped`), `MarkedBy` (`user rule`), `RuleScope` (`series organiser`), `RuleAction` (`always never auto_record`), `AccountRecord`, `WatchedCalendar`, `SourceRef`, `MeetingRecord`, `RuleRecord` — fields exactly as design D5. All datetimes are aware.
- Produces (ORM rows, never exported from `scribe.storage`): `CalendarAccountRow`, `WatchedCalendarRow`, `MeetingRow`, `MeetingSourceRow`, `RuleRow`; unique `(vendor_id, lower(address))` on accounts, unique `(dedupe_key, start_utc)` on meetings, unique `(scope, key)` on rules, `meeting_sources` FK cascade on meeting and account.

- [ ] **Step 1: Failing tests** in `test_calendar_migration.py`, modelled on `tests/storage/test_jobs_migration.py`: `test_released_database_gains_the_calendar_tables[tag]` for each of `RELEASES` and the generation-2 fixture (assert `user_version == 3`, `alembic_version == generation_revision(3)`, earlier data unchanged via `data(path)`, every calendar table exists and is empty, the pre-migration backup copy `scribe.pre-v2.db` keeps its version 2); `test_backup_of_each_release_restores` (use `stage`/`stamped` helpers from `test_restore_compat`); `test_failing_migration_leaves_old_data` (use `make_script_location` with a broken generation-3 step, assert the old file is untouched); `test_unique_keys_and_cascades` (insert two meetings with the same dedupe key and start → `IntegrityError`; delete an account → its sources go).
- [ ] **Step 2:** `uv run pytest tests/storage/test_calendar_migration.py -v` → FAIL (no revision 0003).
- [ ] **Step 3:** Write the types, the models, then `uv run alembic revision --autogenerate -m "calendar" --rev-id 0003` from the migrations config; review by hand (unique expression index on `lower(address)` must be written with `op.create_index(..., sa.text("lower(address)"))`; autogenerate misses it); end `upgrade()` with `op.execute("PRAGMA user_version = 3")` and `downgrade()` with `= 2`.
- [ ] **Step 4:** Run the new tests and `uv run alembic check` → PASS (models and migration agree).
- [ ] **Step 5:** `pnpm check`, then commit `feat(storage): calendar tables, revision 0003`.

### Task 2: CalendarStore — accounts and watched calendars

**Satisfies:** calendar-accounts *Accounts are connected per vendor*, *An account can be removed*, *The user chooses which calendars are watched*.

**Files:** Create `src/scribe/storage/calendar.py`, `tests/storage/test_calendar_store_accounts.py`.

**Interfaces:**
- Produces `class CalendarStore:` `__init__(self, db: Database)`; each method one short transaction, raising `DataUnavailable` like `JobStore`:
  - `add_account(*, vendor_id: str, address: str, display_name: str, client_id: str, authority: str | None, registration_source: Literal["own","builtin"], now: datetime) -> AccountRecord` — id is `uuid4().hex`; raises `AccountExists(existing: AccountRecord)` for the same vendor and case-insensitive address.
  - `get_account(account_id: str) -> AccountRecord | None`, `list_accounts() -> list[AccountRecord]`, `find_account(vendor_id: str, address: str) -> AccountRecord | None`
  - `set_state(account_id: str, state: AccountState, now: datetime) -> None`, `set_last_sync(account_id: str, at: datetime) -> None`, `set_removing(account_id: str) -> None`, `delete_account(account_id: str) -> list[int]` (deletes rows and returns ids of meetings that lost their last source and were deleted too)
  - `replace_calendars(account_id: str, found: Sequence[CalendarInfo]) -> list[str]` (keeps watched flags and positions of calendars still present, adds new ones with `watched = is_primary`, drops vanished ones, returns the dropped ids); `list_calendars(account_id: str) -> list[WatchedCalendar]`; `set_watched(account_id: str, watched_ids: Collection[str]) -> list[int]` (returns meeting ids whose sources went away, deleting meetings left with none); `set_position(account_id: str, calendar_id: str, position: str | None, kind: str | None, through: datetime | None) -> None`
  - `CalendarInfo(id: str, name: str, is_primary: bool)` frozen dataclass in `core/calendar_types.py`.

- [ ] **Step 1: Failing tests**: add then list; same address in other case → `AccountExists`; two accounts of one vendor coexist; `replace_calendars` first call watches only the primary; second call keeps a user's extra watched calendar and drops a vanished one (returned); `set_watched` unwatching deletes a meeting supplied only by that calendar but keeps one that another watched calendar also supplies (insert fixtures through SQLAlchemy Core inside the test helper); `delete_account` returns deleted meeting ids and keeps shared meetings; `set_removing` is visible in `list_accounts`.
- [ ] **Step 2:** run → FAIL (`CalendarStore` missing).
- [ ] **Step 3:** Implement with `Model.model_validate(row, from_attributes=True)` converters like `storage/jobs.py`; times via the `_text`/`_time` pattern there (UTC ISO text).
- [ ] **Step 4:** run → PASS. **Step 5:** `pnpm check`; commit `feat(storage): calendar accounts and watched calendars`.

### Task 3: CalendarStore — meetings and sources

**Satisfies:** calendar-sync *The same meeting seen twice appears once*, *Cancelled and moved events update within one sync*, *The agenda covers the next 14 days* (retention); Review Focus 4.

**Files:** Modify `src/scribe/storage/calendar.py`, create `tests/storage/test_calendar_store_meetings.py`.

**Interfaces:**
- Consumes: `SourceEvent` (defined here in `core/calendar_types.py`): frozen dataclass `(account_id: str, calendar_id: str, event_id: str, etag: str | None, ical_uid: str | None, series_key: str | None, dedupe_key: str, title: str, start: datetime, end: datetime, organiser_name: str | None, organiser_address: str | None, platform: Platform, join_url: str | None)`.
- Produces on `CalendarStore`:
  - `apply_events(account_id: str, calendar_id: str, upserts: Sequence[SourceEvent], removed_event_ids: Collection[str], *, replace_all: bool) -> ChangeSummary` — one transaction; upsert source rows by `(account, calendar, event_id)`; a source whose event moved to another `(dedupe_key, start)` leaves its old meeting (deleted if it has no sources) and joins the new one; for a meeting whose `start` changed, `remind_state` resets to `pending`, `skipped = False`, `reminded_for_start = None`, `snooze_until = None`, and `marked_by == "rule"` marks are cleared (user marks too: design says a choice survives only while the start is unchanged); `replace_all` first removes this calendar's sources not in `upserts`. `ChangeSummary(changed: frozenset[int], deleted: frozenset[int])` (empty when nothing changed — compare before writing).
  - `get_meeting(meeting_id: int) -> MeetingRecord | None`, `list_meetings(start: datetime, end: datetime) -> list[MeetingRecord]` (overlapping the range, ordered by start, with `sources`), `prune_ended(before: datetime) -> list[int]`.
  - `set_mark(meeting_id: int, marked: bool, by: MarkedBy | None) -> bool`, `set_skipped(meeting_id: int, skipped: bool) -> bool`, `claim_reminder(meeting_id: int, start: datetime, now: datetime) -> bool` (atomic: only when `remind_state in (pending, snoozed)` and `reminded_for_start != start`; sets `shown` and `reminded_for_start`), `snooze(meeting_id: int, until: datetime) -> bool`.

- [ ] **Step 1: Failing tests**: two accounts supply the same dedupe key and start → one meeting, two sources; removing one source keeps the meeting, removing both deletes it; a series (same ical_uid, three starts) → three meetings sharing `series_key`; same join-URL key at different start → two meetings; a moved event clears skip, snooze, reminder state and a rule mark but the same-start update (title change) keeps them; `replace_all` drops a source missing from the new read and keeps the rest when the list is empty only if called with `replace_all=True`; `claim_reminder` twice for the same start → `True` then `False`, and after a move (new start) → `True` again; `prune_ended` deletes meetings that ended before the cutoff; a meeting across a DST change round-trips as the same instant (`datetime(2026,3,29,0,30,tzinfo=ZoneInfo("Europe/London"))`) and `list_meetings` finds it by UTC range.
- [ ] **Step 2:** FAIL. **Step 3:** Implement; `apply_events` uses Core bulk statements where more than one row; no ORM object leaves the session. **Step 4:** PASS. **Step 5:** `pnpm check`; commit `feat(storage): merged meetings and sources`.

### Task 4: CalendarStore — rules, and wipe/restore coverage

**Satisfies:** meeting-reminders *The user can set rules per series and per organiser*; calendar-sync *The agenda is stored locally and migrated safely* (delete all data).

**Files:** Modify `src/scribe/storage/calendar.py`, `src/scribe/storage/wipe.py` only if it lists tables explicitly (read it first); create `tests/storage/test_calendar_store_rules.py`, extend `tests/storage/test_wipe.py`.

**Interfaces:** Produces on `CalendarStore`: `add_rule(scope: RuleScope, key: str, action: RuleAction, now: datetime) -> RuleRecord` (replaces an existing `(scope,key)` rule), `list_rules() -> list[RuleRecord]`, `delete_rule(rule_id: int) -> RuleRecord | None`, `meetings_matching(scope: RuleScope, key: str, start_from: datetime) -> list[int]` (upcoming meetings whose `series_key` / organiser address matches, case-insensitive for organiser).

- [ ] **Step 1: Failing tests**: add/list/delete; second rule for same scope+key replaces the first; `meetings_matching` for a series across two accounts returns each meeting once; wipe test: after delete-all (`remove_data`) every calendar table is gone/empty (assert through a fresh `opened(...)` database).
- [ ] **Step 2–4:** fail, implement, pass. **Step 5:** `pnpm check`; commit `feat(storage): reminder rules`.

---

## Group 2 — Registry

### Task 5: Calendar kind, OAuth declarations and accounts in the registry

**Satisfies:** provider-registry *Calendar is a provider kind*, *A vendor can declare an OAuth sign-in*, *A vendor can have several connected accounts*, *Vendors are listed by provider kind* (modified), *The user can add a vendor's credentials* (modified).

**Files:** Modify `src/scribe/core/registry.py`, `src/scribe/core/providers.py`, `src/scribe/providers/__init__.py` docstring; create `tests/core/test_registry_oauth.py`, `tests/fakes/calendar_vendor.py` (declaration only for now). **Existing tests under `tests/core/` that cover the registry and `ProviderService` must not be edited.**

**Interfaces:**
- Produces in `registry.py`: `ProviderKind.CALENDAR = "calendar"`; `@dataclass(frozen=True) class Registration: values: Mapping[str, str]`; `@dataclass(frozen=True) class OAuthSignIn: scopes: tuple[str, ...]; registration: tuple[CredentialField, ...]; default_registration: Registration | None = None`; `VendorDeclaration` keeps its first six positional fields and gains `sign_in: OAuthSignIn | None = None`, `multi_account: bool = False`; `fields` and `tester` get defaults `()` and `None` (positional order unchanged so existing constructions work).
- Rules in `_problem`: exactly one of non-empty `fields` and `sign_in`; a `sign_in` vendor must have `multi_account=True`, a non-empty `scopes` of texts, valid `registration` fields (same checks as credential fields, ids unique), and needs no tester; a `fields` vendor still needs a tester and must have `multi_account=False`.
- `ProviderService.save/remove/test/status` for a vendor with `sign_in` raise `UnknownVendor` (key-based operations do not apply to accounts).

- [ ] **Step 1: Failing tests** (`test_registry_oauth.py`): a valid sign-in vendor is registered and listed under `ProviderKind.CALENDAR`; both fields and sign_in → not offered, another vendor still listed; neither → not offered; sign-in without `multi_account` → not offered; `registry.vendors(ProviderKind.CALENDAR)` is empty when none; `ProviderService(...).save("fake-calendar", {})` raises `UnknownVendor`; a fake LLM vendor saved twice still has one record (replace semantics unchanged).
- [ ] **Step 2:** FAIL. **Step 3:** Implement; also add `fake_calendar_declaration()` in `tests/fakes/calendar_vendor.py` (id `fake-calendar`, scopes `("read",)`, registration fields `client_id` non-secret and `client_secret` secret optional). **Step 4:** run the new tests **and** `uv run pytest tests/core -q` with `git diff --stat tests/core` showing only added files → PASS. **Step 5:** `pnpm check`; commit `feat(core): calendar provider kind and OAuth declarations`.

### Task 6: Registration resolution with a built-in fallback

**Satisfies:** provider-registry *A default app registration can be added later*.

**Files:** Modify `src/scribe/core/registry.py`; create `tests/core/test_registration_for.py`.

**Interfaces:** Produces `registration_for(vendor: VendorDeclaration, own: Mapping[str, str]) -> tuple[Registration, Literal["own","builtin"]]`: uses `own` when every required registration field is present; else `vendor.sign_in.default_registration` with `"builtin"`; else raises `MissingRegistration(fields: list[str])` (subclass of `Exception`, `fields` lists the missing required ids). A vendor without `sign_in` → `UnknownVendor`.

- [ ] **Step 1: Failing tests**: own values complete → `"own"`; missing `client_id` and no default → `MissingRegistration(["client_id"])`; missing with a default declared → default and `"builtin"`; own values present and default declared → own wins.
- [ ] **Step 2–4**; **Step 5:** `pnpm check`; commit `feat(core): resolve app registration with built-in fallback`.

---

## Group 3 — Calendar base class, OAuth/loopback, contract suite

### Task 7: Join-link and platform extraction

**Satisfies:** calendar-sync *Each meeting records its platform and join link*. (Pulled forward from the vendor/sync group because the base class in Task 8 converts events with it; the requirement is fully met here.)

**Files:** Create `src/scribe/providers/_common/__init__.py`, `src/scribe/providers/_common/join_links.py`, `tests/providers/__init__.py`, `tests/providers/_common/test_join_links.py`.

**Interfaces:** Produces `@dataclass(frozen=True) class JoinInfo: platform: Platform; url: str | None` and `extract_join(structured_url: str | None, location: str | None, description: str | None) -> JoinInfo` and `join_key(url: str) -> str` (lower-cased scheme/host, no query/fragment except Teams `/meetup-join/...` path kept; used only for dedupe, never for opening).

- [ ] **Step 1: Failing table-driven tests**: structured Teams URL → `TEAMS`; `https://meet.google.com/abc-defg-hij` in location → `MEET`; `https://us02web.zoom.us/j/123?pwd=x` in description → `ZOOM`, URL kept whole; `https://acme.webex.com/meet/x` → `WEBEX`; `https://whereby.com/room` → `OTHER`; no link → `NONE, None`; `http://zoom.us/j/1` → `NONE` (not https); order: structured beats location beats description; two links → the first by that order; `javascript:`/`file:` ignored; `join_key` equal for the same Zoom meeting with different `pwd`.
- [ ] **Step 2–4**; the platform table is host suffix based (`teams.microsoft.com`, `teams.live.com`, `meet.google.com`, `zoom.us`, `webex.com`) plus a short "other" host list. **Step 5:** `pnpm check`; commit `feat(providers): join link and platform extraction`.

### Task 8: OAuth/PKCE helpers and the loopback listener

**Satisfies:** calendar-accounts *Sign-in uses the system browser and a loopback address*; Review Focus 2 groundwork.

**Files:** Create `src/scribe/providers/_common/oauth.py`, `src/scribe/providers/_common/loopback.py`, `tests/providers/_common/test_oauth.py`, `tests/providers/_common/test_loopback.py`.

**Interfaces:**
- Produces `oauth.py`: `@dataclass(frozen=True) class Pkce: verifier: str; challenge: str` and `new_pkce() -> Pkce` (43–128 char verifier, S256 challenge, base64url without padding); `new_state() -> str` (≥ 32 random chars); `build_authorize_url(base: str, params: Mapping[str, str]) -> str`.
- Produces `loopback.py`: `class LoopbackListener:` `__init__(self, expected_state: str, timeout_s: float = 600.0)`; `start() -> str` (binds `127.0.0.1` port 0, returns `http://127.0.0.1:<port>/`); `wait() -> LoopbackResult` (blocking, returns `LoopbackResult(code: str | None, error: str | None, outcome: Literal["code","denied","timeout","cancelled"])`); `cancel() -> None`; `close()` idempotent. One route; requests with a wrong `state` or a `Host` header other than `127.0.0.1:<port>` answer 400 and the listener keeps waiting; success replies with a fixed static HTML page saying the user can return to the app.

- [ ] **Step 1: Failing tests**: PKCE challenge equals `base64url(sha256(verifier))`; two `new_state()` differ; loopback: a request with the right state returns the code and the port is closed afterwards (connect refused); wrong state → 400 and still waiting, then a right one succeeds; `error=access_denied` → outcome `denied`; wrong Host → 400; `timeout_s=0.2` → `timeout` and closed; `cancel()` from another thread → `cancelled`; the binding address is `127.0.0.1` only (`listener.address[0]`).
- [ ] **Step 2–4**: implement with `http.server.ThreadingHTTPServer` on a daemon thread; `Host` check by header. **Step 5:** `pnpm check`; commit `feat(providers): PKCE and loopback sign-in listener`.

### Task 9: CalendarProvider base class

**Satisfies:** calendar-accounts *Only read-only permissions are requested*, *Sign-in and token failures are shown as clear states*; calendar-sync *Sync is incremental*, *Declined and all-day events are left out*; design D2; Review Focus 1 and 2.

**Files:** Create `src/scribe/providers/calendar/__init__.py`, `src/scribe/providers/calendar/base.py`; add `VendorProblem`, `Grant`, `TokenResponse`, `AccountIdentity`, `RawChanges`, `SyncResult`, `StoredTokens`, `RawCalendar` to `src/scribe/core/calendar_types.py`; add `NotSupported` to `core/ports.py`; add `AccountSecrets` Protocol to `core/ports.py`; create `tests/providers/calendar/test_base.py`, `tests/fakes/calendar_vendor.py` (grow it into `FakeCalendarProvider`).

**Interfaces:**
- Produces (types): `VendorProblem` StrEnum `admin_consent_required blocked_by_policy access_revoked position_invalid rate_limited unreachable other`; `class ProviderProblem(Exception): problem: VendorProblem; retry_after: float | None`; `Grant = AuthorizationCodeGrant(code, verifier, redirect_uri) | RefreshGrant(refresh_token)`; `TokenResponse(access_token: str, refresh_token: str | None, expires_at: datetime, id_token: str | None)`; `AccountIdentity(address: str, display_name: str)`; `StoredTokens(access_token: str | None, refresh_token: str, expires_at: datetime | None)`; `AccountSecrets` Protocol: `tokens(account_id: str) -> StoredTokens | None`, `save_tokens(account_id: str, tokens: StoredTokens) -> None`, `client_secret(account_id: str) -> str | None`.
- Produces `class CalendarProvider(abc.ABC)` with `__init__(self, http: httpx2.Client, secrets: AccountSecrets, clock: Callable[[], datetime])` and public, never-overridden methods exactly as design D2: `sign_in_request(registration: Registration, redirect_uri: str) -> SignInRequest(url, verifier, state)`; `complete_sign_in(registration, code, verifier, redirect_uri) -> tuple[AccountIdentity, TokenResponse]`; `list_calendars(account: AccountRecord, registration: Registration) -> list[CalendarInfo]`; `sync(account, registration, calendar: WatchedCalendar, window: Window) -> SyncResult(events: list[SourceEvent], removed_event_ids: list[str], position: str | None, full: bool)`; `require(capability: str) -> None` raising `NotSupported`. Abstract hooks exactly as D2 (`_authorize_url`, `_token_request`, `_identity`, `_fetch_calendars`, `_fetch_changes`, `_to_event`, `_classify_error`), plus class attribute `capabilities: ClassVar[frozenset[str]]`, `scopes: ClassVar[tuple[str, ...]]`.
- The base: builds PKCE/state; calls `_token_request` and writes refreshed tokens to `secrets` **before** returning an access token (a per-account lock serialises refresh; a second caller after the lock re-reads and reuses); retries `rate_limited`/`unreachable` with backoff honouring `retry_after`, max 3 tries, then raises; maps `ProviderProblem` to `CredentialsRejected` / `VendorUnreachable` / `VendorFailed` via `raise ... from None` (no vendor text); `position_invalid` is handled inside `sync` (discard position, full read, `full=True`); caps pages at **50** per calendar read and skips events for which `_to_event` returns `None` or raises (logged without content); drops all-day, declined, cancelled; converts through `extract_join` and `join_key` and sets `dedupe_key = ical_uid + "|" if ical_uid else "join:" + join_key if url else "src:" + account_id + ":" + event_id`; refuses to send any request that is not GET (token POST excepted) by wrapping `http.send` in a guard that raises `AssertionError("no writes")`.

- [ ] **Step 1: Failing tests** with `FakeCalendarProvider` (scripted pages via `httpx2.MockTransport`): `sign_in_request` URL carries `code_challenge_method=S256`, the declared scopes only, a state; expired access token → one refresh and `save_tokens` called **before** the data request (record call order); two threads syncing the same account → exactly one refresh request (`threading.Barrier`) — Review Focus 2; `ProviderProblem(rate_limited, retry_after=2)` waits ≥ 2 (fake sleeper) then succeeds; `access_revoked` → `CredentialsRejected`; `unreachable` ×3 → `VendorUnreachable`; `position_invalid` → second request without position and `full=True`; a calendar that returns a `next` link forever stops at 50 pages and does not hang; an event with no start is skipped and the others kept — Review Focus 1; all-day/declined/cancelled omitted but tentative and unanswered kept; a vendor that issues a POST to an event URL → guard raises; `require("delta-sync")` on a vendor lacking it → `NotSupported`; log capture at INFO+ holds no title, URL or token.
- [ ] **Step 2:** FAIL. **Step 3:** Implement. **Step 4:** PASS (`uv run pyright` strict on `providers`). **Step 5:** `pnpm check`; commit `feat(providers): calendar provider base class`.

### Task 10: Contract test suite and the fake vendor

**Satisfies:** design D2 contract tests; CLAUDE.md "Every kind has a contract test suite".

**Files:** Create `tests/providers/calendar/test_contract.py`, `tests/providers/calendar/cases.py`, `tests/providers/calendar/conftest.py`; extend `tests/fakes/calendar_vendor.py`.

**Interfaces:**
- Produces `cases.py`: `class ContractCase(Protocol)`: `id: str`; `declaration: VendorDeclaration`; `make(http: httpx2.Client, secrets: AccountSecrets, clock) -> CalendarProvider`; `transport(scenario: str) -> httpx2.MockTransport` for scenarios `sign_in`, `calendars`, `first_sync`, `empty_delta`, `one_change`, `invalid_position`, `declined`, `all_day`, `cancelled`, `recurring`, `problem:<VendorProblem>`; `registration: Registration`; `expected_scopes: tuple[str, ...]`. `CASES: list[ContractCase]` starts with the fake and is extended in Tasks 11 and 12 by adding each registered calendar vendor.
- Produces test `test_contract.py` parametrised with `CASES` (ids = case ids), asserting: scopes in the sign-in URL equal `expected_scopes` and `declaration.sign_in.scopes`; code exchange yields an identity; `first_sync` returns events with title/start/end/platform; `empty_delta` returns no events and keeps the position; `one_change` returns exactly one event; `invalid_position` ends with `full=True`; declined, all-day and cancelled absent; recurring → occurrences sharing `series_key`; each `problem:*` response surfaces as the right exception from the public method (`access_revoked` → `CredentialsRejected`, `unreachable` → `VendorUnreachable`, `other` → `VendorFailed`) and **admin_consent_required, blocked_by_policy, access_revoked** are reachable through `ProviderProblem.problem` as exercised via the base's classification hook; no non-GET request except the token POST (transport records methods); vendor error text absent from exception strings.

- [ ] **Step 1:** write `cases.py` (fake only) and the test file; **Step 2:** run → FAIL until the fake supplies every scenario; **Step 3:** complete the fake; **Step 4:** PASS; confirm `uv run python -c "import httpx2; httpx2.MockTransport"` works first (fall back to a small `httpx2.BaseTransport` subclass if it does not). **Step 5:** `pnpm check`; commit `test(providers): calendar contract suite with a fake vendor`.

---

## Group 4 — Microsoft and Google

### Task 11: Microsoft (Graph) vendor

**Satisfies:** calendar-accounts *Each account uses the user's own app registration*, *Only read-only permissions are requested*, *Sign-in and token failures are shown as clear states*; calendar-sync *Sync is incremental*; design D2/D6.

**Files:** Create `src/scribe/providers/calendar/microsoft.py`, `tests/providers/calendar/microsoft_case.py`, `tests/providers/calendar/recordings/microsoft/*.json`; modify `src/scribe/providers/__init__.py` (append `MICROSOFT`), `tests/providers/calendar/cases.py` (add the case).

**Interfaces:** Produces `class MicrosoftCalendar(CalendarProvider)` and `MICROSOFT: VendorDeclaration` (id `microsoft`, name `Microsoft 365`, kind `CALENDAR`, capabilities `("delta-sync","multiple-calendars","join-link-data","response-status")`, `multi_account=True`, `sign_in=OAuthSignIn(scopes=("Calendars.Read","User.Read","offline_access"), registration=(CredentialField("client_id","Application (client) ID",secret=False), CredentialField("authority","Authority (common, or a tenant)",secret=False,required=False)))`). Authority default `common`; authorize/token URLs `https://login.microsoftonline.com/<authority>/oauth2/v2.0/{authorize,token}`; identity from `GET https://graph.microsoft.com/v1.0/me` (`mail` or `userPrincipalName`); calendars from `/me/calendars`; changes from `/me/calendars/{id}/calendarView/delta?startDateTime=&endDateTime=` with `Prefer: odata.maxpagesize=100`, position = `@odata.deltaLink` stored with the window end (full read when the window end drifted > 1 day, via the same `position_invalid` path); event mapping uses `iCalUId`, `seriesMasterId`, `isAllDay`, `isCancelled`, `responseStatus.response`, `onlineMeeting.joinUrl`, `location.displayName`, `body.content`, `@removed` → removed ids. `_classify_error`: `error_codes` / `error_description` prefixes `AADSTS65001`,`AADSTS90094` → `admin_consent_required`; `AADSTS53003` → `blocked_by_policy`; `invalid_grant`, `AADSTS70008`, `AADSTS50173` → `access_revoked`; HTTP 410 `syncStateNotFound` → `position_invalid`; 429/503 → `rate_limited` with `Retry-After`; connection errors → `unreachable`; else `other`.

- [ ] **Step 1: Failing tests**: add `MicrosoftCase` to `CASES` (fixtures hand-built from Graph's documented response shapes with synthetic identities; they are replaced by true recordings in Task 13) so the whole contract suite runs for `microsoft`; plus vendor-specific tests: authority `common` vs a tenant GUID changes the authorize URL; delta link round trip including the window end; `@removed` entries become removed ids; AADSTS65001/90094/53003 bodies map to the right problems; Teams `onlineMeeting.joinUrl` → `Platform.TEAMS`; recurring `occurrence` events share `series_key = seriesMasterId or iCalUId`; the `Prefer` and `Authorization` headers are sent and never logged.
- [ ] **Step 2–4**; **Step 5:** `pnpm check`; commit `feat(providers): Microsoft calendar vendor`.

### Task 12: Google (Calendar API) vendor

**Satisfies:** same requirements as Task 11 for Google; calendar-accounts *Sign-in and token failures* (`invalid_grant`).

**Files:** Create `src/scribe/providers/calendar/google.py`, `tests/providers/calendar/google_case.py`, `tests/providers/calendar/recordings/google/*.json`; modify `src/scribe/providers/__init__.py`, `tests/providers/calendar/cases.py`.

**Interfaces:** Produces `class GoogleCalendar(CalendarProvider)` and `GOOGLE: VendorDeclaration` (id `google`, name `Google Calendar`, same capabilities, `multi_account=True`, scopes `("https://www.googleapis.com/auth/calendar.readonly","openid","email")`, registration fields `client_id` (non-secret), `client_secret` (secret)). Authorize `https://accounts.google.com/o/oauth2/v2/auth` with `access_type=offline` and `prompt=consent`; token `https://oauth2.googleapis.com/token` (client secret sent from `secrets.client_secret`); identity from the `id_token` claims (`email`, `name`) — no extra call; calendars `GET /calendar/v3/users/me/calendarList`; changes `GET /calendar/v3/calendars/{id}/events` with `singleEvents=true`, `timeMin/timeMax` for a full read and `syncToken` after (position = `nextSyncToken`; a `syncToken` request sends no time bounds, as Google requires); `status: cancelled` → removed; `attendees[].self.responseStatus == declined` → dropped; all-day = `start.date`; join URL from `conferenceData.entryPoints[video].uri`, then `hangoutLink`, then location/description; `_classify_error`: `invalid_grant` → `access_revoked`; 410 → `position_invalid`; 403 `rateLimitExceeded`/429/503 → `rate_limited`; else as Task 11.

- [ ] **Step 1: Failing tests**: add `GoogleCase`; vendor-specific: `invalid_grant` body → `access_revoked` and the account-facing exception is `CredentialsRejected`; a sync-token request has no `timeMin`; 410 → full read; `hangoutLink` → `Platform.MEET`; `prompt=consent`/`access_type=offline` present; client secret read from the secrets port, never from logs or exception text.
- [ ] **Step 2–4**; **Step 5:** `pnpm check`; commit `feat(providers): Google calendar vendor`.

### Task 13: (live) Re-record fixtures against real accounts

**Satisfies:** design Risks "Vendor API changes". **Marked `live`; skipped by default.**

**Files:** Create `tests/providers/calendar/test_live.py`, `scripts/record_calendar_fixtures.py`, `tests/providers/calendar/fixtures_README.md`.

- [ ] **Step 1:** `test_live_microsoft_sync` and `test_live_google_sync` (`@pytest.mark.live`) read credentials from environment variables named in the README, perform a real sign-in-free sync using a refresh token, and assert the response *shapes* the recorded fixtures use still parse. **Step 2:** the script re-records responses with identities, titles and tokens replaced, writing to `recordings/`. **Step 3:** a non-live test `test_recordings_hold_no_real_data` scans every recording for `@` addresses outside `example.com`, JWT-shaped strings and long random tokens → must pass now. **Step 4:** `uv run pytest -m "not live and not hardware"` is the default and passes; `pnpm check`; commit `test(providers): live calendar tests and fixture recorder`.

---

## Group 5 — Accounts service, sync, merge

### Task 14: Merger — dedupe keys and series

**Satisfies:** calendar-sync *The same meeting seen twice appears once*; design D6.

**Files:** Create `src/scribe/providers/_common/merge_keys.py`, `tests/providers/_common/test_merge_keys.py` (ruling R28: core must not import providers).

**Interfaces:** Produces `dedupe_key(ical_uid: str | None, join_url: str | None, account_id: str, event_id: str) -> str` (same rule as Task 9, which now calls this function — move the inline expression there into this module and import it) and `series_key(ical_uid: str | None, series_id: str | None) -> str | None`.

- [ ] **Step 1: Failing table tests**: same iCalUID → same key; no iCalUID but same join URL differing only in query → same key; neither → distinct per account/event so never merged; series key equal across accounts for the same iCalUID. **Step 2–4**; also edit Task 9's base to import it and rerun the contract suite. **Step 5:** `pnpm check`; commit `refactor(core): dedupe keys in one place`.

### Task 15: UrlOpener and BrowserOpener ports with Windows and Linux implementations

**Satisfies:** calendar-accounts *Sign-in uses the system browser* (Windows and Linux scenarios), meeting-reminders *Reminders offer ... Join & record* (Windows, Linux, *URL cannot be opened*), calendar-accounts *Setup help is one click away*.

**Files:** Modify `src/scribe/core/ports.py`; create `src/scribe/system/urlopen.py`, `tests/system/test_urlopen.py`, `tests/fakes/openers.py`.

**Interfaces:** Produces `class UrlOpener(Protocol): def open(self, url: str) -> None` (raises `OSError`; refuses anything but `https://` with `ValueError`); `SystemUrlOpener(platform=sys.platform, run=subprocess.run, startfile=getattr(os,"startfile",None), env=os.environ)` mirroring `SystemFolderOpener` (Windows `os.startfile(url)`; Linux `xdg-open <url>` list args, `check=True`, timeout 10, `stdin=DEVNULL`, desktop env); `FakeUrlOpener` recording URLs and optionally raising. `BrowserOpener` is the same Protocol (sign-in uses `UrlOpener`; no second port).

- [ ] **Step 1: Failing tests** (injected runners): Windows calls `startfile` with the URL and no shell; Linux passes `["xdg-open", url]`; `http://` and `file:` URLs raise `ValueError` and run nothing; `xdg-open` missing/failing → `OSError`; a URL with spaces or `;` stays a single argument. **Step 2–4**; **Step 5:** `pnpm check`; commit `feat(system): open https URLs in the default browser`.

### Task 16: AccountSecrets over the vault and CalendarAccountService — sign-in

**Satisfies:** calendar-accounts *Accounts are connected per vendor*, *Each account uses the user's own app registration*, *Sign-in uses the system browser and a loopback address*, *Sign-in and token failures are shown as clear states*, *Accounts are listed with their state*; design D4.

**Files:** Create `src/scribe/core/calendar_accounts.py`, `src/scribe/core/calendar_states.py`, `src/scribe/secrets/account_secrets.py`, `tests/core/test_calendar_accounts_signin.py`, `tests/secrets/test_account_secrets.py`.

**Interfaces:**
- Produces `VaultAccountSecrets(vault: Vault)` implementing `AccountSecrets` with the three vault names from Global Constraints and `remove_all(account_id: str) -> None`.
- Produces `calendar_states.py`: `state_for(problem: VendorProblem) -> AccountState` and `STATE_TEXT: Mapping[AccountState, str]` fixed texts (admin text names `Calendars.Read`, `User.Read` and `offline_access`; reconnect text mentions revoked access or Testing mode and 7 days; blocked text mentions Conditional Access).
- Produces `CalendarAccountService(registry: ProviderRegistry, store: CalendarStore, secrets: VaultAccountSecrets, vault: Vault, opener: UrlOpener, make_provider: Callable[[VendorDeclaration], CalendarProvider], notifier: ChangeNotifier, clock: Callable[[], datetime])` with `begin_sign_in(vendor_id: str, values: Mapping[str, str]) -> SignInSession(id: str, url: str, opened: bool)` (raises `UnknownVendor`, `MissingFields`), `sign_in_status(session_id: str) -> SignInStatus(state: Literal["waiting","done","failed","cancelled"], account: AccountRecord | None, failure: AccountState | None, code: str | None)`, `cancel_sign_in(session_id: str) -> None`. Also `ChangeNotifier` Protocol in `core/ports.py`: `notify(area: Literal["accounts","agenda","rules","reminders"]) -> None`; a `NullNotifier`.
- Flow: validate values (`registration_for`); start `LoopbackListener`; build the URL via the provider; `opener.open(url)` (failure sets `opened=False`, session continues); a worker thread waits, exchanges the code, calls `complete_sign_in`, writes tokens (and the Google client secret) to the vault **before** the account row is added; on a vault failure nothing is kept (rows and secrets rolled back); an existing account (same vendor and address) → tokens replaced, state `working`; `notifier.notify("accounts")` and a sync trigger callback `on_connected(account_id)` (constructor arg `trigger_sync: Callable[[str | None], None]`) fire after success. Failures map through `state_for`; `denied` → `cancelled`; `timeout` → `failed` with code `sign_in_timeout`.

- [ ] **Step 1: Failing tests** with the fake provider/opener: success creates an account (state `working`) and vault entries named `calendar/<id>/...`; the client ID is on the row and never in the vault; a Google-style `client_secret` is only in the vault and returned masked by the status API helper `masked_registration(account_id)`; two accounts of one vendor; same address again → one account, state cleared; missing required value → `MissingFields`, listener never started; wrong state in the callback ignored; user denies → `cancelled`, no account; `ProviderProblem(admin_consent_required)` → failure state `adminApprovalNeeded` with the permissions text; Conditional Access; `access_revoked` → `needsReconnect`; unreachable → `unreachable` keeping tokens; opener raising `OSError` → `opened=False` and the URL still returned; vault `save` raising `StoreLocked` → no account row and no leftover vault entries (assert `vault.read` of all three names is `None`); logs hold no vendor error text.
- [ ] **Step 2–4**; **Step 5:** `pnpm check`; commit `feat(core): calendar account sign-in`.

### Task 17: CalendarAccountService — reconnect, remove, calendars, watch

**Satisfies:** calendar-accounts *An account can be reconnected*, *An account can be removed*, *The user chooses which calendars are watched*; Review Focus 3.

**Files:** Modify `src/scribe/core/calendar_accounts.py`; create `tests/core/test_calendar_accounts_manage.py`.

**Interfaces:** Adds `reconnect(account_id: str) -> SignInSession` (completes only when the signed-in address equals the account's; otherwise status `failed` with code `different_account` and nothing changed; keeps watched calendars, rules, meetings), `remove(account_id: str) -> None` (order: `set_removing`, delete the three vault entries, `delete_account`; a failure leaves the account listed and `removing` so calling again finishes; emits `accounts` and `agenda` notifications; raises `DataBeingReplaced` during paused), `finish_removals() -> None` (called at startup), `remove_all() -> None` (delete-all path), `accounts() -> list[AccountView]`, `calendars(account_id: str) -> list[WatchedCalendar]` (refreshes from the vendor first; a `VendorUnreachable` returns the stored list and sets a flag on the view), `watch(account_id: str, calendar_ids: Collection[str]) -> None` (store, notify, `trigger_sync(account_id)`), plus `paused()` context manager joining the documented lock order in `core/providers.py`'s docstring (extend that docstring in this task).

- [ ] **Step 1: Failing tests**: reconnect same address → `working` and `trigger_sync` called with the account id; different address → failed `different_account`, tokens and rows untouched; remove deletes vault entries and meetings only that account supplied, keeps a shared one, notifies `accounts` and `agenda`; vault delete failing → account still listed with `removing=True`, second `remove` finishes; a restart (`finish_removals`) finishes a half-removed account; **removal while a sync holds the account** → the sync's later `store.apply_events` finds no account and writes nothing, and no vault entry reappears (Review Focus 3; use a `threading.Event` in the fake provider); watching another calendar triggers a sync; unwatching removes only meetings no other watched calendar supplies; `calendars()` unreachable keeps previous choices; a calendar deleted at the vendor is dropped and the account view reports it; wipe path `remove_all` leaves no `calendar/*` vault names.
- [ ] **Step 2–4**; **Step 5:** `pnpm check`; commit `feat(core): reconnect, remove and choose calendars`.

### Task 18: CalendarSyncService

**Satisfies:** calendar-sync *The agenda covers the next 14 days*, *Sync is incremental*, *Failures of one account do not stop the others*, *Declined and all-day events are left out*, *Cancelled and moved events update within one sync*, *The agenda never exposes sensitive data in logs or events*; Review Focus 1, 3, 4.

**Files:** Create `src/scribe/core/calendar_sync.py`, `tests/core/test_calendar_sync.py`.

**Interfaces:** Produces `CalendarSyncService(store: CalendarStore, accounts: CalendarAccountService, registry: ProviderRegistry, make_provider, notifier: ChangeNotifier, clock)` with `sync_all(cancelled: threading.Event | None = None) -> SyncReport(accounts_synced: int, accounts_failed: int, changed: bool)` and `sync_account(account_id: str, cancelled: threading.Event | None = None) -> bool` (True when something changed). Per calendar: window `[now - 0, now + 14 days]` widened to include meetings still in progress; call `provider.sync`; on `full=True` use `apply_events(..., replace_all=True)`, otherwise incremental; save position and `synced_through`; set `last_sync_at`; a `CredentialsRejected` maps to `needsReconnect`/`adminApprovalNeeded`/`blocked` via `state_for` (the provider exception carries the `VendorProblem` as attribute `problem`), `VendorUnreachable` → `unreachable` (tokens and meetings kept), `VendorFailed` → the account stays `working` and is retried by the schedule; a failed account never stops the next; accounts in a non-`working` failure state needing user action are skipped until reconnect (state `needsReconnect`, `adminApprovalNeeded`, `blocked`); meetings ended more than 7 days ago pruned after each run; `notifier.notify("agenda")` only when `ChangeSummary` is non-empty; an account removed mid-sync (not found when writing) is skipped silently; logs hold counts only.

- [ ] **Step 1: Failing tests** (fake provider, fake clock): empty delta → no notify, agenda unchanged; one changed event → only that meeting updated; invalid position → full read and a meeting missing from it is removed; interrupted full read (provider raises midway) → old meetings and old position kept; one account revoked while another syncs → first `needsReconnect`, second synced; vendor outage → account stays and meetings kept, offline (`VendorUnreachable`) sets `unreachable`; cancelled event leaves the agenda and its pending reminder state is dropped (meeting row gone); moved event updates time and clears skip; declined in one account and accepted in another → meeting stays; DST meeting (Review Focus 4) stored as one instant; a meeting that ended 8 days ago is pruned, 6 days ago kept; log capture at INFO+ contains no titles or URLs (use titles like `SECRET-TITLE`); `cancelled` event set stops between calendars.
- [ ] **Step 2–4**; **Step 5:** `pnpm check`; commit `feat(core): calendar sync service`.

### Task 19: `calendar.sync` job kind, schedule and triggers

**Satisfies:** calendar-sync *Sync runs on a schedule and when the situation changes*; Review Focus 3.

**Files:** Create `src/scribe/jobs/kinds/calendar_sync.py`, `src/scribe/core/calendar_triggers.py`, `tests/jobs/test_calendar_sync_job.py`, `tests/core/test_calendar_triggers.py`; modify `src/scribe/jobs/kinds/__init__.py` (`builtin_job_kinds` gains `calendar_sync: CalendarSyncService | None = None`).

**Interfaces:** Produces `class CalendarSyncJob(JobKind)` with `settings = JobSettings(id="calendar.sync", name="Calendar sync", max_attempts=3, backoff_base_s=60, concurrency=1, timeout_s=120)`; `run(ctx)` reads optional `ctx.payload["account_id"]`, calls `sync_account` or `sync_all(ctx.cancelled)`, and raises `JobCannotSucceed` only when no account can be reached for a reason needing the user. Produces `SyncTrigger(runner: JobRunner, store: JobStore)` with `request(account_id: str | None = None) -> bool` (False when a `calendar.sync` job is already pending or running — checked through `JobStore`; otherwise `runner.submit("calendar.sync", payload)`), `ensure_schedule() -> None` (`runner.schedule_every("calendar.sync", "all", 5)`).

- [ ] **Step 1: Failing tests**: the job calls `sync_all` without a payload and `sync_account` with one; a second `request` while one is queued returns False and adds no job; `ensure_schedule` is idempotent and uses 5 minutes; `make_due`-style catch-up after a long gap runs once (existing runner behaviour, asserted not re-implemented); a cancelled job stops between calendars.
- [ ] **Step 2–4**; **Step 5:** `pnpm check`; commit `feat(jobs): calendar sync job and trigger`.

---

## Group 6 — Wake and network watchers

### Task 20: Ports, clock-gap fallback and debounce

**Satisfies:** calendar-sync *Sync runs on a schedule and when the situation changes* (*Wake cannot be detected*, *Sync already running*).

**Files:** Modify `src/scribe/core/ports.py`; create `src/scribe/core/system_events.py`, `tests/core/test_system_events.py`, `tests/fakes/watchers.py`.

**Interfaces:** Produces `class PowerWatcher(Protocol): start(on_event: Callable[[], None]) -> None; stop() -> None` and `NetworkWatcher` with the same shape; `FakePowerWatcher`/`FakeNetworkWatcher` with `fire()`; `class ClockGapDetector(on_wake: Callable[[], None], clock: Callable[[], datetime], tick_s: float = 30.0, gap_s: float = 60.0)` with `tick() -> None` (calls `on_wake` when `now - last_tick > tick_s + gap_s`; a clock moved backwards never fires) and `start()/stop()` on a daemon thread; `class SystemEvents(power: PowerWatcher, network: NetworkWatcher, detector: ClockGapDetector, debounce_s: float = 30.0, clock)` with `on_wake(callback)`, `on_network(callback)`, `start()`, `stop()`: every source fires its callback at most once per `debounce_s` window; a watcher whose `start` raises is logged at WARNING and ignored.

- [ ] **Step 1: Failing tests**: two `fire()` calls within 30 s → one callback, a third after 31 s → another; gap of 61 s+30 s tick → wake; a backwards clock jump → no wake; a watcher raising on `start` → app continues and the fallback still fires; `stop()` joins threads.
- [ ] **Step 2–4**; **Step 5:** `pnpm check`; commit `feat(core): wake and network event ports with fallback`.

### Task 21: Windows watchers

**Satisfies:** calendar-sync *Sync runs on a schedule...* (Wake on Windows, Network returns).

**Files:** Create `src/scribe/system/events/windows.py`, `src/scribe/system/events/__init__.py` (`default_watchers()` choosing by `sys.platform`), `tests/system/test_events_windows.py`.

**Interfaces:** `WindowsPowerWatcher(api: PowerApi = ctypes-backed)` using a message-only window and `WM_POWERBROADCAST` with `PBT_APMRESUMEAUTOMATIC` (0x12) and `PBT_APMRESUMESUSPEND` (0x7); `WindowsNetworkWatcher(api)` using `NotifyIpInterfaceChange`; both take a small `Protocol` over the ctypes calls so tests inject a fake backend.

- [ ] **Step 1: Failing tests** (fake backend, run on any OS): resume messages fire the callback, other power messages do not; interface-change callbacks fire once per burst; `stop()` unregisters; a backend that raises on `register` → `start()` raises `WatcherUnavailable` (handled in Task 20). **Step 2–4**; the real `ctypes` binding is guarded by `sys.platform == "win32"` and pyright-ignored where not installed (follow the `windows_toasts` precedent). **Step 5:** `pnpm check`; commit `feat(system): Windows wake and network watchers`.

### Task 22: Linux watchers

**Satisfies:** calendar-sync *Sync runs on a schedule...* (Wake on Linux, Network returns).

**Files:** Create `src/scribe/system/events/linux.py`, `tests/system/test_events_linux.py`.

**Interfaces:** `LinuxPowerWatcher(bus: DbusSignals)` listening for `org.freedesktop.login1.Manager.PrepareForSleep(false)`; `LinuxNetworkWatcher(bus)` listening for NetworkManager `StateChanged` to a connected state (≥ 60) and `org.freedesktop.network1` `PropertiesChanged` of `OperationalState` to `routable`/`online`; `DbusSignals` Protocol over `jeepney` (match rule + callback), faked in tests.

- [ ] **Step 1: Failing tests**: `PrepareForSleep(true)` ignored, `(false)` fires; NM state 20 (disconnected) ignored, 70 fires; networkd `degraded` ignored, `routable` fires; no system bus (connect raises) → `WatcherUnavailable`. **Step 2–4**; **Step 5:** `pnpm check`; commit `feat(system): Linux wake and network watchers`.

### Task 23: (hardware) Real wake and network checks

**Marked `hardware`; skipped by default.**

**Files:** Create `tests/system/test_events_hardware.py`, `docs/calendar-manual-test.md`.

- [ ] **Step 1:** hardware-marked tests start the real default watchers and wait up to 120 s for an event while the tester suspends/resumes or toggles the network; `docs/calendar-manual-test.md` lists the steps for Windows 11 and for GNOME and KDE with PipeWire. **Step 2:** `uv run pytest -q` shows them skipped; `pnpm check`; commit `test(system): manual wake and network checks`.

---

## Group 7 — Reminders

### Task 24: Four notification actions and the reminders category

**Satisfies:** notifications *Reminders are a category*, *Native notifications with actions* (modified: four).

**Files:** Modify `src/scribe/core/ports.py` (`MAX_NOTIFICATION_ACTIONS = 4`), `src/scribe/notifications/categories.py` (`NotificationCategory("reminders", "Reminders")`), `src/scribe/system/notifications/windows.py` and `linux.py` if they hard-code three (read first); tests under `tests/notifications/` and `tests/system/` updated: **only** assertions that encode "three".

- [ ] **Step 1: Failing tests**: a `Notification` with four actions is valid, five raises; `categories_view()` lists `reminders` on by default; turning it off suppresses a reminders notification but not an `updates` one; Windows sender builds four buttons; Linux sender passes four actions to the server when `actions` is supported and otherwise reports `actions=False` so the service uses the in-app notice with all four. **Step 2–4**; **Step 5:** `pnpm check`; commit `feat(notifications): reminders category and four actions`.

### Task 25: MeetingService and RuleService

**Satisfies:** meeting-reminders *A meeting can be marked for recording without recording*, *The user can set rules per series and per organiser*, *Auto-record only marks, and only on the user's own rule*.

**Files:** Create `src/scribe/core/meetings.py`, `src/scribe/core/rules.py`, `tests/core/test_meetings.py`, `tests/core/test_rules.py`.

**Interfaces:** `MeetingService(store: CalendarStore, notifier: ChangeNotifier, clock)`: `agenda(start: datetime, end: datetime) -> list[AgendaItem]` (`AgendaItem` = meeting + `rule: RuleAction | None` + account addresses), `mark(meeting_id: int, marked: bool) -> None` (by `"user"`), `skip(meeting_id: int, skipped: bool) -> None`; both notify `agenda`. `RuleService(store, meetings, notifier, clock)`: `list() -> list[RuleRecord]`, `create(scope: RuleScope, key: str, action: RuleAction) -> RuleRecord` (the only code path creating a rule; `auto_record` marks upcoming matching meetings `by="rule"`), `delete(rule_id: int) -> None` (clears only `marked_by == "rule"` marks of that rule's meetings), `effective(meeting: MeetingRecord) -> RuleAction | None` (series beats organiser), `apply_auto_record(meeting_ids: Collection[int]) -> None` (called by sync after merging: marks matching new meetings). A static test `test_no_recording_code_is_reachable` asserts no module under `scribe` imports an audio/capture package and that `MeetingService` has no `record`/`start_recording` attribute.

- [ ] **Step 1: Failing tests**: mark/clear; cancelled meeting (deleted by sync) takes its mark with it; series rule beats organiser rule; never-remind keeps the meeting in the agenda; auto-record marks existing and later-arriving occurrences with `by="rule"`; deleting the rule clears rule marks and keeps a user mark; rule matches the same series from two accounts once; creating a meeting reminder choice (`mark`) creates no rule; organiser matching ignores case. **Step 2–4**; wire `apply_auto_record` into `CalendarSyncService` (one call after `apply_events`) with a test. **Step 5:** `pnpm check`; commit `feat(core): meetings, marks and reminder rules`.

### Task 26: Reminder planner (pure) and lead-time setting

**Satisfies:** meeting-reminders *A reminder is shown before each meeting*, *A reminder is shown once per meeting*, *Meetings already started are reminded as in progress after wake*, *Overlapping meetings each get a reminder*; Review Focus 4.

**Files:** Create `src/scribe/core/reminder_plan.py`, `src/scribe/core/reminder_settings.py`, `tests/core/test_reminder_plan.py`, `tests/core/test_reminder_settings.py`.

**Interfaces:** `@dataclass(frozen=True) class Due: meeting_id: int; start: datetime; at: datetime; in_progress: bool`; `plan(now: datetime, meetings: Sequence[MeetingRecord], rules: Callable[[MeetingRecord], RuleAction | None], lead: timedelta) -> list[Due]` (pure; `at = start - lead`, or `snooze_until` for snoozed, or `now` for in-progress ones with `start <= now < start + 10 min` and `now < end`; excludes `skipped`, `never`, shown for this start, and meetings ended); `ReminderSettings(settings: SettingsStore, notifier)`: `lead_minutes() -> int` (default 2; an unreadable or out-of-range stored value → 2), `set_lead_minutes(value: int) -> None` (raises `InvalidLeadTime` outside 0–60 or non-int; notifies `reminders`).

- [ ] **Step 1: Failing tests**: table-driven with a fixed `now`: meeting at +2 min and lead 2 → due now; lead 10 → earlier; started 4 min ago, never shown → in-progress due; started 25 min ago → none; already `shown` for this start → none; moved (new start, state reset) → due again; two meetings same start and an overlapping pair → two `Due`s; `never` rule → none, `always`/none rule → due; a snoozed meeting due at `snooze_until`; DST: a meeting at 01:30 local on the day clocks change is due at the correct UTC instant; settings: `-1`, `61`, `2.5`, `"3"` refused, previous value kept; default 2.
- [ ] **Step 2–4**; **Step 5:** `pnpm check`; commit `feat(core): reminder planner and lead time`.

### Task 27: ReminderScheduler and sending

**Satisfies:** meeting-reminders *A reminder is shown once per meeting*, *Reminders carry only what the user needs*, *Meetings already started ... after wake*; Review Focus 5.

**Files:** Create `src/scribe/core/reminders.py`, `tests/core/test_reminders_scheduler.py`.

**Interfaces:** `ReminderScheduler(store: CalendarStore, rules: RuleService, settings: ReminderSettings, notifications: NotificationService, clock, wait: Callable[[float, threading.Event], bool] = default_wait)` with `start()`, `stop()`, `poke()` (re-plan now: called on agenda/settings change, wake, start), `run_once() -> int` (plans, then for each `Due`: `store.claim_reminder` **first**, then `notifications.notify("reminders", title, body, actions)`; returns count shown). Notification id `reminder:<meeting_id>:<start_epoch>`; actions from design D7 (`join-record` only when `join_url` is set); title = meeting title sanitised to plain text (control characters and newlines → space, collapsed, truncated to 80 chars with `…`, empty → `Meeting`); body = local start time (`in progress` prefix when applicable); no URL in title, body or action ids.

- [ ] **Step 1: Failing tests** (fake clock, fake `NotificationService` sender): reminder shown once, and not again after `run_once` twice or after building a new scheduler over the same store (restart); claim happens before send (a sender that raises leaves the meeting `shown` — documented trade-off asserted); refused native notification → in-app notice (existing service behaviour, asserted through the scheduler); title `"\n‮" + "x"*500`, empty title, and `<b>x</b>` → bounded plain text; two meetings at one start → two notifications with different ids; reminders category off → none shown and **no claim** (so turning it back on within the window still reminds); wake after 4 minutes → in-progress reminder; `poke` wakes a sleeping thread (fake `wait`).
- [ ] **Step 2–4**; **Step 5:** `pnpm check`; commit `feat(core): reminder scheduler`.

### Task 28: ReminderActions

**Satisfies:** meeting-reminders *Reminders offer Record, Join & record, Snooze and Skip*, notifications *Action buttons run their action* (once; stale after restart).

**Files:** Create `src/scribe/core/reminder_actions.py`, `tests/core/test_reminder_actions.py`.

**Interfaces:** `ReminderActions(meetings: MeetingService, store: CalendarStore, opener: UrlOpener, notifications: NotificationService, clock, notifier)`; `register(notification_id: str, meeting_id: int) -> None` registers the four handlers on `NotificationService.register_action` (ids `record`, `join-record`, `snooze`, `skip`, scoped by notification id as the service does); handlers: `record` → `meetings.mark(id, True)`; `join-record` → mark then `opener.open(meeting.join_url)`, and if it raises, the meeting stays marked and an in-app notice "The link did not open" with the address shown for copying is raised through `NotificationService` (URL only in the in-app notice body, never in a native notification); `snooze` → `store.snooze(id, min(now + 1 min, start))`, then `scheduler.poke()`; `skip` → `set_skipped(id, True)`.

- [ ] **Step 1: Failing tests**: Record marks and records nothing (`FakeUrlOpener.opened == []`); Join & record on Windows and on Linux use the same handler with the platform opener fakes from Task 15 and both mark and open; opener `OSError` → still marked and a notice with the link; no join URL → no `join-record` action registered; Snooze with 10 min left → due again ~1 min later, with 30 s left → at start; Skip → no further reminder (`plan` empty); same action twice → once; action on a notification from before a core restart → nothing runs (service already guarantees; assert here); a never-created rule after Record (`list_rules() == []`). **Step 2–4**; **Step 5:** `pnpm check`; commit `feat(core): reminder actions`.

### Task 29: Notification body opens the agenda

**Satisfies:** notifications *A notification can name the page it opens*.

**Files:** Modify `src/scribe/core/reminders.py` (pass `page="/agenda"` through `NotificationService.notify`'s existing page support — read how `UPDATES_PAGE` is passed in `server/services.py` first), test in `tests/core/test_reminders_scheduler.py`.

- [ ] **Step 1: Failing test**: a body click on a reminder emits `SHOW {"page": "/agenda"}` through the shell-link fake and the notification carries no meeting detail in the page. **Step 2–4**; **Step 5:** `pnpm check`; commit `feat(core): reminders open the agenda`.

### Task 30: (hardware) Four-button reminders on real desktops

**Marked `hardware`; skipped by default.**

- [ ] **Step 1:** extend `docs/notifications-manual-test.md` with a reminder test on Windows 11, GNOME and KDE (four buttons, Skip works, body click opens `/agenda`) and add a `hardware` test that sends one four-action reminder through `default_sender()`. **Step 2:** default run shows it skipped; `pnpm check`; commit `docs: manual test for reminder notifications`.

---

## Group 8 — API, events, wiring

### Task 31: Events, notifier and event models

**Satisfies:** core-events *Calendar events prompt refetching*.

**Files:** Modify `src/scribe/events/models.py`, `src/scribe/server/services.py`; create `tests/events/test_calendar_events.py`.

**Interfaces:** Adds `CalendarAccountsChanged` (`type: "calendar.accounts.changed"`), `CalendarAgendaChanged` (`"calendar.agenda.changed"`), `CalendarRulesChanged` (`"calendar.rules.changed"`); `SettingsChanged.area` gains `"reminders"`; all added to the `CoreEvent` union. `BusNotifier(bus: EventBus)` implements `ChangeNotifier`: `accounts` → accounts event; `agenda` → agenda event; `rules` → rules event; `reminders` → `SettingsChanged(area="reminders")`.

- [ ] **Step 1: Failing tests**: each `notify` area publishes exactly one event with only the `type` field (no ids, no text); `EventEnvelope.model_validate` accepts them; a sync with no change publishes nothing (integration with Task 18's service and a real bus). **Step 2–4**; run `pnpm gen:api`. **Step 5:** `pnpm check`; commit `feat(events): calendar events`.

### Task 32: Account routes and the setup-guide route

**Satisfies:** calendar-accounts (all, API side), *Setup help is one click away*.

**Files:** Create `src/scribe/server/routes/calendar.py`, `src/scribe/core/calendar_links.py` (`SETUP_GUIDE_URL`), `tests/server/test_calendar_routes.py`; modify `src/scribe/server/app.py` (include router), `src/scribe/server/errors.py` (codes).

**Interfaces:** Routes (thin over `scribe.core`): `GET /calendar/vendors`; `GET /calendar/accounts`; `POST /calendar/sign-ins` body `{vendor_id: str, values: dict[str,str]}` → `{id, url, opened}`; `GET /calendar/sign-ins/{id}`; `DELETE /calendar/sign-ins/{id}`; `POST /calendar/accounts/{id}/reconnect`; `DELETE /calendar/accounts/{id}`; `GET`/`PUT /calendar/accounts/{id}/calendars`; `POST /calendar/setup-guide/open` (no body; the core constant `SETUP_GUIDE_URL`; `open_failed` when the opener raises). Error codes: `missing_registration` (with `missing`), `admin_approval_needed`, `blocked_by_policy`, `reconnect_needed`, `different_account`, `sign_in_cancelled`, `sign_in_timeout`, `open_failed`, `unknown_vendor`. Responses never contain tokens, client secrets (returned as masked `client_secret: "••••1234"` or `null`), or vendor text.

- [ ] **Step 1: Failing tests** with the app factory in `tests/server/conftest.py` and fakes: each route's success and error; `Authorization: Bearer` required (401 without); response bodies scanned for `SECRET` tokens fed through the fake; setup-guide route opens exactly `SETUP_GUIDE_URL` with the fake opener and answers `open_failed` on `OSError`; body for that route is ignored/refused if it carries a url.
- [ ] **Step 2–4**; `pnpm gen:api`. **Step 5:** `pnpm check`; commit `feat(server): calendar account routes`.

### Task 33: Agenda, meeting, rule and reminder-settings routes

**Satisfies:** meeting-reminders *The agenda screen shows today and the next days*, *A meeting can be marked*, *rules*, *lead time*.

**Files:** Modify `src/scribe/server/routes/calendar.py`; create `tests/server/test_agenda_routes.py`.

**Interfaces:** `GET /calendar/agenda?from=&to=` (ISO datetimes with offset; default today to +14 days; `to - from` ≤ 31 days else 422) → items with `id, title, start, end, platform, join_available: bool` (never the URL), `account_addresses`, `marked_for_recording`, `skipped`, `rule`; `PUT /calendar/meetings/{id}/mark` and `/skip` (`{value: bool}`); `POST /calendar/meetings/{id}/join` (opens the stored join URL through the `UrlOpener`; `open_failed` otherwise; the URL is not in any response); `GET`/`POST /calendar/rules`, `DELETE /calendar/rules/{id}`; `GET`/`PUT /settings/reminders` (`{lead_minutes: int}`, 422 outside 0–60).

- [ ] **Step 1: Failing tests**: agenda ordering and range; invalid range → 422; mark/skip/join; join with no URL → 404 `no_join_url`; rules CRUD and the explicit-only auto-record creation (a `POST /calendar/meetings/{id}/mark` leaves `GET /calendar/rules` empty); lead time limits; OpenAPI contains none of the words `token` or `join_url` in response schemas (`test_no_sensitive_fields`). **Step 2–4**; `pnpm gen:api`. **Step 5:** `pnpm check`; commit `feat(server): agenda, meetings, rules and reminder settings`.

### Task 34: Wiring and an end-to-end test with fakes

**Satisfies:** all of calendar-sync and meeting-reminders end to end; proposal "builds on background-jobs, core-events and notifications".

**Files:** Modify `src/scribe/server/services.py` (build `CalendarStore`, `VaultAccountSecrets`, `CalendarAccountService`, `CalendarSyncService`, `SyncTrigger`, `ReminderScheduler`, `ReminderActions`, `SystemEvents`; register `MICROSOFT` and `GOOGLE` in `BUILTIN_VENDORS`; add `calendar_sync` to `builtin_job_kinds`; start/stop with the app; run `finish_removals` at startup; include the calendar services in the delete-all/restore pause order), `src/scribe/providers/__init__.py`; create `tests/server/test_calendar_e2e.py`.

- [ ] **Step 1: Failing e2e** (all fakes: provider, opener, sender, watchers, clock): connect two accounts through the routes (sign-in session `done` after the fake loopback result), both supplying the same meeting → agenda lists one; run `sync_all` → reminder shown once at the lead time; `join-record` marks and opens the URL; `PrepareForSleep`-style fake wake with a meeting 4 minutes in → "in progress"; remove one account → shared meeting stays; delete-all data leaves no `calendar/*` vault names; no network (`tests/server/test_no_network.py` passes unchanged). **Step 2–4**; `pnpm gen:api` shows no diff. **Step 5:** `pnpm check`; commit `feat(server): wire calendar services into the app`.

---

## Group 9 — UI

### Task 35: Theme recipes, snippets and links constant

**Satisfies:** design D9 (tokens, snippets), calendar-accounts *Setup help is one click away*.

**Files:** Modify `ui/src/theme/system.ts`; create `ui/src/calendar/links.ts`, `ui/src/calendar/links.test.ts`; add snippets with `pnpm dlx @chakra-ui/cli snippet add switch empty-state native-select --outdir src/components/ui` (from `ui/`; skip any the CLI lacks and note it).

**Interfaces:** `export const SETUP_GUIDE_URL = 'https://github.com/srprasanna/meet-scribe/blob/main/docs/calendar-setup.md'`; recipes `platformBadge` (variants `teams meet zoom webex other none`) and `stateAlert` (variants per `AccountState`) using semantic tokens only.

- [ ] **Step 1: Failing tests**: `links.test.ts` asserts the exact constant, that it parses as `https:` on `github.com`, and reads `src/scribe/core/calendar_links.py` (the core constant, added in Task 32 — create that module there if not yet separate) to assert the two strings are equal; a theme test renders a `Badge` with each `platformBadge` variant in light and dark via `renderWithProviders` without errors. **Step 2–4**; **Step 5:** `pnpm check`; commit `feat(ui): calendar theme recipes and setup link constant`.

### Task 36: Queries, mutations, store and event invalidation

**Satisfies:** core-events *Calendar events prompt refetching*; design D9 query keys.

**Files:** Create `ui/src/calendar/queries.ts`, `ui/src/calendar/store.ts`, `ui/src/calendar/queries.test.tsx`; modify `ui/src/events/invalidation.ts` and its test.

**Interfaces:** Hooks exactly as design D9: `useVendors` `['calendar','vendors']`; `useAccounts` `['calendar','accounts']`; `useAccountCalendars(id)` `['calendar','accounts',id,'calendars']`; `useAgenda(range)` `['calendar','agenda',range]`; `useRules` `['calendar','rules']`; `useReminderSettings` `['settings','reminders']`; `useSignInStatus(sessionId)` `['calendar','sign-ins',sessionId]` (refetch every 1000 ms while `waiting`); mutations `useStartSignIn`, `useCancelSignIn`, `useReconnect`, `useRemoveAccount`, `useWatchCalendars`, `useMarkMeeting`, `useSkipMeeting`, `useJoinMeeting`, `useCreateRule`, `useDeleteRule`, `useSaveReminderSettings`, `useOpenSetupGuide`, each invalidating the keys listed in D9 on success and unwrapping with `orThrow`. `useSignInStore` (zustand): `{ sessionId: string | null; open(id): void; close(): void }` and nothing sensitive. `keysFor` maps `calendar.accounts.changed` → `[['calendar','accounts']]`, `calendar.agenda.changed` → `[['calendar','agenda']]`, `calendar.rules.changed` → `[['calendar','rules'],['calendar','agenda']]`, `settings.changed` area `reminders` → `[['settings','reminders']]`.

- [ ] **Step 1: Failing tests** mocking `useCore`: each mutation invalidates exactly its keys (spy on `queryClient.invalidateQueries`); `CoreApiError.code` is surfaced; polling stops after `done`; `keysFor` table test for the four events; store holds only the id. **Step 2–4**; **Step 5:** `pnpm check`; commit `feat(ui): calendar queries, store and invalidation`.

### Task 37: Account settings and sign-in dialog

**Satisfies:** calendar-accounts *Accounts are connected per vendor*, *Each account uses the user's own app registration*, *Sign-in uses the system browser...*, *Sign-in and token failures are shown as clear states*, *Accounts are listed with their state*, *An account can be reconnected*, *An account can be removed*, *The user chooses which calendars are watched*, *Setup help is one click away*.

**Files:** Create `ui/src/calendar/AccountSettings.tsx`, `RegistrationForm.tsx`, `SignInDialog.tsx`, `AccountList.tsx`, `CalendarChoice.tsx`, `registration.ts` (zod), their `*.test.tsx`; modify `ui/src/pages/SettingsPage.tsx` to include the section.

**Interfaces:** `registrationSchema(vendor: Vendor): z.ZodType<Record<string,string>>` built from the vendor's declared registration fields (required ones non-empty; Microsoft client ID GUID-shaped; authority `common|organizations|consumers|<guid>|<domain>`). Components use Chakra only (`Stack`, `Card`, `Field`, `Input`, `NativeSelect`, `Checkbox`, `Dialog`, `Alert` via `stateAlert`, `Badge`, `Button`). The setup guide is a `Button` calling `useOpenSetupGuide`; on `open_failed` it shows `SETUP_GUIDE_URL` as selectable text. The redirect hint text "Add `http://127.0.0.1` as a Mobile and desktop redirect" appears beside the Microsoft client ID.

- [ ] **Step 1: Failing tests** with `renderWithProviders` and mocked `queries.ts`, by role/label: invalid/missing value shows its error and starts nothing; the dialog shows waiting, cancel, and the manual URL when `opened` is false; failure states render fixed texts (admin approval names the three permissions, Conditional Access, reconnect); two accounts listed with state and last sync; remove asks for confirmation (Chakra `Dialog`) then calls the mutation; calendar checkboxes default to primary and save; the guide button appears on the form and on the admin-approval and reconnect alerts and shows the address on `open_failed`; light and dark render; no raw `<button>`/`<input>` (lint). **Step 2–4**; **Step 5:** `pnpm check`; commit `feat(ui): calendar account settings`.

### Task 38: Agenda page

**Satisfies:** meeting-reminders *The agenda screen shows today and the next days*; Review Focus 4 and 5.

**Files:** Create `ui/src/calendar/AgendaPage.tsx`, `AgendaPage.test.tsx`, `agendaDays.ts`, `agendaDays.test.ts`; modify the router/`App.tsx` for `/agenda` and its navigation entry.

**Interfaces:** `groupByLocalDay(items: AgendaItem[], zone: string): { day: string; items: AgendaItem[] }[]` (uses `Intl.DateTimeFormat` with the given zone; days start at local midnight); zod `daySearchSchema` for `?day=YYYY-MM-DD` (invalid → today). Page shows time, title (rendered as text, bounded by CSS `lineClamp`), platform `Badge`, account address, recording mark text "Marked for recording (recording arrives in a later version)", rule badge, and actions Join, Mark/Unmark, Skip, Rule.

- [ ] **Step 1: Failing tests**: grouping across a DST change and with `Europe/London` vs `Asia/Kolkata` puts the same instant on the right day (Review Focus 4); empty state; no-accounts state with a connect button; reconnect banner while still listing meetings; Join disabled without a URL (`join_available`); a title with markup/newlines renders as plain text and a 500-char title is clamped (Review Focus 5); an agenda event (simulate invalidation by `queryClient.invalidateQueries`) shows new data without reload; invalid `?day=` falls back to today. **Step 2–4**; **Step 5:** `pnpm check`; commit `feat(ui): agenda page`.

### Task 39: Rules list and reminder settings

**Satisfies:** meeting-reminders *A reminder is shown before each meeting* (lead time), *The user can set rules...*, *Auto-record only marks, and only on the user's own rule*; notifications *Reminders are a category*.

**Files:** Create `ui/src/calendar/ReminderSettings.tsx`, `RulesList.tsx`, `RuleDialog.tsx`, `leadTime.ts` (zod `leadTimeSchema = z.coerce.number().int().min(0).max(60)`), tests; modify `ui/src/notifications/NotificationSettings.tsx` only if it needs to render the new category (it lists categories from the core, so likely not).

- [ ] **Step 1: Failing tests**: lead time `-1`, `61`, `2.5`, empty refused with a message and nothing sent; `10` saves; the reminders category switch appears with the others; the rule dialog offers always/never/auto-record, and auto-record is only reachable from a button whose label and text say it only marks the meeting for now; choosing Record on a reminder never creates a rule (agenda mark mutation test asserts `useCreateRule` not called); rules list shows what each matches and allows change/removal. **Step 2–4**; **Step 5:** `pnpm check`; commit `feat(ui): reminder settings and rules`.

### Task 40: Onboarding steps

**Satisfies:** onboarding *Calendar setup steps*.

**Files:** Modify `src/scribe/core/onboarding.py` (add steps `calendar-accounts`, `calendar-choose`, `reminder-lead-time` after the foundation steps; read how `update-checks` was added), `ui/src/onboarding/steps.tsx` (`STEP_NAMES` and components reusing Task 37/39 components), tests `tests/core/test_onboarding_calendar.py`, `ui/src/onboarding/steps.test.tsx`, `OnboardingFlow.test.tsx`.

- [ ] **Step 1: Failing tests**: core: an existing completed user sees the new steps as available without being forced (existing "later features can add steps" behaviour, asserted for these ids), a new user gets them in order; UI: connect then choose shows the primary calendar selected; skipping connect makes `calendar-choose` "not applicable" and neither is marked complete; a sign-in failure shows the state text, step not complete, skippable; lead time saves with the same limits. **Step 2–4**; **Step 5:** `pnpm check`; commit `feat(onboarding): calendar setup steps`.

---

## Group 10 — Documentation

### Task 41: `docs/calendar-setup.md`

**Satisfies:** calendar-accounts *Setup help is one click away*, *Sign-in and token failures are shown as clear states*; design D11.

**Files:** Create `docs/calendar-setup.md`, `tests/test_calendar_docs.py`.

**Content (sections, in order):** What leaves the machine (same words as the proposal) · Microsoft: register an app in Microsoft Entra, platform "Mobile and desktop applications", redirect `http://127.0.0.1`, delegated permissions `Calendars.Read` `User.Read` `offline_access`, where to copy the client ID and tenant, authority choices · **Admin consent needed** (AADSTS65001/90094): what it means, a ready-to-send note to an administrator naming the app, the three read-only delegated permissions, and how an administrator grants tenant-wide consent · **Blocked by Conditional Access** (AADSTS53003) · Google: Cloud project, enable Google Calendar API, OAuth consent screen, "Desktop app" client, scopes `calendar.readonly` `openid` `email`, where to copy client ID and secret · **Testing vs In production** (Testing ends refresh tokens after 7 days and limits sign-in to listed test users; set "In production"; an unverified app shows a warning screen for the user's own account) · Reconnecting an account.

- [ ] **Step 1: Failing test** `test_calendar_docs.py`: the file exists; contains each heading above; mentions every permission and error code string from `calendar_states.STATE_TEXT` (the doc and the app's fixed texts agree); the only URL to this file in the repo is `SETUP_GUIDE_URL`. **Step 2:** FAIL. **Step 3:** write the guide; follow it once from scratch for each vendor on a throwaway registration and fix any unclear step (record the run in the PR description). **Step 4:** PASS. **Step 5:** `pnpm check`; commit `docs: calendar setup guide`.

---

## Final verification (not a task group)

- [ ] `pnpm check` and `uv run alembic check` pass; `pnpm gen:api` leaves no diff.
- [ ] `uv run pytest -m "not live and not hardware"` passes with no network (`tests/server/test_no_network.py`).
- [ ] Walk `openspec/changes/add-calendar-and-reminders/tasks.md` and tick each item against the tasks above; run `openspec validate add-calendar-and-reminders --strict`.
- [ ] Use `superpowers:verification-before-completion`; attach the evidence to the PR; then `openspec archive add-calendar-and-reminders`.
