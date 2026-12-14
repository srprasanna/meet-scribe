## Context

Today `Database` holds one `sqlite3` connection (`isolation_level=None`, `check_same_thread=False`) behind an `RLock`. Transactions are explicit `BEGIN`/`COMMIT`. `open()` examines the file (`_examine`: header read for newer data, journal replay, `quick_check`), copies it to `scribe.pre-v<N>.db` before migrating, and runs `MIGRATIONS[user_version:]` in one `BEGIN IMMEDIATE`. `restore.py` accepts a backup only if its `sqlite_master` equals what replaying `MIGRATIONS[:version]` into `:memory:` creates. Backups carry `manifest.schema_version` = `user_version`. v0.1.0 and v0.1.1 have identical storage code (no diff between the tags), schema generation 1, and no `alembic_version` table.

Constraints: CLAUDE.md "Database" (revisions set `user_version` to previous+1, `alembic check` in CI, ORM objects never leave `scribe.storage`), and "no behaviour change".

## Goals / Non-Goals

**Goals:** SQLAlchemy and Alembic underneath; every released database and backup keeps working; every bad state reported as today.
**Non-Goals:** new tables or columns, API/UI/Rust changes, async SQLAlchemy, moving `files.py` or backup off raw SQL beyond what the migration needs.

## Decisions

**D1. Keep the raw connection discipline; SQLAlchemy sits on top of it.** The engine is `create_engine("sqlite://", creator=lambda: _connect(path), poolclass=StaticPool)`. `_connect` is unchanged, so the URI `mode=rw/ro/rwc` rules (a vanished database is never silently recreated), `isolation_level=None` and `check_same_thread=False` stay. One shared connection behind the same `RLock`. A `begin` event listener emits `BEGIN` (the documented pysqlite recipe for `isolation_level=None`), so SQLAlchemy never relies on the driver's implicit transactions. `_examine`, `_leftover`, `present`, `_copy` (the `sqlite3` backup API) and `snapshot` stay as they are: they run before or beside the engine, on purpose.

**D2. `transaction()` still yields the driver connection; `session()` is new.** `transaction()` keeps its signature and what it yields (a `sqlite3.Connection`), so `files.py`, `backup.py`, `restore.py` and any caller are untouched. `get`/`set`/`delete` are re-implemented with a short session and the `Setting` model (`set` is an upsert via `sqlite_insert(...).on_conflict_do_update`, i.e. Core). `session()` is a context manager that takes the lock, opens a `Session` on the engine, commits or rolls back, and closes it before returning; it cannot be nested inside `transaction()`, same rule as today. Later changes move `files.py` and friends onto it. Rationale: converting `files.py`/`backup.py` is not needed for this refactor and would widen the blast radius.

**D3. Damage detection keeps working through SQLAlchemy.** `_is_damage` reads `sqlite_errorcode`; SQLAlchemy wraps driver errors in `sqlalchemy.exc.DatabaseError` with the original on `.orig`. `_watching_for_damage` and `_report` unwrap `.orig` before the check. The `quick_check` and the read-only `ro` connection in `_examine` stay raw.

**D4. Revisions in code, no `alembic.ini` at runtime.** `scribe.storage.migrations` holds `env.py`, `script.py.mako` and `versions/`. A function builds `alembic.config.Config()` in memory, sets `script_location` from the package path, and passes the live connection via `config.attributes["connection"]`. `env.py` uses that connection, never creates an engine and never reads logging config. A separate repo-root `alembic.ini` exists for developers and CI (`alembic check`, `--autogenerate`) only; it is not bundled and not read by the core.

**D5. `user_version` is the generation, one revision = one generation.** Revisions form a linear chain; generation = position in the chain (baseline = 1). `latest_generation()` is computed from the `ScriptDirectory` and replaces `len(MIGRATIONS)` everywhere (`restore.py` manifest and header checks, `_examine`). Each revision ends with `PRAGMA user_version = N`. A unit test asserts every revision sets previous+1 and that the chain is linear, so the two cannot drift. Newer-data detection (header bytes 60-64) and newer-backup detection (`manifest.schema_version`, `PRAGMA user_version`) are untouched in meaning.

**D6. Baseline is verbatim SQL.** Revision 0001 calls `op.execute` with the two statements copied from `migrations.py` (a test compares them with the captured fixture, string for string), then `op.execute("PRAGMA user_version = 1")`. No `op.create_table`, so `sqlite_master.sql` is byte-identical to what v0.1.x wrote. The models mirror the tables (column-level `UNIQUE` on `files.path`, `INTEGER PRIMARY KEY` on `files.id`, `NOT NULL`s) so `alembic check` finds no diff; the models are never used to create the schema.

