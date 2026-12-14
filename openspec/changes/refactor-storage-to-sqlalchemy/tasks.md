## 1. Capture the released format (before any code change)

- [x] 1.1 For each of the tags v0.1.0 and v0.1.1 (git worktree, their own code): create a database with settings rows and `files` rows, and a backup zip made with that version's backup function, into `tests/storage/fixtures/<tag>/` (`scribe.db`, `backup.zip`), plus `tests/storage/fixtures/v1_migrations.py` holding today's `MIGRATIONS` statements and `tests/storage/fixtures/README.md` saying how they were made. Verify: files exist, `PRAGMA user_version` is 1, no `alembic_version` table, and the current code (`Database.open`, `restore`) opens and restores them.
- [x] 1.2 Commit the fixtures on their own, before 2.x.

## 2. Dependencies, models, revisions

- [x] 2.1 Add `sqlalchemy>=2.1` and `alembic` to `pyproject.toml`, update `uv.lock`. Verify: `uv sync` and `uv run python -c "import sqlalchemy, alembic"`.
- [x] 2.2 Write models `Setting` and `FileRow` in `src/scribe/storage/models/` (`DeclarativeBase`, `Mapped`, `mapped_column`), one module per area. Verify: unit test compares model columns, nullability and uniqueness with the fixture schema.
- [x] 2.3 Create `src/scribe/storage/migrations/` (`env.py`, `script.py.mako`, `versions/0001_baseline.py`) and the in-memory `Config` builder (D4). Baseline runs the two statements from the fixture verbatim and `PRAGMA user_version = 1`. Verify: test that a fresh database's `sqlite_master` equals the fixture database's, row for row, and that the statements equal `v1_migrations.py`.
- [x] 2.4 Add the dev-only repo-root `alembic.ini` (not bundled, not read by the core). Verify: `uv run alembic check` reports no changes.
- [x] 2.5 `latest_generation()` and a test that revisions form one chain and each sets `user_version` to previous+1 (D5).

## 3. Database on SQLAlchemy

- [x] 3.1 Engine with `creator=_connect`, `StaticPool`, `BEGIN` event (D1); `transaction()`, `snapshot()`, `locked()`, `state`, `problem`, `DataState` keep behaviour. Verify: existing `tests/storage/test_database.py`, `test_bad_states.py`, `test_files.py`, `test_wipe.py` and `tests/server` pass.
- [x] 3.2 `get`/`set`/`delete` through the `Setting` model (D2); `session()` context that closes before returning and rolls back on error. Verify: new tests for round trip, upsert, rollback on error, closed after use.
- [x] 3.3 Run migrations in code atomically (D7): `BEGIN IMMEDIATE`, revisions, `COMMIT`; failure leaves old data and version; pre-copy as today. Verify: tests for failing revision, interrupted migration (process killed mid-migration), interrupted first run.
- [x] 3.4 Damage handling through `.orig` (D3). Verify: existing damaged-database tests pass unchanged.
- [x] 3.5 Adopt v0.1.x databases (D8). Verify, parametrised over the v0.1.0 and v0.1.1 fixtures: opens with all data intact, state OK, `alembic_version` holds the baseline, `user_version` 1, no pre-copy; opening again is a no-op. Also: a legacy database plus a synthetic next revision gets stamped, copied to `scribe.pre-v1.db`, then upgraded; an unknown `alembic_version` is reported, not altered.
- [x] 3.6 Newer-data detection stays on `user_version` (header and `PRAGMA`), including a database with an `alembic_version` table. Verify: existing newer-data tests plus one with the table present.

- [x] 3.7 Migrations run automatically and only on open (D12). Verify with tests: (a) a v0.1.x fixture database plus a synthetic next revision is upgraded to the latest generation by `open()` alone, with data intact; (b) a database whose `user_version` is newer than the latest is refused with state `NEWER`, and the file's bytes are identical afterwards; (c) a failing revision leaves the original database untouched (same `user_version`, tables and data) and `open()` reports `UPGRADE_FAILED` with `problem` set; (d) a restore of an older-generation backup, and the recreation after `open(after_deletion=True)`, end at the latest generation. Also confirm by reading `services.py` and `server/run.py` that the database is opened before data requests are served, and `rg -n "alembic" src-tauri ui` has no hits.

## 4. Backup and restore

