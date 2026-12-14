# Tasks

Requirement names refer to the specs in this change. Python tests use fakes; nothing needs real hardware or network unless marked `hardware` or `live`.

## 1. Job storage and migration

- [x] 1.1 Add `jobs` and `job_schedules` ORM models in `src/scribe/storage/models/jobs.py` and storage functions returning pydantic types; verify with storage tests for claim, status change and prune. (Jobs are stored and survive restarts)
- [x] 1.2 Draft Alembic revision `0002_jobs` with `--autogenerate`, review by hand, batch mode, set `PRAGMA user_version = 2`; verify `alembic check` passes and `user_version` is 2 after upgrade. (Jobs are stored and survive restarts)
- [x] 1.3 Add upgrade tests: a generation-1 database with settings and files upgrades to 2 with data intact, and a generation-1 backup restores and upgrades; verify they pass. (Upgrade from an earlier version)

## 2. Job runner and kinds

- [x] 2.1 Implement `JobKind` base, `JobSettings`, `JobContext`, error mapping and the `BUILTIN_JOB_KINDS` registry in `src/scribe/jobs/`; verify with unit tests for backoff, max attempts, immediate stop on `CredentialsRejected`/`JobCannotSucceed` and safe error text. (Failed jobs are retried; New job kinds only add their work; Job status is readable)
- [x] 2.2 Implement `JobRunner` (scheduler thread, pool, per-kind concurrency, claim transaction, startup recovery of `running` rows, one run after missed recurring slots); verify with fake-clock tests. (One-off and recurring jobs; Concurrency is limited per kind; Jobs stay off the request path)
- [x] 2.3 Implement cancellation of pending and running jobs and cancelling a schedule; verify with tests including a finished job. (Jobs can be cancelled)
- [x] 2.4 Implement `JobRunner.paused()`, wire it into the delete and restore flows in the documented lock order, update the lock-order docstring in `ProviderService.paused`; verify with tests for running, stuck and post-restore cases. (Jobs do not run while data is deleted or restored)
- [x] 2.5 Add `tests/jobs/test_contract.py` parametrised over every registered kind plus a fake, including a run-twice idempotence check; verify it passes. (New job kinds only add their work)
- [x] 2.6 Add `/jobs` routes (list, get, cancel) with pydantic models, run `pnpm gen:api` and commit `schema.d.ts`; verify route tests and that CI's stale check passes. (Job status is readable)
- [x] 2.7 Add the `JobCannotSucceed` and unknown-kind handling; verify a stored job of an unknown kind is failed without blocking others. (New job kinds only add their work)

## 3. Core events

- [x] 3.1 Implement `EventBus` and the `CoreEvent` pydantic union in `src/scribe/events/`; verify thread-safe publish, bounded queues and drop of a slow listener. (Slow listeners do not hold up the core)
- [ ] 3.2 Add `GET /events` as SSE with bearer-token auth through the existing middleware, 15 s heartbeats and the union in the OpenAPI response; verify tests for no token, valid token, heartbeat and the schema's presence. (The event stream is authenticated; Events have typed payloads; A dead connection is noticed)
- [ ] 3.3 Publish `job.changed` from the job base, `settings.changed` from settings routes, `update.changed` from update changes and `notices.changed`; verify events contain no error text, paths or secrets via a payload test. (First events; Events carry no sensitive data)
- [ ] 3.4 Generate zod schemas for events from the OpenAPI document into `ui/src/api/events.zod.ts` through `pnpm gen:api`, add a CI staleness check; verify regenerating yields no diff. (Events have typed payloads)
- [ ] 3.5 Write `ui/src/events/stream.ts` (fetch SSE reader, parser, 45 s watchdog, capped backoff), `invalidation.ts`, `useCoreEvents.ts` mounted in `CoreQueryProvider`, and `store.ts` for connection state; verify Vitest tests mocking `ui/src/api/core.ts`: invalidation per event type, unknown and malformed events ignored, reconnect refetches active queries, no writes to caches or stores. (Events only prompt refetching; A dead connection is noticed and recovered)

## 4. Notifications

