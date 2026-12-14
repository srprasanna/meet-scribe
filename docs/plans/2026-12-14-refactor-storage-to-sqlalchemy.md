# Refactor storage to SQLAlchemy and Alembic: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move `scribe.storage` from stdlib `sqlite3` plus hand-written migrations to SQLAlchemy 2.1 and Alembic with no behaviour change, keeping every v0.1.0 and v0.1.1 database and backup working.

**Architecture:** The existing `_connect`/`_examine`/`_copy` discipline stays; SQLAlchemy sits on top of the same single shared connection. Alembic revisions live in `scribe/storage/migrations/` and are run in code by a small `migrator` module that owns the transaction (`BEGIN IMMEDIATE`), stamps legacy databases, and never reads an ini file. `user_version` remains the schema generation (one revision = one generation).

**Tech Stack:** Python 3.15, SQLAlchemy 2.1, Alembic, pytest, PyInstaller, GitHub Actions.

**Spec:** `openspec/changes/refactor-storage-to-sqlalchemy/` (`proposal.md`, `design.md`, `tasks.md`; `skip_specs: true`, so there are no spec deltas). Change id: `refactor-storage-to-sqlalchemy`. Decision ids D1-D12 below are from its `design.md`; task ids 1.1-7.2 from its `tasks.md`.

## Global Constraints

- No behaviour change; nothing in `scribe.core`, `scribe.server`, `ui/`, `src-tauri/` or the HTTP API changes. `ui/src/api/schema.d.ts` is not regenerated.
- `Database` public API unchanged: `open(after_deletion=False)`, `close`, `transaction()` (still yields a `sqlite3.Connection`), `snapshot(dest)`, `get`/`set`/`delete`, `locked()`, `state`, `problem`, `DataState`; plus new `session()`.
- Baseline revision executes exactly these two statements, character for character, then `PRAGMA user_version = 1`:
  `CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)` and
  `CREATE TABLE files(id INTEGER PRIMARY KEY, kind TEXT NOT NULL, path TEXT NOT NULL UNIQUE, size INTEGER NOT NULL, created_at TEXT NOT NULL, details TEXT NOT NULL)`.
- Every revision sets `PRAGMA user_version` to previous + 1. Newer-data and newer-backup detection, and `manifest.schema_version`, stay based on `user_version`.
- Migrations run only inside `Database.open()`, automatically, to the latest revision. No ini file is read at runtime; the repo-root `alembic.ini` is dev/CI only and not bundled.
- ORM models and sessions never leave `scribe.storage`; sessions are short and closed before returning. Models never create the schema. No other ORM, no async SQLAlchemy.
- Existing tests in `tests/storage` pass unchanged after every task, except tests that assert on the `MIGRATIONS` tuple; those change only in Task 4 and are the ones listed there (and in `tasks.md` 5.1-5.4).
- Never log secrets, transcript text or audio paths at INFO or above. Times stay UTC.
- Commands: `uv run pytest tests/storage -q` (storage), `uv run pytest -q` (all), `uv run ruff check . && uv run ruff format --check . && uv run pyright`.
- Commits end with `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`. Work on branch `refactor/storage-sqlalchemy`.

## Review Focus

Inputs the spec implies and no task list item names; each has a test in the owning task.

1. A v0.1.x database with a leftover hot `-journal`: must open, replay, keep data, and be stamped (Task 4).
2. `alembic_version` table present but `user_version` 0 or absent: reported `DAMAGED`, never "adopted" (Task 4).
3. Opening an adopted database a second time, and opening it with a data folder path containing spaces and non-ASCII characters on Windows: no re-stamp, no pre-copy, no URI errors (Task 4).
4. Many threads calling `get`/`set` while another takes a `snapshot`: no "recursive use of cursor", no lost writes (Task 5).
5. `set` of a value JSON cannot hold (`NaN`) still raises `ValueError` and writes nothing; `set(key, None)` then `get(key)` behaves as today (Task 5).

## File Structure