- [x] 4.1 Backups keep `manifest.schema_version` = `user_version`. Verify: a backup of a fresh database has `schema_version` 1 and restores; a v0.1.x fixture backup's manifest is read unchanged.
- [x] 4.2 `_check_schema` compares with a fresh database migrated to the backup's generation, ignoring `alembic_version` and its index (D9). Verify: both fixture backups restore and the restored database opens stamped; a backup with an added trigger or table is still refused; a newer-generation backup is refused as newer.
- [x] 4.3 Replace the test seams (D10) and delete `migrations.py`. Verify: `rg "migrations import MIGRATIONS|MIGRATIONS" src tests` has no hits.

## 5. Tests that assert on the `MIGRATIONS` tuple (the only existing tests allowed to change)

- [x] 5.1 `tests/storage/helpers.py` `opened()`: imports `MIGRATIONS` and passes it to `Database`. Changes to take a `script_location`. Reason: the tuple no longer exists.
- [x] 5.2 `tests/storage/test_database.py`: `V1`/`V2` tuples and `die_during_migration` build synthetic generations from tuples (`test_upgrade_keeps_data`, `test_failing_step_leaves_old_version`, `test_no_upgrade_without_the_copy`, `test_interrupted_migration`, `test_interrupted_first_run_leaves_no_database`); `test_a_new_database_has_the_current_schema` uses `len(MIGRATIONS)`. They now build a temporary revisions folder, and `latest_generation()`. Same assertions. The tables assertions in `test_a_new_database_has_the_current_schema` and `test_upgrade_keeps_data` now expect `alembic_version` as well: every database created through the revisions is stamped (D8, D9).
- [x] 5.3 `tests/storage/test_backup.py`: `len(MIGRATIONS)` for the expected `schema_version` and `user_version` (around lines 92 and 102) becomes `latest_generation()`.
- [x] 5.4 `tests/storage/test_restore_checks.py`: `len(MIGRATIONS) + 1` newer-backup cases, `test_older_backup_is_upgraded` and `test_failing_upgrade` (they monkeypatch `restore.MIGRATIONS` with extra steps), and `test_a_database_upgraded_a_version_at_a_time_matches_the_replay` (parametrised over `range(1, len(MIGRATIONS)+1)`). They use `latest_generation()` and a temporary revisions folder for the synthetic steps.
- [x] 5.5 Run `git diff main -- tests/storage` and confirm every changed existing test is listed above and no assertion was weakened.
- [x] 5.6 `tests/storage/test_released_format.py`: `test_fixture_statements_match_current_migrations` (compared `MIGRATIONS[0]` with the captured fixture statements) is deleted. Reason: the tuple no longer exists; `test_migrations.py::test_baseline_statements_are_verbatim` makes the same comparison against the baseline revision.

## 6. Bundle and CI

- [x] 6.1 `scripts/build_sidecar.py`: `--add-data` for the migrations folder and hidden imports (D11). Verify: `pnpm build:sidecar` on this machine, then run the frozen core with a temporary `SCRIBE_DATA_DIR`; `db/scribe.db` is at the latest generation with an `alembic_version` row.
- [x] 6.2 `ci.yml` Python job: add `uv run alembic check` after `pyright`. Verify: step passes locally; fails if a model is edited without a revision.
- [ ] 6.3 `ci.yml` bundle job smoke step: start the frozen core with a temp `SCRIBE_DATA_DIR`, wait for READY (confirm in `server/run.py` and `services.py` that the database is opened before READY; if not, wait for the file), then check with the runner's Python that `PRAGMA user_version` equals the number of files in `versions/`. Verify: step passes on both OS legs. Implemented and verified locally on Windows (negative control included). To be ticked after the bundle job passes on both OS legs on main or a manual workflow_dispatch run.

## 7. Finish

- [x] 7.1 `uv run ruff check .`, `ruff format --check .`, `pyright`, `pytest`, `alembic check`, `pnpm check` all pass.
- [ ] 7.2 Plan in `docs/plans/YYYY-MM-DD-refactor-storage-to-sqlalchemy.md` references this change id; `superpowers:verification-before-completion` evidence in the PR; `openspec validate refactor-storage-to-sqlalchemy --strict` passes; then `openspec archive refactor-storage-to-sqlalchemy`. Pending: PR evidence, the 6.3 CI run, then archive after merge.