- [ ] 4.1 Add `NotificationSender` Protocol and types to `src/scribe/core/ports.py`, the base class in `src/scribe/system/notifications/base.py`, and `tests/fakes/notifier.py`; verify base-class tests for dedupe, once-only actions and failure mapping. (Action buttons run their action)
- [ ] 4.2 Implement the Windows adapter with `windows-toasts` using identity `com.srprasanna.meetscribe` for `nsis`/`msi` and `available=False` otherwise; verify with a stubbed WinRT layer covering installed, development and refused cases. (Windows needs the installed app)
- [ ] 4.3 Implement the Linux adapter with `jeepney`: `Notify`, `GetCapabilities`, `ActionInvoked`, `NotificationClosed`; verify against recorded D-Bus message fixtures for actions supported, not supported and no server. (Native notifications with actions; In-app fallback)
- [ ] 4.4 Add `tests/system/notifications/test_contract.py` over the fake and both adapters; verify it passes without OS access. (Native notifications with actions)
- [ ] 4.5 Implement `NotificationService` with category declarations (`updates`), per-category settings, in-memory notices, action handler registry and fallback decision; verify unit tests for off category, unreadable setting treated as on, each fallback reason, dismissal. (Categories can be turned off; In-app fallback; Notifications carry no sensitive data)
- [ ] 4.6 Add `/notifications/settings` and `/notices` routes (list, dismiss, run action), regenerate `schema.d.ts`; verify route tests. (Categories can be turned off; In-app fallback)
- [ ] 4.7 Add `ui/src/notifications/`: queries and mutations (`['notices']`, `['notifications','settings']`, invalidating on success), `NoticeBanner` with Chakra `Alert` and `Button`, category switches in Settings with `Switch`; verify Testing Library tests by role and label in light and dark. (In-app fallback; Categories can be turned off)
- [ ] 4.8 MANUAL (`hardware`): checklist for a real toast from an installed NSIS build on Windows 11 and a notification with buttons on a Linux PipeWire desktop, and with a server lacking actions; record results in the PR. (Native notifications with actions; Windows needs the installed app)

## 5. Shell SHOW line

- [ ] 5.1 Core: add the shared locked writer in `src/scribe/core/shell_link.py`, emit `SHOW {json}` from the notification service on body click and from the Install handler; verify tests of the exact lines, including page validation. (Clicking the notification opens the app)
- [ ] 5.2 Rust: parse `SHOW` in `core_process.rs`, show/unminimise/focus the window and emit the navigate event; reject non-path pages; verify `cargo test`, `cargo fmt`, `cargo clippy -D warnings` with no `unwrap()`. (The core can ask the shell to show the window)
- [ ] 5.3 Update the "Core protocol" paragraph in CLAUDE.md with `SHOW`; verify the text names the line, its `page` rule and that both sides' tests exist. (The core can ask the shell to show the window)

## 6. Update check as a job, and the Updates page

- [ ] 6.1 Add `CheckForUpdate` job kind (`httpx2`, move it to runtime dependencies), shell passes `SCRIBE_UPDATE_FEED` from the Tauri config, recurring 24 h schedule enabled and disabled with `updates.auto_check`; verify tests with recorded feed responses: newer, same, invalid, unreachable (retries, no user-facing error), and a test that the feed URL matches `tauri.conf.json`. (Automatic update checks)
- [ ] 6.2 Notify once per version in the `updates` category with an Install action (`updates.notified_version`), publish `update.changed`, and implement the `install_update` handler (allowed → `SHOW /settings/updates?install=1`; blocked → in-app notice with reason); verify tests including category off and recording. (The user is told what changed)
- [ ] 6.3 Remove `check_due` and its use from `UpdateService`, routes and `schema.d.ts`; verify core tests and `pnpm gen:api` clean. (Automatic update checks)
- [ ] 6.4 Convert the Updates feature to TanStack Query (`ui/src/updates/queries.ts`: `['updates']`, `['updates','settings']`), shrink the zustand store to install progress and the plugin handle, delete `UpdatesRunner`'s timer, and read `?install=1` with zod to start the install; verify Vitest tests of refresh on an `update.changed` event, install param valid and invalid, and install blocked. (Automatic update checks; The user is told what changed)
- [ ] 6.5 End-to-end check with fakes: a fake feed with a newer version and a fake notifier produce one notification, one `update.changed`, a refreshed Updates page, and the Install action sending `SHOW`; verify the test passes.

## 7. Final checks

- [ ] 7.1 Run `pnpm check`, `alembic check`, pyright strict, `cargo clippy -D warnings` and `openspec validate add-platform-services --strict`; verify all pass and record the output for the PR.
- [ ] 7.2 Confirm "core failed" is unchanged (window and tray from the shell) by running its existing tests; verify they pass.

## Workflow follow-up

- Write the implementation plan at `docs/plans/2026-12-14-add-platform-services.md` with `superpowers:writing-plans`.
- Archive with `openspec archive add-platform-services` after verification evidence is in the PR.