- `pyproject.toml`, `uv.lock`: add `sqlalchemy>=2.1`, `alembic`.
- `src/scribe/storage/models/__init__.py`, `base.py` (`Base`), `settings.py` (`Setting`), `files.py` (`FileRow`): typed models mirroring the two tables.
- `src/scribe/storage/migrations/` (package, replaces `migrations.py`): `env.py`, `script.py.mako`, `versions/0001_baseline.py`; temporarily `__init__.py` re-exports `MIGRATIONS` from `legacy.py` (the old file moved with `git mv`) until Task 4 deletes both.
- `src/scribe/storage/migrator.py`: runs revisions on a raw connection (below).
- `src/scribe/storage/database.py`, `restore.py`: switched over in Tasks 4-5.
- `alembic.ini` (repo root, dev/CI only).
- `tests/storage/fixtures/`, `tests/storage/revisions.py` (synthetic-revision helper), `test_released_format.py`, `test_migrations.py`, `test_alembic_open.py`, `test_restore_compat.py`, `test_database_session.py`.
- `scripts/build_sidecar.py`, `.github/workflows/ci.yml`.

---

### Task 1: Capture the released format (before any storage change)

Implements tasks.md 1.1-1.2.

**Files:**
- Create: `tests/storage/fixtures/make_fixtures.py`, `tests/storage/fixtures/README.md`, `tests/storage/fixtures/v1_migrations.py`, `tests/storage/fixtures/v0.1.0/{scribe.db,backup.zip}`, `tests/storage/fixtures/v0.1.1/{scribe.db,backup.zip}`
- Test: `tests/storage/test_released_format.py`

**Interfaces:**
- Produces: `tests/storage/fixtures/v1_migrations.py` exporting `V1_STATEMENTS: tuple[str, ...]` (the two statements, copied from `MIGRATIONS[0]` as they are now); `RELEASES = ("v0.1.0", "v0.1.1")` and `FIXTURES: Path` exported from `tests/storage/fixtures/__init__.py`. Fixture contents: settings `theme`="dark", `nested`={"a":[1,2]}, `unicode`="café"; files rows `a.flac` and `日本語.flac` (kind `recording`); `backup.zip` is made by that release's `create_backup` and holds both files.

- [ ] **Step 1: Write `make_fixtures.py <out_dir>`** that uses `scribe.storage` (whatever is on `PYTHONPATH`) to build `<out_dir>/scribe.db` (via `Database.open`, `set`, `FileStore.add`) and `<out_dir>/backup.zip` (via `create_backup`), and prints `scribe.__file__` so the source of the code is visible.
- [ ] **Step 2: Capture from each tag.** For each tag: `git worktree add ../ms-<tag> <tag>`, then `PYTHONPATH=../ms-<tag>/src uv run python tests/storage/fixtures/make_fixtures.py tests/storage/fixtures/<tag>`. Expected: the printed path is inside `../ms-<tag>`. Remove the worktrees afterwards (`git worktree remove`).
- [ ] **Step 3: Write `v1_migrations.py`** from the current `src/scribe/storage/migrations.py` statements and the README (how and from which tags the files were made, and that they are never regenerated).
- [ ] **Step 4: Write the characterization tests** in `test_released_format.py`, parametrised over `RELEASES`, run against the current code:
  - `test_fixture_database_is_generation_1`: `PRAGMA user_version` is 1, tables are exactly `{"settings", "files"}`, no `alembic_version`.
  - `test_fixture_statements_match_current_migrations`: `V1_STATEMENTS == MIGRATIONS[0]`.
  - `test_current_code_opens_the_fixture_with_its_data`: copy `scribe.db` to `tmp_path/scribe.db`, `Database(...).open()`, state `OK`, `get("nested") == {"a": [1, 2]}`, two rows in `files`.
  - `test_current_code_restores_the_fixture_backup`: `stage_restore(backup.zip, root, DataState.OK, FakeRecording())` returns a staging folder whose `db/scribe.db` opens `OK`; the zip manifest's `schema_version == 1`.
