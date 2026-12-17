# Platform services (background jobs, core events, notifications) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add durable background jobs, an authenticated core-to-UI event stream and native notifications with an in-app fallback, and prove them by moving the update check, the "update ready" notice and the Updates page onto them.

**Architecture:** A `JobKind` base class (template method) plus a thread-based `JobRunner` over two new SQLite tables; an in-process `EventBus` served as fetch-based SSE and consumed in the UI only to invalidate TanStack Query keys; a `NotificationSender` port with a platform base class and Windows/Linux adapters behind a `NotificationService` that falls back to in-app notices. One new core-to-shell stdout line, `SHOW`, brings the window forward.

**Tech Stack:** Python 3.15, FastAPI, SQLAlchemy 2.1, Alembic, `httpx2`, `windows-toasts` (Windows), `jeepney` (Linux); React 19, Chakra UI v3, TanStack Query v5, zustand, zod 4, `@hey-api/openapi-ts` (zod plugin); Rust (Tauri 2).

**Spec:** change id `add-platform-services`: `openspec/changes/add-platform-services/` (`proposal.md`, `design.md` decisions D1-D14, `tasks.md` 1.1-7.2, specs `background-jobs`, `core-events`, `notifications`, and deltas for `app-updates` and `app-shell`). Requirement names in `[brackets]` below are the spec's `### Requirement:` titles. Executors read the design and specs; this plan fixes names, signatures, order and tests.

## Global Constraints

- CLAUDE.md applies in full. Business logic only in Python; Rust only parses `SHOW` and shows/focuses the window.
- Every task ends with `pnpm check` passing (ruff, ruff format, pyright, pytest, `tsc -b`, oxlint, vitest, `cargo fmt --check`, `cargo clippy --all-targets -- -D warnings`, `cargo test`). CI also runs `pnpm gen:api && git diff --exit-code`; commit regenerated files in the task that changes the API.
- Schema: revision `0002` sets `PRAGMA user_version = 2`; batch mode; drafted with `--autogenerate` then reviewed; `alembic check` clean. Times are UTC ISO-8601 text. No secrets, transcript text or paths in `jobs.payload`, `jobs.last_error`, events or notices.
- Never log secrets, tokens, transcript text or audio paths at INFO or above. Job logs name kind, id, attempt only.
- New provider-style code: public methods of base classes are not overridden; SDKs (`windows-toasts`, `jeepney`) imported only in their adapter module.
- No test needs hardware, a desktop session or a network call. Real-OS checks are marked `@pytest.mark.hardware` and listed in the manual checklist (Task 17).
- UI: Chakra components and tokens only, no new `.css`, no inline `style`; queries in `ui/src/<feature>/queries.ts` use `useCore()` and `orThrow`; keys start with the resource; every mutation invalidates what it affects; events never write into stores or the cache; zustand only for UI state; tests use `renderWithProviders` and mock `ui/src/api/core.ts`/`queries.ts`.
- Event cadence: heartbeat every 15 s; UI treats 45 s without data as dead; per-subscriber queue size 64; reconnect backoff 1 s doubling to a 30 s cap.
- Job defaults: pause waits at most 30 s; finished jobs pruned after 30 days keeping the latest 100 per kind; update check every 24 h, max 3 attempts.
- Commits end with `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`. Work on branch `feat/platform-services`.

## Review Focus

Inputs the spec implies and no task list names; each has a test in the owning task.

1. A job inside `onboarding.changing()` or `UpdateService.record_result` when delete-all/restore pauses: no deadlock, no write into new data, job re-run afterwards without losing an attempt (Task 4).
2. A stored job whose kind this version no longer has, and a recurring schedule whose kind is gone: failed with a plain message, other jobs unaffected (Task 3).
3. The clock moving backwards or far forward: schedules neither stall nor burst (Task 3).
4. An SSE client that disconnects mid-stream, and a core shutting down with listeners attached: no leaked subscription, no hang (Task 6).
5. A notification action activated twice, for an unknown id, or after the Linux notification server restarted: runs once or not at all, banner fallback on the next send (Tasks 7, 9, 12).

## File Structure

Python (`src/scribe/`):
- `jobs/records.py` (pydantic `JobStatus`, `JobRecord`, `ScheduleRecord`; imported by storage), `jobs/base.py` (`JobSettings`, `JobContext`, `JobKind`, `JobCannotSucceed`), `jobs/registry.py` (`JobRegistry`), `jobs/runner.py` (`JobRunner`, `JobsBusy`), `jobs/kinds/__init__.py` (`BUILTIN_JOB_KINDS`), `jobs/kinds/prune.py`, `jobs/kinds/update_check.py`. `jobs/__init__.py` stays empty (no import cycle with storage).
- `storage/models/jobs.py` (`JobRow`, `ScheduleRow`), `storage/jobs.py` (`JobStore`), `storage/migrations/versions/0002_jobs.py`.
- `events/models.py` (`CoreEvent` union), `events/bus.py` (`EventBus`, `Subscription`).
- `notifications/categories.py`, `notifications/service.py` (`NotificationService`, `Notice`), `system/notifications/{__init__,base,windows,linux}.py`.
- `core/shell_link.py` (`LineWriter`, `ShellLink`), `core/ports.py` (notification port).
- `server/routes/{jobs,events,notifications}.py`; `server/services.py`, `server/app.py`, `server/run.py` wiring.
Tests: `tests/jobs/`, `tests/events/`, `tests/notifications/`, `tests/system/notifications/`, `tests/fakes/notifier.py`, extensions in `tests/storage`, `tests/server`, `tests/core`.
UI (`ui/src/`): `events/{stream,invalidation,useCoreEvents,store}.ts(x)`, `api/events.zod.ts` (generated), `notifications/{queries.ts,NoticeBanner.tsx,NotificationSettings.tsx}`, `updates/queries.ts`, edits in `updates/*`, `App.tsx`, `CoreGate.tsx`, `api/CoreQueryProvider.tsx`, `api/shell.ts`.
Rust: `src-tauri/src/show.rs`, edits in `core_process.rs`, `lib.rs`. Docs: `CLAUDE.md`, `docs/notifications-manual-test.md`.

---

### Task 1: Job store and migration 0002 (tasks 1.1-1.3)

Satisfies: [Jobs are stored and survive restarts], upgrade scenario.

**Files:**
- Create: `src/scribe/jobs/__init__.py` (empty), `src/scribe/jobs/records.py`, `src/scribe/storage/models/jobs.py`, `src/scribe/storage/jobs.py`, `src/scribe/storage/migrations/versions/0002_jobs.py`
- Modify: `src/scribe/storage/models/__init__.py` (export `JobRow`, `ScheduleRow`), `pyproject.toml` (`strict` adds `src/scribe/jobs`, `src/scribe/events`, `src/scribe/notifications`)
- Test: `tests/storage/test_jobs_store.py`, `tests/storage/test_jobs_migration.py`; update `tests/storage/test_alembic_open.py` and any storage test that hard-codes generation 1 against the real revisions folder (e.g. `test_released_database_opens_intact_and_stamped`, `test_an_adopted_database_is_not_touched_on_reopen`): they must assert `latest_generation()`/`generation_revision(latest_generation())`, not `1`.

**Interfaces:**
- Produces `records.py`: `JobStatus(StrEnum)`: `PENDING, RUNNING, SUCCEEDED, FAILED, CANCELLED` (values lower-case); `JobRecord(BaseModel, frozen)`: `id:int, kind:str, payload:dict[str,Any], status:JobStatus, run_at:datetime, attempts:int, last_error:str|None, schedule_id:int|None, created_at, started_at:datetime|None, finished_at:datetime|None, updated_at` (all aware UTC); `ScheduleRecord(BaseModel, frozen)`: `id:int, kind:str, key:str, every_minutes:int|None, daily_at:str|None` (`"HH:MM"`), `zone:str|None` (IANA name), `next_run_at:datetime, enabled:bool`.
- Produces `JobStore(db: Database)` in `storage/jobs.py`, every method raises `DataUnavailable` like `Database.get`:
  `add_job(kind:str, payload:Mapping[str,Any], run_at:datetime, now:datetime, schedule_id:int|None=None) -> JobRecord | None` (None when a job for `(schedule_id, run_at)` already exists: partial unique index);
  `get(job_id:int) -> JobRecord|None`; `list(kind:str|None=None, status:JobStatus|None=None, limit:int=100) -> list[JobRecord]` (newest first);
  `claim_due(now:datetime, limits:Mapping[str,int]) -> list[JobRecord]` (one transaction: pending with `run_at<=now`, oldest `run_at` first, per kind at most `limits[kind] - running_now`, kinds missing from `limits` are not claimed; sets `running`, `attempts+1`, `started_at`);
  `finish(job_id:int, status:JobStatus, error:str|None, now:datetime) -> JobRecord`; `requeue(job_id:int, run_at:datetime, error:str|None, now:datetime, count_attempt:bool) -> JobRecord` (`count_attempt=False` gives the attempt back);
  `recover_interrupted(now:datetime) -> int` (running -> pending, attempt given back); `cancel_pending(job_id:int, now:datetime) -> bool`; `fail_unknown_kinds(known:Collection[str], now:datetime) -> int`;
  `upsert_schedule(kind:str, key:str, now:datetime, *, every_minutes:int|None=None, daily_at:str|None=None, zone:str|None=None, next_run_at:datetime) -> ScheduleRecord`; `set_schedule_enabled(kind:str, key:str, enabled:bool) -> None`; `list_schedules() -> list[ScheduleRecord]`; `due_schedules(now:datetime) -> list[ScheduleRecord]`; `set_next_run(schedule_id:int, next_run_at:datetime) -> None`;
  `prune(now:datetime, keep_days:int=30, keep_per_kind:int=100) -> int` (deletes only finished jobs older than `keep_days` beyond the newest `keep_per_kind` per kind).
