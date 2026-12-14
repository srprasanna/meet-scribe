## Why

`scribe.storage` uses stdlib `sqlite3` and a hand-written tuple of SQL steps (`migrations.py`). CLAUDE.md "Database" now fixes SQLAlchemy 2.1 and Alembic as the way the app accesses and migrates its data. The meeting, calendar and transcript changes that follow need typed models and real migrations, so the foundation moves first, with no behaviour change, while there are only two tables and two released versions (v0.1.0, v0.1.1) to stay compatible with.

## What Changes

- Add `sqlalchemy` (2.1) and `alembic` as dependencies.
- Typed ORM models for the two existing tables (`settings`, `files`) in `src/scribe/storage/models/`. They describe the tables; they never create them.
- `Database` keeps its public API (`open`, `close`, `transaction`, `snapshot`, `get`/`set`/`delete`, `locked`, `state`, `problem`, `DataState`), so `scribe.core` and `scribe.server` do not change. It gains a short-lived `session()` context for later changes.
- Alembic revisions in `src/scribe/storage/migrations/` replace `migrations.py`. The core runs them in code; no `alembic.ini` is read at runtime.
- The baseline revision executes exactly the two `CREATE TABLE` statements of today's `migrations.py`, character for character, and sets `PRAGMA user_version = 1`.
- Migrations stay automatic: the core upgrades the database to the latest Alembic revision itself on every open (app start, first start after an in-app update, after restoring an older backup, and when the database is recreated after "delete all my data"), before it serves any data request. Never a manual command, a build or install step, or something the Rust shell or UI does.
- Databases and backups made by v0.1.0 and v0.1.1 (`user_version` 1, no `alembic_version` table) keep working. `user_version` stays the schema generation for newer-data detection, backup manifests and restore.
- `scripts/build_sidecar.py` bundles the revisions into the frozen core.
- CI runs `alembic check` in the Python job; the bundle job's smoke step starts the frozen core against a temporary data folder and checks the database is at the latest generation.

No requirement changes, so there are no spec deltas (`skip_specs: true`).

## Capabilities

### New Capabilities
None.

### Modified Capabilities
None. Behaviour is unchanged; this is an implementation refactor.

## Impact

- Code: `src/scribe/storage/` (database, restore, new `models/` and `migrations/`, removal of `migrations.py`); `scripts/build_sidecar.py`; `.github/workflows/ci.yml`; `pyproject.toml` and `uv.lock`; a dev-only `alembic.ini` at the repo root for `alembic check` and `--autogenerate`.
- Tests: new fixtures in `tests/storage/fixtures/`, new compatibility tests; the tests that assert on the `MIGRATIONS` tuple change (listed in tasks.md).
- Not affected: HTTP API, `schema.d.ts`, UI, Rust shell, core protocol, on-disk file layout, how settings values are stored.
- Out of scope: new tables or columns, changing how settings are stored, any API/UI/Rust change, async SQLAlchemy.