- [ ] **Step 5: Run** `uv run pytest tests/storage -q`. Expected: all pass (the new tests pass on today's code).
- [ ] **Step 6: Commit** (`test(storage): capture v0.1.0 and v0.1.1 database and backup fixtures`).

---

### Task 2: Models, baseline revision and the migrator (new code beside the old)

Implements tasks.md 2.1-2.5 and D4-D7. `Database` and `restore` are not touched.

**Files:**
- Modify: `pyproject.toml`, `uv.lock`
- Move: `git mv src/scribe/storage/migrations.py src/scribe/storage/migrations/legacy.py`
- Create: `src/scribe/storage/migrations/__init__.py` (`from scribe.storage.migrations.legacy import MIGRATIONS`, temporary), `env.py`, `script.py.mako`, `versions/0001_baseline.py`, `src/scribe/storage/migrator.py`, `src/scribe/storage/models/{__init__,base,settings,files}.py`, `alembic.ini`, `tests/storage/revisions.py`
- Test: `tests/storage/test_migrations.py`

**Interfaces:**
- Produces in `scribe.storage.migrator`:
  - `SCRIPT_LOCATION: Path` (the `migrations` package folder, via `Path(__file__).parent / "migrations"`)
  - `latest_generation(script_location: Path = SCRIPT_LOCATION) -> int` (number of revisions in the linear chain)
  - `generation_revision(generation: int, script_location: Path = SCRIPT_LOCATION) -> str` (revision id of generation n, 1-based)
  - `make_config(conn: sqlite3.Connection, script_location: Path = SCRIPT_LOCATION) -> alembic.config.Config` (in memory, `script_location` set, connection in `config.attributes["connection"]`)
  - `migrate(conn: sqlite3.Connection, script_location: Path = SCRIPT_LOCATION, target: int | None = None) -> None`: `conn` has `isolation_level=None`; does `BEGIN IMMEDIATE`; if `user_version >= 1` and no `alembic_version` table, stamps `generation_revision(user_version)` (D8) inside that transaction; upgrades to `target` generation or head; `COMMIT`. On any exception rolls back and re-raises; the connection stays open and unchanged. Alembic needs a SQLAlchemy connection: wrap the raw one with `create_engine("sqlite://", creator=lambda: conn, poolclass=StaticPool)` and make sure closing that wrapper never closes `conn`.
- Produces in `tests/storage/revisions.py`: `make_script_location(tmp_path: Path, *steps: Sequence[str]) -> Path`: a copy of the real `env.py`, `script.py.mako` and baseline plus one synthetic revision per entry of `steps` (generation 2, 3, ...), each executing its statements through `op.execute` and then `PRAGMA user_version = n`.
- Produces `Base`, `Setting(key: str PK, value: str)`, `FileRow(id: int PK, kind, path unique, size, created_at, details: str)`; `0001_baseline.py` exposes `STATEMENTS: tuple[str, str]`.

- [ ] **Step 1: Write the failing tests** in `test_migrations.py` (sqlite3 connections opened with `isolation_level=None`):
  - `test_baseline_statements_are_verbatim`: load `versions/0001_baseline.py` by path (`importlib.util.spec_from_file_location`); `STATEMENTS == V1_STATEMENTS`.
  - `test_fresh_migration_matches_the_released_schema`: `migrate` on `:memory:`; `sqlite_master` rows `(type, name, tbl_name, sql)` excluding `alembic_version` and its autoindex equal those of `fixtures/v0.1.1/scribe.db`; `user_version == 1`.
  - `test_each_revision_sets_the_next_generation`: for every `n in range(1, latest_generation(loc) + 1)` of a location from `make_script_location(tmp_path, ("CREATE TABLE t2(x)",), ("CREATE TABLE t3(x)",))`, `migrate(..., target=n)` on a fresh connection gives `user_version == n`; the chain is linear (one head).
  - `test_models_and_baseline_have_no_drift`: after `migrate`, `alembic.command.check(make_config(conn))` does not raise.
  - `test_released_database_is_stamped_and_keeps_its_data` (parametrised over `RELEASES`): copy the fixture, `migrate`; rows intact, `alembic_version` holds `generation_revision(1)`, `user_version == 1`; a second `migrate` changes nothing.
  - `test_failing_revision_rolls_back`: location with a second revision `("CREATE TABLE extra(x)", "NOT SQL")` on a copied fixture: `migrate` raises; tables, `user_version`, rows and absence of `alembic_version` are as before.
  - `test_models_match_columns`: `Setting`/`FileRow` table columns, nullability and the unique constraint on `files.path` match the fixture schema (via `sqlalchemy.inspect`).
- [ ] **Step 2: Run** `uv run pytest tests/storage/test_migrations.py -q`. Expected: FAIL (import errors).
- [ ] **Step 3: Add dependencies** (`uv add "sqlalchemy>=2.1" alembic`) and do the `git mv`. If 2.1 is not installable, use the newest 2.x and note it in the PR.
- [ ] **Step 4: Implement** the models, `env.py` (uses the connection from `config.attributes`, no engine of its own, no logging config, runs `context.run_migrations()` and leaves the transaction to `migrator`), `script.py.mako`, the baseline revision (`op.execute` of `STATEMENTS`, then `PRAGMA user_version = 1`), `migrator.py`, `tests/storage/revisions.py` and the dev-only `alembic.ini` (`script_location = src/scribe/storage/migrations`; a comment says it is for developers and CI only and that the core never reads it). `env.py` serves the CLI too: with no connection in `config.attributes` it opens `sqlite:///<name>` from `-x db=<name>` (Task 3 uses this). Stamping uses `MigrationContext.stamp` inside the `BEGIN IMMEDIATE`.
- [ ] **Step 5: Run** `uv run pytest tests/storage -q && uv run ruff check . && uv run pyright`. Expected: all pass, including every pre-existing storage test (`Database` untouched; `scribe.storage.migrations.MIGRATIONS` still importable).
- [ ] **Step 6: Commit** (`feat(storage): add SQLAlchemy models, Alembic baseline and migrator`).

---

### Task 3: Prove the CI drift check works from the command line

Implements tasks.md 6.2 (the CI half that needs only Task 2).

**Files:**
- Modify: `.github/workflows/ci.yml`, `alembic.ini`

- [ ] **Step 1: Make `uv run alembic check` work** against a throwaway file database. In the Python job add, after `pyright`: `uv run alembic -x db=ci.db upgrade head` then `uv run alembic -x db=ci.db check` (read `-x db` in `env.py` only when run from the CLI, i.e. when `config.attributes` has no `connection`). Verify locally: both commands exit 0.
- [ ] **Step 2: Prove it fails on drift.** Temporarily add a column to `Setting`, run `uv run alembic -x db=ci.db check`. Expected: non-zero exit ("New upgrade operations detected"). Revert.
- [ ] **Step 3: Run** `uv run pytest -q`. Expected: pass. **Commit** (`ci: run alembic check in the Python job`).

---

### Task 4: Cut over `Database.open`, restore and the test seam to Alembic

Implements tasks.md 3.1 (open path), 3.3, 3.5, 3.6, 3.7 (a-d), 4.1-4.3, 5.1-5.5 and D5, D7-D10, D12. One task because the injected tuple is shared by `Database`, `restore` and their tests; it cannot be half-removed. Compatibility tests are written first and fail until the code lands.

**Files:**
- Modify: `src/scribe/storage/database.py`, `src/scribe/storage/restore.py`, `tests/storage/helpers.py`, `tests/storage/test_database.py`, `tests/storage/test_backup.py`, `tests/storage/test_restore_checks.py`, `openspec/changes/refactor-storage-to-sqlalchemy/tasks.md`
- Delete: `src/scribe/storage/migrations/legacy.py`, and the re-export in `migrations/__init__.py` (leave it empty), `test_fixture_statements_match_current_migrations`
- Test: `tests/storage/test_alembic_open.py`, `tests/storage/test_restore_compat.py`

**Interfaces:**
- Consumes: `migrator.{SCRIPT_LOCATION, latest_generation, migrate}` from Task 2; `make_script_location` from `tests/storage/revisions.py`.
- Produces: `Database(path: Path | None, script_location: Path = SCRIPT_LOCATION)`; `tests/storage/helpers.opened(db_dir: Path, script_location: Path = SCRIPT_LOCATION) -> Database`; module attribute `scribe.storage.restore.SCRIPT_LOCATION` (read at call time, monkeypatchable); `_examine(path, latest: int)` unchanged signature, fed `latest_generation(script_location)`.

- [ ] **Step 1: Write failing tests in `test_alembic_open.py`** (helpers `opened`, fixtures copied to `tmp_path`):
  - `test_released_database_opens_intact_and_stamped[RELEASES]`: state `OK`, data intact, `alembic_version` = baseline id, `user_version == 1`, directory holds only `scribe.db` (no pre-copy).
  - `test_an_adopted_database_is_not_touched_on_reopen`: file bytes equal after a second `open()`.
  - `test_released_database_is_upgraded_on_open[RELEASES]`: with a gen-2 location, `open()` alone gives `user_version == 2`, data intact, `scribe.pre-v1.db` exists with `user_version` 1 and no `alembic_version`.
  - `test_newer_generation_is_refused_untouched`: a database made with a gen-2 location opened with the baseline-only location → `DataState.NEWER`, file bytes identical; also `PRAGMA user_version = 99` on a database that has `alembic_version`.
  - `test_failing_revision_reports_upgrade_failed_and_leaves_the_database`: gen-2 `("CREATE TABLE extra(x)", "NOT SQL")`: `UPGRADE_FAILED`, `problem` mentions "upgrade", `scribe.db` bytes identical to before, `set` raises `DataUnavailable`.
  - `test_unknown_alembic_revision_is_reported_not_altered`: `alembic_version` holds `"zzzz"`, `user_version` 1 → state not `OK`, bytes identical.
  - `test_alembic_version_without_a_schema_version_is_damaged` (Review Focus 2): `user_version` 0 plus an `alembic_version` table → `DAMAGED`.
  - `test_a_hot_journal_on_a_released_database_is_replayed` (Review Focus 1): copy the fixture, leave an interrupted write (as `test_database.py` does for its interrupted-write case) → `OK`, data intact, stamped.
  - `test_data_folder_with_spaces_and_non_ascii` (Review Focus 3): `tmp_path / "données média"` → creates, reopens.
  - `test_database_recreated_after_deletion_is_at_the_latest_generation`: `open(after_deletion=True)` on an empty folder with a gen-2 location → `user_version == 2`.
- [ ] **Step 2: Write failing tests in `test_restore_compat.py`**:
  - `test_released_backups_restore[RELEASES]`: `stage_restore` of `fixtures/<tag>/backup.zip` succeeds, the staged `db/scribe.db` opens `OK` stamped, files present.
  - `test_a_backup_made_now_keeps_the_manifest_meaning`: `create_backup` of a fresh database has `schema_version == 1 == user_version`, and restores (the backup now contains `alembic_version`).
  - `test_a_released_backup_is_upgraded_on_restore`: with `restore.SCRIPT_LOCATION` patched to a gen-2 location, the staged database is at generation 2.
  - `test_schema_check_ignores_alembic_version_only`: a backup with an extra table, and one with an extra trigger, are refused as invalid; one with only `alembic_version` added is accepted.
  - `test_newer_backup_is_refused`: manifest `schema_version == latest + 1`, and a database `user_version == latest + 1` under a valid manifest.
- [ ] **Step 3: Run** `uv run pytest tests/storage/test_alembic_open.py tests/storage/test_restore_compat.py -q`. Expected: FAIL.
- [ ] **Step 4: Switch `Database`** to `script_location` (D10): `open()` computes `latest = latest_generation(script_location)`, passes it to `_examine`, takes the pre-copy when `user_version < latest`, then calls `migrate(conn, script_location)` (replacing `_migrate`; `_create` also uses it). Everything else in `open`, `_examine`, `_report` is unchanged, so states and messages stay as today. Delete `_migrate` and the `Sequence` import. Unknown revision / alembic errors flow through the existing `_report` path.
- [ ] **Step 5: Switch `restore.py`**: `from scribe.storage.migrator import SCRIPT_LOCATION, latest_generation, migrate`; manifest and header checks use `latest_generation(SCRIPT_LOCATION)`; `_check_schema` migrates a fresh `:memory:` connection to `version` with `migrate(conn, SCRIPT_LOCATION, target=version)` and compares `_schema` of both after dropping rows named `alembic_version` or `sqlite_autoindex_alembic_version_1`; `_open_and_check` uses `Database(database, SCRIPT_LOCATION)`.
- [ ] **Step 6: Update the listed existing tests** (and only these; `git diff` must show no weakened assertion):
  - `tests/storage/helpers.py::opened` takes `script_location`.
  - `test_database.py`: `V1`/`V2` tuples and `die_during_migration` become `make_script_location(...)` locations; `test_a_new_database_has_the_current_schema`: `latest_generation()` replaces `len(MIGRATIONS)`. Affected: `test_upgrade_keeps_data`, `test_failing_step_leaves_old_version`, `test_no_upgrade_without_the_copy`, `test_interrupted_migration`, `test_interrupted_first_run_leaves_no_database`, `test_a_new_database_has_the_current_schema`. (For the interrupted-migration helper, the traced statement is now the failing synthetic revision's statement, still run through `sqlite3.connect`.)
  - `test_backup.py` (two uses of `len(MIGRATIONS)`) → `latest_generation()`.
  - `test_restore_checks.py`: `len(MIGRATIONS) + 1` cases → `latest_generation() + 1`; `test_older_backup_is_upgraded`, `test_failing_upgrade` patch `restore.SCRIPT_LOCATION` with a synthetic location; `test_a_database_upgraded_a_version_at_a_time_matches_the_replay` parametrised over `range(1, latest_generation(loc) + 1)` of a 3-generation synthetic location.
  - Delete `migrations/legacy.py`, empty `migrations/__init__.py`, and `test_fixture_statements_match_current_migrations` (superseded by `test_baseline_statements_are_verbatim`). Add this file to `tasks.md` 5.x as 5.6.
- [ ] **Step 7: Verify** `rg -n "MIGRATIONS" src tests` has no hits; `uv run pytest -q`; `uv run ruff check . && uv run ruff format --check . && uv run pyright`; `uv run pytest tests/server -q`. Expected: all green, including the new tests.
- [ ] **Step 8: Confirm D12 by reading** `server/services.py` (`_open_data` runs in `build_services`) and `server/run.py` (READY printed after); `rg -n -i alembic src-tauri ui` has no hits. Tick tasks 1.x, 2.x, 3.1, 3.3, 3.5-3.7, 4.x, 5.x in `tasks.md`.
- [ ] **Step 9: Commit** (`refactor(storage): migrate and restore through Alembic revisions`).

---

### Task 5: Models for settings, `session()`, damage through SQLAlchemy

Implements tasks.md 3.1 (rest), 3.2, 3.4 and D1-D3.

**Files:**
- Modify: `src/scribe/storage/database.py`
- Test: `tests/storage/test_database_session.py`

**Interfaces:**
- Consumes: `Setting` model, `migrator.migrate`.
- Produces: `Database.session() -> ContextIterator[sqlalchemy.orm.Session]` (`@contextmanager`; takes the lock; commits on exit, rolls back if the block raises; closes before returning; raises `DataUnavailable` when not `OK`; cannot be nested in `transaction()`). `transaction()` still yields `sqlite3.Connection`.

- [ ] **Step 1: Write failing tests** in `test_database_session.py`:
  - `test_session_commits_and_closes`: add a `Setting` in `session()`, read back with `get`; the session is not active afterwards.
  - `test_session_rolls_back_on_error`: raising inside leaves no row.
  - `test_session_requires_an_open_database`: on a closed database raises `DataUnavailable`.
  - `test_set_get_delete_round_trip_and_upsert`: `set("k", {"a": 1})`, `set("k", 2)` replaces; `delete` removes; `get` of a missing key is `None`.
  - `test_nan_is_refused_and_writes_nothing` (Review Focus 5): `set("k", float("nan"))` raises `ValueError`; `get("k")` is `None`. `set("n", None)` then `get("n")` is `None`.
  - `test_threads_do_not_corrupt_each_other` (Review Focus 4): 8 threads each doing 50 `set`/`get` pairs on their own keys while the main thread takes 5 `snapshot`s; all final values correct, each snapshot opens and holds consistent rows.
  - `test_damage_through_the_engine_is_reported`: a database overwritten with garbage after open, then `get` → `DataUnavailable` and `state is DataState.DAMAGED` (mirror the existing damaged-database test's setup).
- [ ] **Step 2: Run** them. Expected: FAIL (`session` missing).
- [ ] **Step 3: Implement** in `database.py`: persistent engine `create_engine("sqlite://", creator=lambda: _connect(path), poolclass=StaticPool)` created in `open()`, a `begin` event listener emitting `BEGIN`; `transaction()` takes `engine.raw_connection().driver_connection` and keeps the `BEGIN`/`COMMIT`/`ROLLBACK` text as it is; `close()` disposes the engine; `close_connection_cache()` disposes and recreates it; `get`/`set`/`delete` use a session and the `Setting` model (`set` is `sqlalchemy.dialects.sqlite.insert(...).on_conflict_do_update`, still `json.dumps(value, allow_nan=False)` first); `_is_damage` and `_watching_for_damage` unwrap `sqlalchemy.exc.DatabaseError.orig` before testing `sqlite_errorcode`.
- [ ] **Step 4: Run** `uv run pytest -q` and the lint/pyright command. Expected: all pass, including every existing storage, server and wipe test unchanged.
- [ ] **Step 5: Tick** 3.1, 3.2, 3.4 in `tasks.md`. **Commit** (`refactor(storage): read and write settings through SQLAlchemy; add session()`).

---

### Task 6: Frozen core and CI smoke

Implements tasks.md 6.1, 6.3 and D11.

**Files:**
- Modify: `scripts/build_sidecar.py`, `.github/workflows/ci.yml`

- [ ] **Step 1: Update `build_sidecar.py`**: add to the PyInstaller command `--add-data f"{ROOT/'src'/'scribe'/'storage'/'migrations'}{os.pathsep}scribe/storage/migrations"`, `--hidden-import alembic.ddl.sqlite`, `--hidden-import sqlalchemy.dialects.sqlite`.
- [ ] **Step 2: Build and run locally**: `pnpm build:sidecar`, then `SCRIBE_CORE_TOKEN=ci SCRIBE_DATA_DIR=<tmp> src-tauri/binaries/scribe-core-<triple>[.exe] < /dev/null` prints a `READY` line; `<tmp>/db/scribe.db` has `user_version` equal to the number of files in `versions/` and one `alembic_version` row. If the file is missing, fix the bundle (usually a missing data file or hidden import) before continuing.
- [ ] **Step 3: Extend the CI smoke step** in the `bundle` job: use `SCRIBE_DATA_DIR="$RUNNER_TEMP/core-data"`, keep the READY assertion, then run `python3 - "$RUNNER_TEMP/core-data/db/scribe.db"` (path as an argument, not via env) asserting `user_version == len(list(Path("src/scribe/storage/migrations/versions").glob("*.py")))` and one `alembic_version` row. Database is opened before READY (confirmed in Task 4 Step 8), so `< /dev/null` is still enough.
- [ ] **Step 3b: Verify** the workflow file parses (`uv run python -c "import yaml,sys; yaml.safe_load(open('.github/workflows/ci.yml'))"` or push the branch and watch the `bundle` job on both OS legs).
- [ ] **Step 4: Tick** 6.1-6.3. **Commit** (`build: bundle Alembic revisions into the frozen core and smoke-test the database`).

---

### Task 7: Finish

Implements tasks.md 7.1-7.2.

- [ ] **Step 1: Run the full check**: `uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest -q && uv run alembic -x db=ci.db upgrade head && uv run alembic -x db=ci.db check`, then `pnpm check`. Expected: all pass; remove `ci.db`.
- [ ] **Step 2: Confirm scope**: `git diff main --stat` shows no change under `ui/`, `src-tauri/`, `src/scribe/core/`, `src/scribe/server/` and no `schema.d.ts`; `git diff main -- tests/storage` changes to existing tests are exactly those listed in Task 4 Step 6.
- [ ] **Step 3: Validate the change**: `openspec validate refactor-storage-to-sqlalchemy --strict`. Expected: valid.
- [ ] **Step 4: Use `superpowers:verification-before-completion`**, paste its evidence in the PR, then after merge `openspec archive refactor-storage-to-sqlalchemy`.

---

## Self-Review

- **Spec coverage:** proposal bullets: dependencies/models (T2), `Database` API + `session()` (T4-T5), Alembic revisions replacing `migrations.py` (T2, T4), baseline verbatim (T2), automatic migration on open and its tests (T4 Step 1, 8), v0.1.0/v0.1.1 open/stamp/restore/manifest/newer detection/restore schema check (T1 fixtures, T4), backup-before-migrate, damage and read-only states (T4 keeps code; T5 damage test), bundle (T6), CI `alembic check` (T3) and smoke (T6), fixtures first (T1), `MIGRATIONS` tests listed (T4 Step 6). tasks.md 1.1-7.2 each map to a task above.
- **Order:** fixtures before any storage change (T1); compatibility tests precede the code they protect (T2 Step 1, T4 Steps 1-2, T5 Step 1); the old tuple stays importable until T4, so existing tests pass after T1, T2, T3, T5 untouched, and after T4 with only the listed edits.
- **Names:** `migrate`, `latest_generation`, `generation_revision`, `make_config`, `SCRIPT_LOCATION`, `make_script_location`, `Database(path, script_location)` are used consistently across tasks.
- **Known judgement calls for the executor:** how `env.py` and `migrator` hand off the `alembic_version` stamp (D8) and keep the wrapped raw connection open are left to the implementer, constrained by the tests in T2 Step 1.