**D7. Atomic migration despite SQLite's non-transactional DDL in Alembic.** Alembic's SQLite impl does not open a transaction around DDL. `env.py` therefore issues `BEGIN IMMEDIATE` on the connection itself, runs the revisions (which includes creating/updating `alembic_version`), then `COMMIT`; any exception rolls back, and the caller closes the connection, as `_migrate` does today. A failing revision leaves the old data and the old `user_version` (test). The pre-migration copy `scribe.pre-v<version>.db` is taken exactly when today's code takes it: when the file's `user_version` is below the latest.

**D8. Adopting databases from v0.1.0/v0.1.1.** In `open()`, after the examine step and the pre-migration copy: if `user_version >= 1` and there is no `alembic_version` table, the database was made by the hand-written migrations. Inside the migration transaction, the generation's revision id is stamped (`user_version` -> revision of that generation; for 1, the baseline) before upgrading to head. Data is never touched by the stamp. A v1 database at the latest generation is therefore opened and stamped, with no pre-copy (nothing is migrated). A database with `alembic_version` naming a revision this app does not know, while `user_version` is not newer, is reported through the existing failure path (`UPGRADE_FAILED` when upgrading, otherwise `UNWRITABLE`), never altered.

**D9. Restore's schema check.** `_check_schema` reads the backup's `user_version`, refuses newer/zero as today, then builds a fresh in-memory database, migrates it to that generation by running the revisions up to the generation's revision, and compares `sqlite_master` rows with the `alembic_version` table and its auto-index excluded from both sides. This accepts backups made by v0.1.x (no such table) and by new versions (has it). `_open_and_check` opens the staged database with a normal `Database`, so a legacy backup is stamped and upgraded by the same code as a live database.

**D10. Test seam replaces the injected tuple.** `Database(path, migrations=...)` and `restore.MIGRATIONS` were seams for tests to simulate later generations. They become a `script_location` (a directory of revisions) argument on `Database` and a module-level `restore` default, so tests build a temporary revisions folder (copy of the real baseline plus synthetic revisions) instead of a tuple.

**D11. Frozen build.** Alembic loads revisions as files, so PyInstaller gets `--add-data` for `src/scribe/storage/migrations` (using `os.pathsep`) plus hidden imports for `alembic.ddl.sqlite` and `sqlalchemy.dialects.sqlite`. The revisions directory is located relative to the package (`Path(__file__).parent`), which resolves inside `sys._MEIPASS` when frozen.

**D12. When migrations run: automatically, in the core, on every open.** `Database.open()` is the only place that migrates, and it migrates to the latest revision each time. Every path that makes the core use a database goes through `open()`: app start (`services.py`), the first start after an in-app update (just a start), restore (the staged database is opened by `_open_and_check`, and the live one is reopened after the swap), and recreation after "delete all my data" (`open(after_deletion=True)`). There is no CLI entry, no build or installer step and nothing in the Rust shell or UI that runs Alembic. Until `open()` returns, `state`/`problem` hold the existing states (`UNWRITABLE` "not open") and every operation raises `DataUnavailable`, so no data request is served from a database that is not yet upgraded; implementation confirms `services.py` opens the database before the server accepts data requests. Outcomes are unchanged: newer data is refused (`NEWER`) with the file untouched, a failing revision rolls back and reports `UPGRADE_FAILED` with the original database untouched.

## Risks / Trade-offs

- **A silent schema difference breaks restore of old backups.** Mitigated by D6 and fixtures captured from the released code before any change (task 1), compared by test.
- **SQLAlchemy 2.1 and Python 3.15 or PyInstaller hook gaps.** Mitigated by the frozen-core smoke step in CI, which exercises migrations in the bundle.
- **Single shared connection plus a `Session`.** The session never outlives the lock; `StaticPool` is the same one-connection model as today. Risk: someone holds a session across calls. Covered by the CLAUDE.md rule and a test that `session()` closes and rolls back on error.
- **Stamping writes to a v1 database that was otherwise unchanged.** Accepted: it is the only way to adopt it, it is atomic, and it happens in the migration transaction.

## Migration Plan

1. Capture fixtures with the current code (before any change).
2. Add dependencies, models, revisions and the new `Database` internals; keep `migrations.py` until the new tests pass, then delete it.
3. Ship in the next release; v0.1.x data is adopted on first start. Downgrading to v0.1.x after adoption works too: the extra `alembic_version` table is ignored by old code, and `user_version` is unchanged. Note: a *restore* of a post-adoption backup by v0.1.x would refuse it (its schema comparison sees the extra table). Accepted, since old versions already refuse newer backups.

## Open Questions

None blocking. If SQLAlchemy 2.1 is not yet installable when implementation starts, use the newest 2.x that satisfies CLAUDE.md's API usage and record it.