- Tables (design D1): `jobs(id INTEGER PK, kind, payload TEXT, status, run_at, attempts, last_error, schedule_id, created_at, started_at, finished_at, updated_at)` with index on `(status, run_at)` and unique `(schedule_id, run_at) WHERE schedule_id IS NOT NULL`; `job_schedules(id, kind, key, every_minutes, daily_at, zone, next_run_at, enabled)` unique `(kind, key)`. Columns are `Text`/`Integer`; convert to/from aware datetimes inside `JobStore`.

- [ ] **Step 1: Write failing storage tests** in `test_jobs_store.py` against a real `Database` in `tmp_path`: `test_add_and_get_round_trip`; `test_claim_due_respects_run_at_and_limits` (3 due of kind "a", limit 2 -> 2 claimed, a second call claims 0 until one `finish`es); `test_claim_skips_unknown_limit_kind`; `test_duplicate_scheduled_run_is_ignored` (same `(schedule_id, run_at)` twice -> second returns None); `test_recover_interrupted_gives_attempt_back` (attempts 1 -> pending, attempts 0); `test_requeue_count_attempt_flag`; `test_cancel_pending_only` (running job -> False); `test_prune_keeps_recent_and_newest_per_kind` (150 old finished jobs of one kind, `keep_per_kind=100` -> 50 deleted; a pending old job survives); `test_fail_unknown_kinds_sets_plain_message`.
- [ ] **Step 2:** `uv run pytest tests/storage/test_jobs_store.py -q` -> FAIL (import error).
- [ ] **Step 3:** Create records, models (`Mapped[...]`, `mapped_column`), then draft the revision: `uv run alembic -c alembic.ini revision --autogenerate -m jobs --rev-id 0002`; review by hand: batch mode not needed for pure `create_table`, but the partial unique index needs `sqlite_where`; add `op.execute("PRAGMA user_version = 2")`; `down_revision = "0001"`. Implement `JobStore` with short `db.session()` blocks (no ORM objects escape; convert with `model_validate(row, from_attributes=True)` after mapping times).
- [ ] **Step 4: Upgrade tests** in `test_jobs_migration.py`: parametrised over `RELEASES` fixtures (`v0.1.0`, `v0.1.1`, both generation 1): copy fixture, open with `Database` on the real revisions folder, assert `PRAGMA user_version == 2`, settings and files rows identical to before, `jobs` and `job_schedules` exist and are empty, pre-upgrade backup copy `scribe.pre-v1.db` exists (follow `test_released_database_opens_intact_and_stamped`'s helpers); `test_generation_one_backup_restores_and_upgrades` using `tests/storage/fixtures/<tag>/backup.zip` through the existing restore path (copy the assertions of `tests/storage/test_restore_compat.py`); `test_alembic_check_clean` running `alembic check` through `scribe.storage.migrator.make_config` if `test_migrations.py` already has such a test, extend it instead.
- [ ] **Step 5:** `uv run pytest tests/storage -q` -> all pass (fix the hard-coded generation-1 assertions listed above). Then `pnpm check`.
- [ ] **Step 6: Commit** `feat(storage): job and schedule tables, revision 0002`.

---

### Task 2: JobKind base class, registry, built-in prune kind (tasks 2.1, 2.5, 2.7)

Satisfies: [Failed jobs are retried with backoff], [New job kinds only add their work], [Job status is readable] (safe errors).

**Files:**
- Create: `src/scribe/jobs/base.py`, `src/scribe/jobs/registry.py`, `src/scribe/jobs/kinds/__init__.py`, `src/scribe/jobs/kinds/prune.py`, `tests/jobs/__init__.py`, `tests/jobs/fake_kind.py`
- Test: `tests/jobs/test_base.py`, `tests/jobs/test_contract.py`

**Interfaces:**
- Consumes: `JobStore`, `JobRecord` (Task 1); `CredentialsRejected`, `VendorUnreachable`, `VendorFailed`, `DataBeingReplaced` from `scribe.core.ports`.
- Produces in `base.py`:
  `@dataclass(frozen=True) JobSettings(id:str, name:str, max_attempts:int=3, backoff_base_s:float=60.0, backoff_cap_s:float=3600.0, concurrency:int=1, timeout_s:float|None=None, isolated:bool=False)`;
  `class JobCannotSucceed(Exception)` (message is safe to show);
  `@dataclass JobContext(job_id:int, payload:Mapping[str,Any], attempt:int, cancelled:threading.Event)`;
  `Outcome` dataclass: `kind: Literal["succeeded","retry","failed","cancelled","interrupted"]`, `error: str|None`;
  `class JobKind(abc.ABC)`: class attribute `settings: ClassVar[JobSettings]`; `@abstractmethod run(self, ctx:JobContext) -> None`; public, not overridden: `execute(self, ctx:JobContext) -> Outcome`, `retry_delay(self, attempt:int, jitter:Callable[[],float]=random.random) -> timedelta` (`min(cap, base*2**(attempt-1))` scaled by `0.5+jitter()/2`... jitter must never push above `cap`).
- `execute` mapping: normal return -> `succeeded` (or `cancelled` only if `ctx.cancelled` was set and `run` raised nothing is NOT cancelled: a kind that finishes keeps `succeeded`); `CredentialsRejected`/`JobCannotSucceed` -> `failed` with `str(error)`; `VendorUnreachable`/`VendorFailed` -> `retry` with `str(error)`; `DataBeingReplaced` -> `interrupted`; cancel requested and `run` raised `JobCancelled` (define in base, a kind raises it to stop early) -> `cancelled`; timeout (a `threading.Timer` sets `ctx.cancelled` after `timeout_s`; if the run then raises or returns with the timer fired) -> `retry` with `"The job took too long."`; anything else -> `retry` with `"The job failed unexpectedly."` and the traceback at DEBUG only. Whether `retry` becomes `failed` at `max_attempts` is the runner's job (Task 3) using `settings`.
- `JobRegistry(kinds:Iterable[JobKind])`: `get(kind_id:str) -> JobKind|None`, `ids() -> set[str]`, `limits() -> dict[str,int]`; raises `ValueError` on duplicate id, `max_attempts<1`, `concurrency<1`, or `isolated=True` (message "isolated jobs are not supported yet").
- `BUILTIN_JOB_KINDS: tuple[JobKind, ...]` in `jobs/kinds/__init__.py`; `PruneJobs` (`id="jobs.prune"`) calls `JobStore.prune`; its constructor takes the store and a clock.

- [ ] **Step 1: Write failing tests** `test_base.py`: `test_retry_delay_doubles_and_caps` (base 60, cap 300: attempt 1..5 with `jitter=lambda:1.0` -> 60,120,240,300,300 seconds); `test_credentials_rejected_fails_at_once`; `test_vendor_unreachable_retries_with_its_message`; `test_unknown_error_gets_generic_text_and_no_secret` (raise `RuntimeError("sk-secret")` -> `outcome.error == "The job failed unexpectedly."` and the secret not in `caplog` at INFO+); `test_data_being_replaced_is_interrupted`; `test_timeout_sets_cancelled_event`; `test_registry_rejects_isolated_duplicates_and_bad_limits`.
- [ ] **Step 2:** `uv run pytest tests/jobs -q` -> FAIL.
- [ ] **Step 3:** Implement `base.py`, `registry.py`, `kinds/prune.py`, `fake_kind.py` (`FakeKind` configurable to succeed, raise a given exception, or block on an event).
- [ ] **Step 4: Contract suite** `test_contract.py` parametrised over `BUILTIN_JOB_KINDS` plus `FakeKind`: `test_declares_valid_settings`, `test_can_run_twice_without_error` (idempotence: call `execute` twice with a fresh context against a fake store/clock; both outcomes `succeeded`), `test_stops_when_cancelled` (a kind that supports cancel returns promptly when `ctx.cancelled` is pre-set; skip for kinds with `run` instantaneous).
- [ ] **Step 5:** `uv run pytest tests/jobs -q` then `pnpm check` -> pass. Commit `feat(jobs): JobKind base class, registry, prune kind`.

---

### Task 3: JobRunner: scheduling, retries, concurrency, recovery, cancel (tasks 2.2, 2.3)

Satisfies: [One-off and recurring jobs], [Failed jobs are retried with backoff], [Jobs can be cancelled], [Concurrency is limited per kind], [Jobs stay off the request path], [Jobs are stored and survive restarts].

**Files:**
- Create: `src/scribe/jobs/runner.py`, `tests/jobs/test_runner.py`, `tests/jobs/clock.py` (`FakeClock` with `now()`/`advance(td)`)
- Modify: none

**Interfaces:**
- Consumes: `JobStore`, `JobRegistry`, `JobKind.execute`, `JobSettings` (Tasks 1-2).
- Produces `JobRunner(store:JobStore, registry:JobRegistry, clock:Callable[[],datetime]=utc_now, on_change:Callable[[JobRecord],None]=lambda r: None, executor:concurrent.futures.Executor|None=None, tick_s:float=1.0, pause_timeout_s:float=30.0)` with:
  `start() -> None` (recover interrupted, fail unknown kinds, re-register declared schedules, start scheduler thread; idempotent), `stop() -> None` (stop thread, request cancel of running, shutdown executor, wait <= 5 s);
  `tick() -> None` (one synchronous pass: materialise due schedules, claim due jobs, submit to executor; this is what the thread calls and what tests call);
  `submit(kind:str, payload:Mapping[str,Any]|None=None, run_at:datetime|None=None) -> JobRecord` (None = now; raises `UnknownJobKind`);
  `schedule_every(kind:str, key:str, minutes:int) -> None`; `schedule_daily(kind:str, key:str, at:time, zone:ZoneInfo) -> None`; `disable_schedule(kind:str, key:str) -> None`; `enable_schedule(kind:str, key:str) -> None` (all remember their declaration in memory so they can be re-applied after a data replacement);
  `cancel(job_id:int) -> JobRecord` raising `JobNotFound` or `JobFinished`;
  exceptions `UnknownJobKind`, `JobNotFound`, `JobFinished`.
- Behaviour (design D3): after `execute` -> `succeeded`: `store.finish`; `retry`: if `attempts >= max_attempts` -> `failed` else `requeue(now+retry_delay(attempts), count_attempt=True)`; `failed` -> `finish(FAILED)`; `cancelled` -> `finish(CANCELLED)`; `interrupted` -> `requeue(now, count_attempt=False)`. `on_change` is called with the record after every status write (claim, finish, requeue, cancel). Recurring: `next_run_at` advances to the next slot strictly after `now` (one run for any number of missed slots); `daily_at` uses the schedule's `zone` (DST-safe via `zoneinfo`); if `next_run_at` is more than one interval ahead of `now` (clock moved back) it is recomputed from `now`. A tick that hits `DataUnavailable` logs at DEBUG once and idles.

- [ ] **Step 1: Write failing tests** in `test_runner.py` using a synchronous executor (`concurrent.futures.Executor` subclass that runs inline) and `FakeClock`: `test_submit_runs_at_due_time_not_before`; `test_retry_with_backoff_then_failed_at_max_attempts` (kind raises `VendorUnreachable`, max 3: statuses pending/pending/failed, `run_at` gaps 60 s then 120 s with `jitter` fixed); `test_credentials_rejected_fails_after_one_attempt`; `test_concurrency_limit_per_kind` (limit 1, two due, the second claimed only after the first finishes, in `run_at` order); `test_recover_interrupted_on_start` (insert a `running` row, `start()` -> runs again, attempts not consumed); `test_every_n_minutes_next_slot` ; `test_daily_at_runs_once_a_day_in_zone` (DST day for `Europe/London`); `test_missed_slots_run_once` (advance 3 days, one job); `test_clock_moved_back_does_not_stall_schedule`; `test_cancel_pending_never_runs`; `test_cancel_running_sets_event_and_ends_cancelled`; `test_cancel_running_job_that_finishes_anyway_is_succeeded`; `test_cancel_finished_raises_job_finished`; `test_cancel_unknown_raises_job_not_found`; `test_unknown_kind_job_fails_without_blocking_others`; `test_on_change_called_for_each_status_write`; `test_jobs_run_off_the_calling_thread` (kind records `threading.current_thread()` with the real default executor, differs from the test thread).
- [ ] **Step 2:** `uv run pytest tests/jobs/test_runner.py -q` -> FAIL.
- [ ] **Step 3:** Implement `JobRunner`. Running contexts kept in `dict[int, JobContext]` under a lock; the real executor is `ThreadPoolExecutor(max_workers=sum(limits)+1)` created in `start()`.
- [ ] **Step 4:** `uv run pytest tests/jobs -q` and `pnpm check` -> pass. Commit `feat(jobs): runner with schedules, retries and cancellation`.

---

### Task 4: Pause during delete/restore, Services wiring, `/jobs` API (tasks 2.4, 2.6)

Satisfies: [Jobs do not run while data is deleted or restored], [Job status is readable], [Jobs can be cancelled].

**Files:**
- Modify: `src/scribe/jobs/runner.py` (add `paused`, `JobsBusy`), `src/scribe/server/services.py`, `src/scribe/server/run.py`, `src/scribe/server/app.py`, `src/scribe/core/providers.py` (docstring lock order), `src/scribe/core/onboarding.py` (docstring pointer if it states the order), `ui/src/api/schema.d.ts` (generated)
- Create: `src/scribe/server/routes/jobs.py`
- Test: `tests/jobs/test_pause.py`, `tests/server/test_jobs_routes.py`, extend `tests/server/test_data_actions.py` and `tests/server/test_restore.py`

**Interfaces:**
- Consumes: `JobRunner` (Task 3), `Services`, `delete_all`, `restore`.
- Produces: `JobRunner.paused() -> ContextManager[None]`: sets a paused flag (claims stop), sets `cancelled` on every running context, waits until none run or `pause_timeout_s` passes (then clears the flag and raises `JobsBusy("A background task is still running. Try again in a moment.")`); on exit clears the flag, re-applies every remembered schedule (the data may be new) and calls `recover_interrupted`. Jobs interrupted by the pause finish as `interrupted` (attempt given back).
- `Services` gains `jobs: JobRunner = field(init=False)` and `job_store`, built in `__post_init__` from `self.db`, `JobRegistry(BUILTIN_JOB_KINDS)`; `build_services` does not start it. `serve()` calls `services.jobs.start()` before `server.run` and `stop()` in `finally` (before `db.close()`).
- Lock order everywhere: `providers.paused`, `onboarding.paused`, `jobs.paused`, `files.paused`, `db.locked`. `delete_all` and `restore` catch `JobsBusy` and raise `DeleteRefused(str(e))` / `refused(str(e))` with nothing changed (no credential removal happens before `jobs.paused` is entered in delete-all: credentials are removed inside `providers.paused()` first today, so enter `onboarding.paused()` and `jobs.paused()` before removing credentials only if that keeps the existing "credentials removed first" order; otherwise check busy-ness with a pre-flight `services.jobs.running_count() == 0` wait via `JobRunner.quiesce(timeout)` and document the choice in the docstring).
- Routes (`router = APIRouter(responses=ERROR_RESPONSES)`): `GET /jobs` (query `kind`, `status`, `limit<=500`) -> `list[JobInfo]`; `GET /jobs/{job_id}` -> `JobInfo` (404 via the same error helper the provider routes use for an unknown vendor; read `server/errors.py`); `POST /jobs/{job_id}/cancel` -> `JobInfo` (404 unknown, 409 finished). `JobInfo(BaseModel)`: `id, kind, status:JobStatus, attempts, last_error:str|None, run_at, started_at, finished_at, schedule_id` (no payload).

- [ ] **Step 1: Write failing tests**: `test_pause.py`: `test_paused_requests_stop_and_returns_attempt` (blocking `FakeKind`; inside `paused()` the job is `pending` with `attempts==0` after the block); `test_paused_refuses_when_job_will_not_stop` (kind ignores cancel, `pause_timeout_s=0.2` -> `JobsBusy`, flag cleared, claims resume); `test_no_claims_while_paused`; `test_schedules_reapplied_after_pause` (delete the `job_schedules` rows inside the block as delete-all would; after exit `list_schedules()` is restored); **Review Focus 1:** `test_job_calling_onboarding_changing_during_pause_does_not_deadlock` (kind calls `services.onboarding.changing()` and `services.updates.record_result(...)`; start pause concurrently; within 5 s the pause completes, the job ends `pending` with attempt returned, and the settings table holds nothing written by the interrupted job). Server: `test_delete_all_refused_while_job_stuck` (409/refused message, data untouched), `test_delete_all_proceeds_after_job_stops`, `test_restore_resumes_jobs_on_restored_data`, and routes tests for list/get/cancel/404/409 with `client_with` plus a `FakeKind`-only registry via `replace(services, ...)` (rebuild `jobs`).
- [ ] **Step 2:** run -> FAIL.
- [ ] **Step 3:** Implement as above. Update the `ProviderService.paused` docstring with the new order.
- [ ] **Step 4:** `pnpm gen:api`; commit regenerated `ui/src/api/schema.d.ts`. `pnpm check` -> pass.
- [ ] **Step 5: Commit** `feat(jobs): pause for data operations, jobs API`.

---

### Task 5: EventBus and CoreEvent models (task 3.1)

Satisfies: [Events have typed payloads], [Events carry no sensitive data], [Slow listeners do not hold up the core].

**Files:**
- Create: `src/scribe/events/__init__.py` (empty), `src/scribe/events/models.py`, `src/scribe/events/bus.py`
- Test: `tests/events/__init__.py`, `tests/events/test_models.py`, `tests/events/test_bus.py`

**Interfaces:**
- Produces `models.py` (pydantic, each with `type: Literal[...]`): `JobChanged("job.changed"; job_id:int, kind:str, status:JobStatus)`, `SettingsChanged("settings.changed"; area:Literal["updates","notifications"])`, `UpdateChanged("update.changed")`, `NoticesChanged("notices.changed")`; `CoreEvent = Annotated[JobChanged | SettingsChanged | UpdateChanged | NoticesChanged, Field(discriminator="type")]`; `EventEnvelope(RootModel[CoreEvent])`.
- Produces `bus.py`: `EventBus(queue_size:int=64)`: `publish(event:CoreEvent) -> None` (any thread, never blocks, never raises); `subscribe(loop:asyncio.AbstractEventLoop) -> Subscription`; `close() -> None` (ends all subscriptions); `Subscription`: `async get(timeout:float) -> CoreEvent | None` (None on timeout), property `closed:bool`, `unsubscribe() -> None`. A full queue marks that subscription closed (dropped) and removes it.

- [ ] **Step 1: Failing tests**: `test_event_json_has_no_free_text_fields` (assert every field of every model is int, enum, Literal or a fixed string kind; job event JSON has exactly keys `type, job_id, kind, status`); `test_publish_from_thread_reaches_subscriber`; `test_slow_subscriber_is_dropped_and_others_unaffected` (65 events with no reads -> that subscription `closed`, a second reading subscription got all); `test_close_ends_get_with_none_and_closed_true`; `test_unsubscribe_removes_it` (publish after -> no growth); `test_unknown_type_fails_validation_for_envelope`.
- [ ] **Step 2:** run -> FAIL. **Step 3:** Implement (`loop.call_soon_threadsafe` to put into an `asyncio.Queue(maxsize=queue_size)`; handle `QueueFull` by closing). **Step 4:** `uv run pytest tests/events -q`, `pnpm check` -> pass. **Step 5: Commit** `feat(events): event bus and payload models`.

---

### Task 6: `/events` SSE route and first publishers (tasks 3.2, 3.3)

Satisfies: [The event stream is authenticated], [A dead connection is noticed and recovered] (server half), [First events], [Events carry no sensitive data].

**Files:**
- Create: `src/scribe/server/routes/events.py`
- Modify: `src/scribe/server/services.py` (`events: EventBus = field(default_factory=EventBus)`; `JobRunner(on_change=...)` publishes `JobChanged`), `src/scribe/server/app.py` (include router), `src/scribe/server/run.py` (`services.events.close()` on shutdown, before the server exits), `src/scribe/server/routes/updates.py` (publish `SettingsChanged("updates")` after `PUT /updates/settings`, `UpdateChanged` after `POST /updates/result`)
- Test: `tests/server/test_events_route.py`, `tests/server/test_events_publishers.py`; regenerate `ui/src/api/schema.d.ts`

**Interfaces:**
- Consumes: `EventBus`, `CoreEvent`, `EventEnvelope`.
- Produces `GET /events` (`operation_id="events"`): `StreamingResponse(media_type="text/event-stream")` of `event: <type>\ndata: <json>\n\n` per event and `: heartbeat\n\n` every `HEARTBEAT_S = 15.0` (module constant, tests monkeypatch to 0.05); headers `Cache-Control: no-cache`, `X-Accel-Buffering: no`. The generator unsubscribes in `finally` (client disconnect and server shutdown both end it). OpenAPI: the 200 response documents `EventEnvelope` so `components.schemas` contains `EventEnvelope`, `JobChanged`, `SettingsChanged`, `UpdateChanged`, `NoticesChanged`, plus `text/event-stream` as media type (use `responses`/`openapi_extra`; the test below decides the exact form).
- Authentication: the existing middleware covers it; no new code.

- [ ] **Step 1: Failing tests**: `test_events_requires_token` (no header -> 401, body has no event); `test_events_streams_published_events_then_ends_on_close` (publish `JobChanged`, call `services.events.close()`, read `client.stream("GET","/events")` text: contains `event: job.changed` and the JSON, no `error`); `test_heartbeat_is_sent_when_idle` (HEARTBEAT_S=0.05, read first chunk is `: heartbeat`); **Review Focus 4:** `test_disconnect_unsubscribes` (open stream, close it, `services.events` has zero subscriptions) and `test_shutdown_ends_stream` (open stream in a thread, `close()`, stream ends within 2 s); `test_openapi_documents_every_event` (schema keys above present); publishers: `test_job_status_change_publishes_job_changed` (submit a `FakeKind` job via runner `tick()`, capture bus events: pending->running->succeeded all with same `job_id`, never an error string), `test_saving_update_settings_publishes_settings_changed`, `test_posting_check_result_publishes_update_changed`.
- [ ] **Step 2:** run -> FAIL. **Step 3:** Implement. **Step 4:** `pnpm gen:api`, commit `schema.d.ts`; `pnpm check`. **Step 5: Commit** `feat(events): authenticated SSE stream and first events`.

---

### Task 7: UI event client, validation and invalidation (tasks 3.4, 3.5)

Satisfies: [Events have typed payloads], [Events only prompt refetching], [A dead connection is noticed and recovered].

**Files:**
- Create: `ui/openapi-ts.config.ts`, `ui/src/api/events.zod.ts` (generated, committed), `ui/src/events/stream.ts`, `ui/src/events/invalidation.ts`, `ui/src/events/useCoreEvents.ts`, `ui/src/events/store.ts`, tests beside each (`*.test.ts(x)`)
- Modify: `ui/package.json` (dev dep `@hey-api/openapi-ts`; `gen:api` also generates the zod file), `.github/workflows/ci.yml` (stale check also covers `ui/src/api/events.zod.ts`), `ui/src/api/CoreQueryProvider.tsx` (mount the listener inside the provider)

**Interfaces:**
- Consumes: `/events` schema (Task 6), `CoreClient`, `useCore`.
- Produces: `events.zod.ts` exporting a zod 4 schema `eventEnvelopeSchema` (name may follow the generator; export it as `coreEventSchema` from `ui/src/events/invalidation.ts` if the generated name differs) and `type CoreEvent = z.infer<...>`. Spike first (Step 1): confirm the `@hey-api/openapi-ts` zod plugin emits zod 4 and can be restricted to the event schemas (`parser.filters` or `include`). **If it cannot, stop and ask the user** before hand-writing zod; do not hand-write schemas for API data.
- `stream.ts`: `parseSse(body:ReadableStream<Uint8Array>) -> AsyncGenerator<{event:string; data:string}>` (ignores `:` comment lines but yields a `{event:"heartbeat",data:""}` marker so the watchdog resets on them); `startEventStream(opts:{client:CoreClient; onEvent:(e:CoreEvent)=>void; onConnected:()=>void; onState:(s:'live'|'reconnecting')=>void; heartbeatTimeoutMs?:number /*45000*/; backoff?:{baseMs:number; capMs:number} /*1000, 30000*/}) -> () => void` (the stop function). It opens `client.GET('/events', {parseAs:'stream', signal})` (openapi-fetch adds the bearer header, so no token handling here), validates each payload with the zod schema, drops invalid or unknown ones silently (no throw, no log of payload), aborts and reconnects with doubling backoff on error, end of stream or watchdog expiry, and calls `onConnected` on every successful (re)connect.
- `invalidation.ts`: `keysFor(event:CoreEvent) -> QueryKey[]`: `job.changed` -> `['jobs']` and `['jobs', job_id]`; `settings.changed` -> `[area]`; `update.changed` -> `['updates']`; `notices.changed` -> `['notices']`.
- `useCoreEvents()` (called by a `CoreEventsListener` component rendered inside `CoreQueryProvider`): starts the stream with `useCore()` and `useQueryClient()`; `onEvent` -> `invalidateQueries({queryKey})` for each key; `onConnected` -> `invalidateQueries()` (everything active). Never `setQueryData`, never a store write other than `useEventsStore.setState({connection})`.
- `store.ts`: `useEventsStore` with `connection: 'live'|'reconnecting'` only.

- [ ] **Step 1: Spike and generate**: install the plugin, write `openapi-ts.config.ts` (input `../build/openapi.json`, output `src/api` file `events.zod.ts`, zod plugin, filtered to the event schemas), extend `gen:api`, run `pnpm gen:api`, commit the output; add the CI diff line.
- [ ] **Step 2: Failing tests** with a fake `CoreClient` whose `GET` returns a `ReadableStream` built from strings: `stream.test.ts`: `test_parses_event_and_data_across_chunk_boundaries`; `test_heartbeat_comment_resets_watchdog` (fake timers: heartbeats every 10 s keep it open for 120 s); `test_45s_silence_aborts_and_reconnects` ; `test_backoff_doubles_to_cap` (1,2,4,8,16,30,30 s); `test_invalid_payload_and_unknown_type_ignored_stream_continues`; `test_on_connected_each_connection`. `invalidation.test.ts`: one case per event type. `useCoreEvents.test.tsx` with `renderWithProviders` and a spied `QueryClient`: `test_event_invalidates_mapped_keys_and_writes_nothing` (spy `setQueryData` never called; store untouched), `test_reconnect_invalidates_all_active_queries`.
- [ ] **Step 3:** Implement. **Step 4:** `pnpm check` -> pass. **Step 5: Commit** `feat(ui): core event stream with zod validation and query invalidation`.

---

### Task 8: Notification port, fake and platform base class (task 4.1)

Satisfies: [Native notifications with actions] (contract), [Action buttons run their action] (once only), [In-app fallback] (capability reporting).

**Files:**
- Modify: `src/scribe/core/ports.py`
- Create: `src/scribe/system/notifications/__init__.py` (exports `UnavailableSender`, `default_sender` stub returning `UnavailableSender`), `src/scribe/system/notifications/base.py`, `tests/fakes/notifier.py`, `tests/system/__init__.py` if missing, `tests/system/notifications/__init__.py`
- Test: `tests/system/notifications/test_base.py`, `tests/system/notifications/test_contract.py`

**Interfaces:**
- Produces in `ports.py`: `@dataclass(frozen=True) NotificationAction(id:str, label:str)`; `Notification(id:str, title:str, body:str, actions:tuple[NotificationAction,...]=())` (at most 3 actions, enforced by `__post_init__` raising `ValueError`); `SenderCapabilities(available:bool, actions:bool, reason:str|None=None)`; `SendResult = Literal["sent","refused","unavailable"]`; `Protocol NotificationSender`: `capabilities() -> SenderCapabilities`, `send(notification:Notification) -> SendResult`, `set_activation_handler(handler:Callable[[str, str|None], None]) -> None` (`action_id=None` is a body click), `close() -> None`.
- `base.py`: `NotifierRefused(Exception)`, `NotifierUnavailable(Exception)`; `class PlatformNotifier(abc.ABC)` implementing the Protocol. Hooks: `@abstractmethod _probe(self) -> SenderCapabilities`, `@abstractmethod _show(self, notification:Notification) -> None` (raises `NotifierRefused` or `NotifierUnavailable`), `@abstractmethod _close(self) -> None`. Public methods (not overridden): `capabilities()` calls `_probe` each time (a server may start later) and maps an exception from it to `available=False`; `send()` returns `"unavailable"` when not available, `"unavailable"` for actions requested but `actions=False`, maps `NotifierRefused` -> `"refused"`, `NotifierUnavailable` and any other exception -> `"unavailable"` (traceback DEBUG only); protected `_activated(notification_id:str, action_id:str|None) -> None` forwards to the handler at most once per `(id, action_id)` (bounded memory: last 256 ids), swallowing handler exceptions with a WARNING that names no content.
- `UnavailableSender(reason:str)`: `available=False`; used until adapters exist and for unsupported platforms.
- `tests/fakes/notifier.py`: `FakeNotifier(available=True, actions=True, result:SendResult="sent")` recording `sent: list[Notification]`; `activate(notification_id, action_id=None)` calls the handler.

- [ ] **Step 1: Failing tests**: `test_base.py` using a tiny subclass: `test_send_maps_errors` (refused/unavailable/unexpected), `test_actions_requested_but_unsupported_is_unavailable`, `test_activation_forwarded_once`, `test_activation_before_handler_set_is_ignored`, `test_handler_error_is_contained`, `test_notification_over_three_actions_rejected`; `test_contract.py` parametrised over the fake and a base-class test subclass (adapters join in Tasks 11-12): `test_capabilities_shape`, `test_send_returns_sent_when_available`, `test_unavailable_sender_never_sends`.
- [ ] **Step 2:** run -> FAIL. **Step 3:** Implement. **Step 4:** `pnpm check`. **Step 5: Commit** `feat(notifications): sender port, fake and platform base class`.

---

### Task 9: NotificationService, categories, notices, API (tasks 4.5, 4.6)

Satisfies: [Categories can be turned off], [In-app fallback], [Action buttons run their action], [Notifications carry no sensitive data], [Clicking the notification opens the app] (service half).

**Files:**
- Create: `src/scribe/notifications/__init__.py` (empty), `src/scribe/notifications/categories.py`, `src/scribe/notifications/service.py`, `src/scribe/server/routes/notifications.py`
- Modify: `src/scribe/server/services.py` (`notifications: NotificationService = field(init=False)`; `sender: NotificationSender = field(default_factory=lambda: default_sender(...))` placed so tests can `replace`), `src/scribe/server/app.py`
- Test: `tests/notifications/__init__.py`, `tests/notifications/test_service.py`, `tests/server/test_notifications_routes.py`; regenerate `ui/src/api/schema.d.ts`

**Interfaces:**
- Produces `categories.py`: `@dataclass(frozen=True) NotificationCategory(id:str, label:str, default:bool=True)`; `BUILTIN_CATEGORIES = (NotificationCategory("updates", "Updates"),)`.
- Produces `service.py`: `Notice` (pydantic/dataclass): `id:str` (uuid4 hex), `category:str`, `title:str`, `body:str`, `actions:tuple[NotificationAction,...]`, `page:str|None`; `NotificationService(sender:NotificationSender, settings:SettingsStore, categories:Sequence[NotificationCategory], publish:Callable[[CoreEvent],None], show_window:Callable[[str|None],None])`:
  `register_action(action_id:str, handler:Callable[[],None]) -> None`;
  `notify(category:str, title:str, body:str, actions:Sequence[NotificationAction]=(), page:str|None=None, key:str|None=None) -> Literal["native","in_app","suppressed"]` (category off -> `suppressed`, nothing sent, no notice; else if `sender.capabilities()` unavailable, or actions wanted but unsupported, or `send` returns `refused`/`unavailable` -> in-app `Notice` stored in memory (a repeated `key` replaces the earlier notice) and `NoticesChanged` published -> `in_app`; else `native`; unknown category raises `KeyError`); native notifications are remembered by id in `_live`;
  `is_enabled(category:str) -> bool` (`settings.get("notifications."+id)`; `DataUnavailable` or non-bool -> default/True); `set_enabled(category:str, enabled:bool) -> None` (writes the setting, publishes `SettingsChanged("notifications")`); `categories_view() -> list[tuple[NotificationCategory,bool]]`;
  `notices() -> list[Notice]`; `dismiss(notice_id:str) -> None`; `run_action(notice_id:str, action_id:str) -> None` (runs the registered handler, then dismisses; unknown notice -> `KeyError`; unknown action id -> `KeyError`); `on_activated(notification_id:str, action_id:str|None) -> None` (installed with `sender.set_activation_handler`; unknown id -> nothing; body click -> `show_window(page)`; action -> same path as `run_action` for a native notification, at most once).
- Routes: `GET /notifications/settings -> NotificationSettings{categories:list[{id,label,enabled}]}`; `PUT /notifications/settings/{category} {enabled: StrictBool} -> 204` (inside `services.onboarding.changing()` like the updates settings route; 404 unknown category); `GET /notices -> list[NoticeInfo{id, category, title, body, actions:list[{id,label}], page}]`; `DELETE /notices/{notice_id} -> 204`; `POST /notices/{notice_id}/actions/{action_id} -> 204` (404 unknown).

- [ ] **Step 1: Failing tests** (`test_service.py` with `FakeNotifier`, a dict-backed settings fake from `tests/fakes/settings.py`, recording `publish`/`show_window`): `test_native_when_available`; `test_category_off_sends_nothing_and_no_notice`; `test_unreadable_setting_treated_as_on` (settings raises `DataUnavailable`); `test_fallback_when_os_refuses`; `test_fallback_when_actions_unsupported`; `test_fallback_when_unavailable` ; `test_same_key_replaces_notice`; `test_dismiss_removes_and_publishes`; `test_body_click_shows_window_with_page`; `test_action_runs_once_when_activated_twice` ; **Review Focus 5:** `test_unknown_notification_id_activation_does_nothing`; `test_action_on_notice_runs_handler_then_dismisses`; `test_notification_text_has_no_paths_or_tokens` (service refuses a body containing the data-dir path or the token via the redactor `REDACTOR`? keep simple: assert titles/bodies built by the service callers are passed through `scribe.logs.redact.REDACTOR.redact`; the test feeds a registered secret and expects `[redacted]` style output per `REDACTOR`'s API, read it first). Routes tests: each route, 404s, `PUT` publishes `settings.changed`, `PUT` while data replaced -> the existing data-unavailable/being-replaced responses.
- [ ] **Step 2:** run -> FAIL. **Step 3:** Implement; `show_window` defaults in `Services` to a callable that logs at DEBUG (replaced by the real emitter in Task 13). **Step 4:** `pnpm gen:api`, commit `schema.d.ts`, `pnpm check`. **Step 5: Commit** `feat(notifications): service, categories, in-app notices and API`.

---

### Task 10: UI notices banner and category switches (task 4.7)

Satisfies: [In-app fallback], [Categories can be turned off].

**Files:**
- Create: `ui/src/notifications/queries.ts`, `ui/src/notifications/NoticeBanner.tsx`, `ui/src/notifications/NotificationSettings.tsx`, `ui/src/notifications/notifications.test.tsx`
- Modify: `ui/src/App.tsx` (render `<NoticeBanner />` where the existing update banner sits, inside `Pages`), `ui/src/pages/SettingsPage.tsx` (render `NotificationSettings`)

**Interfaces:**
- Consumes: schema types for `/notices`, `/notifications/settings`; `Banner` (`ui/src/components/Banner.tsx`), `Checkbox` snippet and `useCheckboxSync` as `AutoCheck` uses them.
- Produces in `queries.ts`: `useNotices()` (`['notices']`), `useDismissNotice()`, `useRunNoticeAction()` (both invalidate `['notices']`), `useNotificationSettings()` (`['notifications','settings']`), `useSetNotificationCategory()` (invalidates `['notifications','settings']`). All use `useCore()` and `orThrow`.

- [ ] **Step 1: Failing tests** with `renderWithProviders` and `queries.ts` mocked: `test_banner_shows_text_and_action_buttons_by_role` (`getByRole('status')`, buttons by name); `test_action_button_runs_action`; `test_dismiss_button_dismisses`; `test_no_banner_when_no_notices`; `test_category_switch_reflects_core_and_saves` (checkbox labelled "Updates"); `test_save_error_shows_core_detail`. Render in both color modes via the existing helper if `test-utils` offers one; otherwise assert only semantic-token usage by not passing colors.
- [ ] **Step 2:** run -> FAIL. **Step 3:** Implement; show the core's `detail` on errors (`CoreApiError`). **Step 4:** `pnpm check`. **Step 5: Commit** `feat(ui): in-app notices and notification settings`.

---

### Task 11: Windows toast adapter (task 4.2)

Satisfies: [Native notifications with actions] (Windows), [Windows needs the installed app], [Clicking the notification opens the app] (activation source).

**Files:**
- Modify: `pyproject.toml` (`"windows-toasts>=1.3; sys_platform == 'win32'"`), `uv.lock`, `scripts/build_sidecar.py` (hidden imports if the build script lists them; read it), `src/scribe/system/notifications/__init__.py` (`default_sender` selects Windows when `sys.platform == "win32"`)
- Create: `src/scribe/system/notifications/windows.py`
- Test: `tests/system/notifications/test_windows.py`

**Interfaces:**
- Consumes: `PlatformNotifier` (Task 8), `InstallType`.
- Produces: `WindowsNotifier(install_type:InstallType, toaster_factory:Callable[[], Toaster]|None=None)` where `Toaster` is a local `Protocol` with `show(notification:Notification, on_activated:Callable[[str|None],None]) -> None`; AUMID constant `APP_ID = "com.srprasanna.meetscribe"`. `_probe`: `available=False, reason="Notifications need the installed app."` unless `install_type in {"nsis","msi"}` (a dev build never even imports the toast package), `actions=True` otherwise. `_show` builds the toaster once via `toaster_factory` (default factory imports `windows_toasts` lazily, uses `InteractableWindowsToaster`/`Toast`/`ToastButton` with `APP_ID`; check the installed package's API names in its source before writing), registers activation so a body click calls `_activated(id, None)` and a button click `_activated(id, button_id)`, and maps a "notifications disabled" or WinRT failure to `NotifierRefused`. The default factory is the only code that touches `windows_toasts` and is not unit-tested (marked `hardware` test in Task 17).

- [ ] **Step 1: Failing tests** with a fake `Toaster`: `test_dev_build_unavailable_with_reason` (`install_type="unknown"` -> `capabilities().available False`, `send` -> `"unavailable"`, factory never called); `test_installed_nsis_and_msi_available`; `test_button_and_body_activation_routed` ; `test_refusal_maps_to_refused`; `test_windows_notifier_passes_contract_suite` (add to the parametrisation in `test_contract.py`); `test_module_imports_without_windows_toasts` (import `scribe.system.notifications.windows` on any OS works).
- [ ] **Step 2:** run -> FAIL. **Step 3:** Implement. **Step 4:** `uv lock`, `pnpm check`. **Step 5: Commit** `feat(notifications): Windows toast adapter`.

---

### Task 12: Linux freedesktop adapter (task 4.3, 4.4)

Satisfies: [Native notifications with actions] (Linux), [In-app fallback] (no server, no actions), [Action buttons run their action].

**Files:**
- Modify: `pyproject.toml` (`"jeepney>=0.9; sys_platform == 'linux'"`), `uv.lock`, `scripts/build_sidecar.py` if needed, `src/scribe/system/notifications/__init__.py` (`default_sender` selects Linux when `sys.platform.startswith("linux")`)
- Create: `src/scribe/system/notifications/linux.py`
- Test: `tests/system/notifications/test_linux.py`

**Interfaces:**
- Produces: `LinuxNotifier(bus_factory:Callable[[], DBusSession]|None=None)` with a local `Protocol DBusSession`: `call(member:str, signature:str, body:tuple) -> tuple` (raises `OSError` when there is no server), `signals() -> Iterator[tuple[str, tuple]]` (blocking iterator of `("ActionInvoked", (id, key))` and `("NotificationClosed", (id, reason))`), `close()`. `_probe`: calls `GetCapabilities`; `available=False` with a plain reason if the call fails; `actions = "actions" in capabilities`. `_show`: `Notify("Meet Scribe", 0, "", title, body, ["default","Open", id1,label1,...], {}, -1)` and maps the returned numeric id to `notification.id` in a bounded dict; a listener thread (started on first send, daemon) turns `ActionInvoked(n, "default")` into `_activated(id, None)` and other keys into `_activated(id, key)`; `NotificationClosed` drops the mapping. If the session iterator ends (server restarted) the listener thread exits, `_close` of the dead session is called and the next `_probe`/`send` builds a fresh session via `bus_factory`. The default factory (jeepney blocking connection + `AddMatch` for both signals) is the only jeepney user and is not unit-tested (hardware, Task 17).

- [ ] **Step 1: Failing tests** with a scripted `DBusSession` (recorded message tuples as module constants, built with the argument shapes above): `test_no_server_is_unavailable`; `test_capabilities_without_actions_reports_actions_false_and_send_with_actions_is_unavailable`; `test_notify_call_arguments` (summary, body, actions array with the `default` entry first, `expire_timeout -1`); `test_action_invoked_routes_to_button`; `test_default_action_is_body_click`; `test_activation_for_unknown_numeric_id_ignored`; **Review Focus 5:** `test_server_restart_midsession_recovers_on_next_send` (signals iterator raises `OSError` -> next `capabilities()` uses a new session); `test_linux_notifier_passes_contract_suite`; `test_module_imports_without_jeepney`.
- [ ] **Step 2:** run -> FAIL. **Step 3:** Implement. **Step 4:** `uv lock`, `pnpm check`. **Step 5: Commit** `feat(notifications): Linux freedesktop adapter`.

---

### Task 13: `SHOW` protocol on both sides (tasks 5.1-5.3)

Satisfies: [Clicking the notification opens the app], app-shell [The core can ask the shell to show the window].

**Files:**
- Create: `src/scribe/core/shell_link.py`, `src-tauri/src/show.rs`, `tests/core/test_shell_link.py`
- Modify: `src/scribe/core/tray.py` (no behaviour change; takes the shared writer's `write`), `src/scribe/server/services.py` (build one `LineWriter`, give `TrayMenu` and `ShellLink` its `write`, wire `NotificationService(show_window=shell.show)`), `src/scribe/server/run.py` (module docstring: add the `SHOW` line), `src-tauri/src/core_process.rs` (`Host` trait gains `fn show(&self, page: Option<String>)`; `watch_core` parses `SHOW`), `src-tauri/src/lib.rs` (`mod show;`, real `Host::show` = `window::show_main` + emit `ui://navigate`), `CLAUDE.md` ("Core protocol")
- Test: Rust unit tests in `show.rs` and `core_process.rs` (`FakeHost` records shows)

**Interfaces:**
- Produces: `LineWriter(emit:Callable[[str],None])`, `write(line:str) -> None` under one lock, swallowing `OSError` like `TrayMenu._send`; `ShellLink(write:Callable[[str],None])`, `show(page:str|None=None) -> None`: emits `SHOW {"page": "<page>"}` (key omitted when `page is None`); invalid pages (must start with `/`, not `//`, no `:` before the first `/`, length <= 200, no control characters) are not sent and logged at WARNING without the value.
- Wire format (also written into CLAUDE.md after the TRAY sentence): "then `SHOW {"page": "/x"}` whenever it wants the window forward (`page` optional: an app path starting with `/`; the shell ignores malformed lines and any other page)".
- Rust: `show::parse_show(line:&str) -> Option<ShowRequest>` where `ShowRequest { page: Option<String> }`; accepts `SHOW {}` and `SHOW {"page":"/settings/updates?install=1"}`; rejects non-paths, `//`, schemes, over 200 chars, bad JSON; no `unwrap()`.

- [ ] **Step 1: Failing tests**: Python `test_shell_link.py`: `test_show_line_exact` (`SHOW {"page": "/settings/updates?install=1"}`), `test_show_without_page`, `test_invalid_pages_not_sent` (`"https://x"`, `"//evil"`, `"settings"`, `"/a\n"`, 201 chars), `test_tray_and_show_lines_do_not_interleave` (two threads, 200 lines each, every captured line intact); and `tests/server/test_run.py`-style assertion that `build_services` default `show_window` is `ShellLink.show`. Rust: `parse_show` cases above in `show.rs` tests, plus in `core_process.rs` `show_line_asks_host_to_show_window_with_page` and `malformed_show_line_is_ignored_and_core_keeps_running`, following the existing `FakeCore::say` style.
- [ ] **Step 2:** `uv run pytest tests/core/test_shell_link.py -q` and `cargo test show` in `src-tauri` -> FAIL.
- [ ] **Step 3:** Implement Python, then Rust. Update CLAUDE.md and the `run.py` docstring.
- [ ] **Step 4:** `pnpm check` (includes `cargo clippy -D warnings`, no `unwrap()`). **Step 5: Commit** `feat(shell): SHOW line brings the window forward`.

---

### Task 14: Update check as a recurring job (tasks 6.1)

Satisfies: [Automatic update checks] (app-updates delta).

**Files:**
- Create: `src/scribe/jobs/kinds/update_check.py`, `tests/jobs/test_update_check.py`, `tests/jobs/feeds/` (recorded feed JSON: `newer.json`, `same.json`, `invalid.json`, `other_platform.json`)
- Modify: `pyproject.toml` (move `httpx2` from the dev group to runtime dependencies; confirm the import name with `uv run python -c "import httpx2"` and use it), `src/scribe/jobs/kinds/__init__.py` (add `CheckForUpdate`), `src/scribe/server/services.py` (read `SCRIBE_UPDATE_FEED`; construct `CheckForUpdate`; schedule/unschedule), `src/scribe/server/routes/updates.py` (`PUT /updates/settings` calls `services.updates_schedule_sync()`), `src-tauri/src/core_process.rs` (set env `SCRIBE_UPDATE_FEED` from the updater plugin's first endpoint in the Tauri config), `CLAUDE.md` (env list in "Core protocol"), `tests/server/test_no_network.py` only if it constructs the runner
- Test: `tests/jobs/test_update_check.py`, Rust test that the env is set from the config, `tests/test_release_notes.py`-style test that the feed in `tauri.conf.json` equals the one the shell passes

**Interfaces:**
- Consumes: `UpdateService.record_result(ok:bool, available:AvailableUpdate|None)` (existing), `JobRunner.schedule_every/disable_schedule/enable_schedule`, `Services`.
- Produces `CheckForUpdate(JobKind)` (`settings = JobSettings("updates.check","Check for updates", max_attempts=3, backoff_base_s=300, concurrency=1, timeout_s=30)`), constructor `(updates:UpdateService, feed_url:str|None, app_version:str, platform_key:str, http:Callable[[], httpx2.Client])`; `parse_version(text:str) -> tuple[int,int,int]|None`; `platform_key()` (`windows-x86_64`, `linux-x86_64`, etc. from `platform.system()`/`machine()`). `run`: no `feed_url` -> `JobCannotSucceed("Update checks are not set up for this copy.")`; GET with `User-Agent: MeetScribe/<version> (<platform>)` and nothing else identifying; `httpx` timeout errors -> `VendorUnreachable("The release feed could not be reached.")`; non-200 or invalid JSON/version -> `VendorFailed("The release feed was not valid.")`; a newer version whose `platforms` lacks this platform counts as no update; success calls `record_result(True, AvailableUpdate(version, notes))` or `(True, None)`; failure after retries calls `record_result(False, None)` is NOT needed (a failed automatic check must change only when the next is due: `record_result(False, None)` is called by the job base's failure hook; implement via `run` catching, calling `record_result(False, None)` then re-raising). Data being replaced during `record_result` raises `DataBeingReplaced` (-> `interrupted`).
- Scheduling: at `serve()` start `services.jobs.schedule_every("updates.check","default",1440)` when `updates.auto_check` is not false (read through `UpdateService.auto_check()`, `DataUnavailable` -> schedule anyway and the job fails soft), plus `PruneJobs` daily; `PUT /updates/settings` enables/disables the schedule. First run happens at start (due immediately), matching "at startup and every 24 hours".

- [ ] **Step 1: Failing tests** with `httpx2.MockTransport` and recorded feeds: `test_newer_version_recorded_with_notes`; `test_same_version_records_up_to_date`; `test_invalid_feed_retries_then_fails_quietly` (runner, 3 attempts, `record_result(False, None)` called, no notice, no exception to the UI); `test_unreachable_retries_with_backoff`; `test_other_platform_is_no_update`; `test_request_has_only_version_and_platform` (inspect request headers and URL: no cookies, no extra headers beyond `User-Agent`/`Accept`); `test_checks_turned_off_make_no_request` (schedule disabled, ticking a day later sends nothing); `test_turning_auto_check_back_on_reschedules`; `test_missing_feed_url_fails_without_retry`; the contract suite from Task 2 runs this kind automatically. Rust: `update_feed_env_comes_from_updater_config`; Python: `test_feed_url_matches_tauri_conf` (parse `src-tauri/tauri.conf.json` and compare with the constant documented in CLAUDE.md or the Rust default; if the Rust shell is the only source, assert the config has exactly one endpoint).
- [ ] **Step 2:** run -> FAIL. **Step 3:** Implement. **Step 4:** `uv lock`, `pnpm check`. **Step 5: Commit** `feat(updates): recurring update-check job in the core`.

---

### Task 15: Update notification, Install action, update events (task 6.2)

Satisfies: [The user is told what changed] (notification scenarios), [Automatic update checks] (UI refreshes).

**Files:**
- Modify: `src/scribe/core/updates.py` (`UpdateObserver` Protocol, `updates.notified_version`), `src/scribe/server/services.py` (observer, action handler), `src/scribe/server/routes/updates.py` (nothing new if the observer publishes)
- Test: `tests/core/test_updates.py` (extend), `tests/server/test_updates_notice.py`

**Interfaces:**
- Produces `Protocol UpdateObserver`: `changed() -> None` (state changed: published as `UpdateChanged`), `announce(update:AvailableUpdate) -> None`. `UpdateService(..., observer:UpdateObserver|None=None)`: `record_result` calls `changed()` whenever `ok` (after the lock is released, like the tray call) and `announce(update)` only if `update.version` differs from setting `updates.notified_version`, which it then writes (a `DataUnavailable` on write means announce anyway, once per process via an in-memory copy). `reset()` clears both the notified version and calls `changed()`.
- In `Services`: `announce(update)` calls `notifications.notify("updates", "Update ready to install", f"Meet Scribe {update.version} is available.", actions=[NotificationAction("install_update","Install")], page="/settings/updates", key=f"update-{update.version}")`; registers action `install_update` whose handler checks `updates.view().install_allowed`: true -> `shell.show("/settings/updates?install=1")`; false -> `notifications.notify("updates", "Update not installed", view.blocked_reason, key="update-blocked")`.

- [ ] **Step 1: Failing tests**: `test_new_version_notifies_once` (record same version twice -> one `notify`); `test_new_later_version_notifies_again`; `test_category_off_no_notification_but_update_changed_still_published`; `test_failed_check_changes_nothing_and_does_not_announce`; `test_install_action_allowed_sends_show_with_install_param` (fake `show_window` receives `"/settings/updates?install=1"`); `test_install_action_blocked_by_recording_posts_notice_with_reason_and_no_show`; `test_install_action_on_non_self_updating_install_posts_reason`; `test_delete_all_forgets_notified_version`; notification text contains no path/token (assert exact strings above).
- [ ] **Step 2:** run -> FAIL. **Step 3:** Implement. **Step 4:** `pnpm check`. **Step 5: Commit** `feat(updates): announce updates by notification with an Install action`.

---

### Task 16: Updates page on TanStack Query and events; drop `check_due` (task 6.3, 6.4)

Satisfies: [Automatic update checks] (page follows the core, no polling), [The user is told what changed], [Installing requires consent] (Install action consent flow).

**Files:**
- Create: `ui/src/updates/queries.ts`, `ui/src/updates/navigate.ts` (zod parse of the navigate target), tests `ui/src/updates/queries.test.tsx`, `ui/src/updates/navigate.test.ts`
- Modify: `ui/src/updates/store.ts`, `UpdatesRunner.tsx`, `UpdatePanel.tsx`, `InstallControls.tsx`, `AutoCheck.tsx`, `useAvailable.ts`, `ui/src/pages/UpdatesPage.tsx`, `ui/src/App.tsx`, `ui/src/CoreGate.tsx`, `ui/src/api/shell.ts`, `ui/src/test-utils.tsx`, existing tests under `ui/src/updates/`, `src/scribe/core/updates.py` (remove `check_due` from `UpdatesView`/`view()`), `src/scribe/server/routes/updates.py` (remove `check_due` from `UpdatesInfo`), `tests/core/test_updates.py`, `tests/server/test_updates_routes.py`, `ui/src/api/schema.d.ts` (generated)

**Interfaces:**
- Produces `queries.ts`: `useUpdates()` (`['updates']`, GET `/updates`, `staleTime` default), `useUpdateSettings()` (`['updates','settings']`), `useSaveUpdateSettings()` (invalidates `['updates','settings']` and `['updates']`), `useCheckNow()` (mutation: `checkForUpdate()` from `ui/src/api/updates.ts`, then POST `/updates/result`, sets the store's `update`/`status`, invalidates `['updates']`).
- `navigate.ts`: `parseNavigateTarget(raw:unknown) -> {page:string; install:boolean} | null` with zod: string, `<= 200`, starts with `/`, not `//`; query accepted only as `install=1`; anything else yields `null` (ignored). `shell.ts`'s `onNavigate` callback path uses it, and `App.tsx` calls `onPage(page)` then, if `install`, `useUpdatesStore.getState().requestInstall()`.
- Store (`store.ts`) keeps only UI state: `status`, `update` (plugin handle), `install`, `postponed`, `checkNow`, `startInstall`, `postpone`, new `requestInstall(): Promise<void>` (obtains the handle via `checkForUpdate()` if `update` is null, no update -> `status:'upToDate'`; then `startInstall()`); the polled `view`, `poll`, `POLL_MS` and `refresh`-into-store are removed. `startInstall`'s fresh "is install allowed now" question still goes straight to the core client (`current.GET('/updates')`), never the cache. `UpdatesRunner` keeps only the `attach(core, coreState)` effect (no timer, no focus listener).
- Core: `check_due` removed from the API and `UpdatesView`.

- [ ] **Step 1: Failing tests**: Python: update `test_updates.py`/`test_updates_routes.py` to assert `check_due` not in the response (`test_updates_info_has_no_check_due`). UI (`renderWithProviders`, mocked `useCore`): `test_updates_page_shows_available_version_from_query`; `test_update_changed_event_refreshes_page` (mount `CoreQueryProvider`-like setup with a fake stream, emit `update.changed`, the mocked GET returns the new payload, the new version appears); `test_no_polling_timers` (fake timers 24 h: GET `/updates` called once, not on a schedule); `test_check_now_posts_result_and_invalidates`; `test_install_param_valid_starts_install_flow` (`parseNavigateTarget("/settings/updates?install=1")` -> `{page:"/settings/updates", install:true}`; `requestInstall` called); `navigate.test.ts` invalid cases (`"https://x"`, `"//x"`, `"/a?install=2"`, `"/a?x=1"`, non-string) -> `null`; `test_install_blocked_by_recording_shows_reason` (existing behaviour preserved); existing store/InstallControls/AutoCheck tests updated to the new data source.
- [ ] **Step 2:** `pnpm --dir ui test` -> FAIL (new tests), then Python tests FAIL for `check_due`.
- [ ] **Step 3:** Implement UI, remove `check_due` from the core; `pnpm gen:api`, commit `schema.d.ts` and `events.zod.ts` if changed.
- [ ] **Step 4:** `pnpm check` -> pass. **Step 5: Commit** `feat(ui): Updates page on queries and core events`.

---

### Task 17: End-to-end proof, manual checklist, final checks (tasks 4.8, 6.5, 7.1, 7.2)

Satisfies: all requirements (integration); [Native notifications with actions], [Windows needs the installed app] (manual evidence).

**Files:**
- Create: `tests/server/test_platform_services_e2e.py`, `docs/notifications-manual-test.md`
- Modify: `tests/system/notifications/test_windows.py` and `test_linux.py` (add `@pytest.mark.hardware` tests of the real default factories, skipped by default)

- [ ] **Step 1: E2E test** (`client_with` + fake feed transport + `FakeNotifier` + captured `emit` lines + event capture): run a `tick()` with the update-check due; assert in order: one `FakeNotifier.sent` with title "Update ready to install" and action `install_update`; `update.changed` published; `GET /updates` returns `available.version`; `notifier.activate(id, "install_update")` leads to exactly one captured stdout line `SHOW {"page": "/settings/updates?install=1"}`; with `FakeRecording(active=True)` the same activation sends no `SHOW` and creates a notice with the recording reason; with the category off nothing is sent; with `FakeNotifier(available=False)` a notice appears and `notices.changed` is published. Also `test_core_failed_path_untouched`: the existing shell/tray tests pass unchanged (run `cargo test` and `pytest tests/core/test_tray.py`; no code change expected).
- [ ] **Step 2:** `uv run pytest tests/server/test_platform_services_e2e.py -q` -> FAIL until all pieces fit; fix wiring only (no new features).
- [ ] **Step 3: Manual checklist** `docs/notifications-manual-test.md`: (a) installed NSIS build on Windows 11: toast with Install and body click shows the window; (b) Windows with notifications turned off in Settings: in-app banner; (c) `pnpm dev` build on Windows: banner, no error; (d) Linux PipeWire desktop with a notification daemon supporting actions: buttons work; (e) a daemon without actions (e.g. one reporting no `actions` capability): banner; (f) no notification service running: banner; (g) restart the daemon mid-session: next notification still arrives or falls back. Each with expected result and a place to record who/when/version. Run the `hardware`-marked tests on the author's machine when possible: `uv run pytest -m hardware tests/system/notifications`.
- [ ] **Step 4: Final checks**: `pnpm check`; `uv run alembic check` (as the CI step does, read `ci.yml`); `openspec validate add-platform-services --strict`; `pnpm gen:api && git diff --exit-code`; tick every box in `openspec/changes/add-platform-services/tasks.md` that is now true (4.8 stays unticked until the manual checklist has results). Paste outputs into the PR (`superpowers:verification-before-completion`).
- [ ] **Step 5: Commit** `test(platform-services): end-to-end proof and manual checklist`. Then archive per CLAUDE.md after the PR evidence: `openspec archive add-platform-services`.

---

## Self-Review (done)

- **Spec coverage:** background-jobs: stored/survive (T1,3), one-off/recurring (T3), retries (T2,3), cancel (T3), concurrency (T3), pause (T4), status/API (T4), new kinds (T2, contract), off the request path (T3). core-events: auth, typed payloads, sensitivity, invalidate-only, heartbeat/reconnect, slow listeners, first events (T5-T7, T9, T15). notifications: native, body click, actions once, categories, fallback, Windows identity, no sensitive data (T8-T13, T15). app-updates: job (T14), notification and Install (T15), page refresh and no polling (T16). app-shell `SHOW` (T13). `tasks.md` 1.1-7.2 all mapped; 3.4 is in T7.
- **Order** as requested: store (T1), job base/runner (T2-T4), events server then UI (T5-T7), notifications port/fake (T8), service/API (T9), UI (T10), Windows (T11), Linux (T12), stdout protocol both sides (T13), first uses (T14-T16), proof (T17).
- **Known open points executors must settle by reading code, not guessing:** the exact `windows_toasts` and `jeepney` call names (Tasks 11-12), the OpenAPI form for the SSE response (T6 test decides), whether the zod generator can be restricted to event schemas (T7 Step 1, stop and ask if not), the `httpx2` import name (T14), and the delete-all credential-removal ordering relative to `jobs.paused()` (T4, documented in the docstring).
