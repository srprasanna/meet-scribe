# Proposal

## Why

Calendars, reminders, recording and transcription all need the same three things the core does not have yet: work that survives restarts and retries safely, a way for the core to tell the open window that something changed, and a way to reach the user when the window is closed. Building them inside the first feature that needs them would tie them to that feature. Update checks today are polled by the UI and the core cannot announce "update ready", so they are the smallest real use that exercises all three.

## What Changes

- **Background jobs**: durable jobs in the database (one-off and recurring), retries with backoff, resume after restart, cancellation, per-kind concurrency limits, pausing during delete/restore, status through the API. Job kinds extend one base class.
- **Core events**: an authenticated event stream from the core to the UI (fetch-based SSE), payloads published in the OpenAPI document, heartbeats, and a UI listener that only invalidates TanStack Query keys.
- **Notifications**: native notifications with action buttons (Windows toast, Linux freedesktop over D-Bus) behind a port, per-category on/off settings, and an in-app banner fallback with the same actions.
- **Shell protocol**: one new stdout line, `SHOW`, that brings the window forward and may open a page. **BREAKING** only in the sense that both sides and CLAUDE.md change together; older shells are not supported with a newer core.
- **First uses**: the periodic update check becomes a recurring job inside the core (it reads the release feed itself); "update ready" becomes an "updates" notification with an Install action; the Updates page reads `['updates']` through TanStack Query and refreshes from events instead of polling.
- The UI's `check_due` polling, `UpdatesRunner` timer and the `check_due` API field are removed.

Out of scope: calendars, reminders, recording, any vendor integration, running jobs in a child process (kept possible, not built), moving other screens to TanStack Query, and "core failed" notices (the shell keeps showing those in the window and tray). Nothing leaves the machine except the existing request to the release feed, which now comes from the core and sends only what the updater plugin sent (the app version and platform).

## Capabilities

### New Capabilities
- `background-jobs`: durable one-off and recurring jobs with retries, resume, cancellation, concurrency limits, pause during data operations, and readable status.
- `core-events`: authenticated core-to-UI event stream with typed payloads, heartbeats and invalidate-only handling.
- `notifications`: native notifications with actions, categories the user can turn off, and an in-app fallback.

### Modified Capabilities
- `app-updates`: automatic checks run as a core job; "update ready" is also a notification with an Install action; the Updates page follows core events.
- `app-shell`: the shell honours a request from the core to show the window and open a page.

## Impact

- Python core: new `scribe.jobs`, `scribe.events`, `scribe.notifications` packages, `scribe/system/notifications/` adapters, new storage models and Alembic revision 0002 (`user_version` 2), new routes (`/jobs`, `/events`, `/notifications`), `UpdateService` and updates routes changed, new dependencies (`windows-toasts` on Windows, `jeepney` on Linux, `httpx2` moves from dev to runtime for the feed fetch).
- Rust shell: parse `SHOW` and show/focus the window and navigate; tests for it.
- UI: `ui/src/events/`, `ui/src/notifications/`, updates feature converted to TanStack Query, `schema.d.ts` regenerated, generated zod schemas for events.
- Docs: CLAUDE.md core protocol paragraph.
