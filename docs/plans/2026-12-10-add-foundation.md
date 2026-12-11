# add-foundation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the base every later feature plugs into: secret storage, local data with backup and restore, provider registry, tray shell, onboarding, safe logs and updates.

**Architecture:** All domain behaviour is in the Python core behind ports, exposed over the existing token-protected HTTP API. The Rust shell only does native work (window, tray, supervision, plugins) and receives the tray menu from the core as `TRAY {json}` stdout lines. The UI calls the updater, autostart and dialog plugins, following state the core reports.

**Tech Stack:** Python 3.15, FastAPI, stdlib `sqlite3`/`zipfile`/`logging`, `keyring`; Tauri 2.13 with updater, process, log, single-instance, shell, autostart and dialog plugins; React 19, TypeScript 5.9, Vitest.

**Spec:** OpenSpec change `add-foundation`: `openspec/changes/add-foundation/` (`proposal.md`, `design.md`, `tasks.md`, `specs/*/spec.md`). Read the specs a task names before starting it.

Task numbers match `tasks.md`. D numbers refer to `design.md`.

## Global Constraints

- Platforms: Windows 10 (2004+), Windows 11, Linux desktops. No macOS.
- Python `>=3.15,<3.16` with `uv`; ruff; pyright strict on `src/scribe/core` and `src/scribe/providers`; TypeScript `~5.9` strict; `cargo clippy -D warnings`; no `unwrap()`.
- No test touches a real credential store, network, tray or updater. Real ones are marked `@pytest.mark.hardware` / `@pytest.mark.live`.
- OS dependencies sit behind a `Protocol` in `src/scribe/core/ports.py`. `scribe.core` imports no adapter or provider.
- No business logic in Rust. UI request and response types come only from `pnpm gen:api`; commit `ui/src/api/schema.d.ts` with the change that alters it.
- Never log secrets or tokens at any level, or transcript text and meeting file paths at INFO or above.
- Core protocol: any change updates both sides, their tests and `CLAUDE.md`.
- Values: secrets up to 16 KB; 1280 characters per credential entry; mask shows at most 4 characters, none below 12; core ready timeout 20 s; 5 restarts; count resets after 10 min ready; connection test 30 s; update check at startup and every 24 h; logs 14 days and 50 MB.
- Run `uv run pytest`, `pnpm --dir ui test` or `cargo test` (in `src-tauri/`) per task, and `pnpm check` before each commit.
- Each task's commit also ticks its box in `openspec/changes/add-foundation/tasks.md`.

## Review Focus

1. The core's stdout is closed or no longer read (CI pipes it to `head -n 1`; the shell has gone): publishing a tray menu must not crash the core. Test in 1.3.
2. The database file is missing or empty while `files/` or a pre-migration copy exists: report damage, do not create a fresh database. Test in 4.2.
3. A crash leaves a SQLite hot journal: the next start recovers and opens normally, not "damaged". Test in 4.2.
4. A secret appears escaped or URL-encoded inside another component's error: still redacted. Test in 2.2.
5. The frozen core on Linux passes its bundled `LD_LIBRARY_PATH` to `xdg-open`, which then fails: the child gets the original environment. Test in 9.1.

## File structure

```
src/scribe/core/        ports.py datadir.py tray.py registry.py providers.py
                        onboarding.py updates.py
src/scribe/secrets/     keyring_backend.py vault.py
src/scribe/storage/     database.py migrations.py files.py backup.py restore.py wipe.py
src/scribe/logs/        redact.py setup.py prune.py
src/scribe/system/      opener.py
src/scribe/diagnostics/ export.py
src/scribe/server/      app.py run.py services.py errors.py routes/{data,providers,onboarding,updates,diagnostics}.py
src-tauri/src/          lib.rs core_process.rs restart.rs tray.rs window.rs
ui/src/                 App.tsx CoreGate.tsx api/shell.ts api/updates.ts
                        pages/{Settings,Data,Providers,Updates,Diagnostics}Page.tsx
                        onboarding/{OnboardingFlow,steps}.tsx updates/useUpdates.ts
tests/                  fakes/ and one test module per source module
```

---

## 1. Dependencies and core protocol

### Task 1.1: Add dependencies and permissions

**Satisfies:** credential-vault: Secrets are kept only in the OS credential store; app-shell: Optional start at login; local-data: The user can back up their data

**Files:** Modify `pyproject.toml`, `uv.lock`, `src-tauri/Cargo.toml`, `src-tauri/capabilities/default.json`, `ui/package.json`, `pnpm-lock.yaml`.

- [ ] **Step 1:** `uv add keyring` (25.7.0 or newer).
- [ ] **Step 2:** In `src-tauri/`: `cargo add tauri-plugin-autostart@2 tauri-plugin-dialog@2`, and set `tauri = { version = "2.13.0", features = ["tray-icon"] }`.
- [ ] **Step 3:** `pnpm --dir ui add @tauri-apps/plugin-autostart @tauri-apps/plugin-dialog`.
- [ ] **Step 4:** Add `autostart:default` and `dialog:default` to the capability permissions.
- [ ] **Step 5:** Run `pnpm check`. Expected: exit 0.
- [ ] **Step 6:** Commit `chore: add foundation dependencies`.

### Task 1.2: Data folder and install type reach the core

**Satisfies:** local-data: App data lives in one place in the user's data folder; app-updates: Debian package installs are guided, not updated

**Files:** Create `src/scribe/core/datadir.py`, `src/scribe/server/services.py`, `tests/core/test_datadir.py`. Modify `src/scribe/server/{app,run}.py`, `src-tauri/src/core_process.rs`.

**Interfaces — Produces:**
- `DataPaths(root: Path)` frozen dataclass with properties `db_dir`, `database` (`db/scribe.db`), `files`, `logs`; `prepare() -> str | None` creates the folders, probes writability and returns the problem text.
- `InstallType = Literal["nsis", "msi", "appimage", "deb", "unknown"]`
- `Services` dataclass in `server/services.py`, initially `paths: DataPaths | None`, `data_problem: str | None`, `install_type: InstallType`; later tasks add fields. `build_services(env: Mapping[str, str]) -> Services`.
- `create_app(token: str, services: Services | None = None, allowed_origins=...)`. `None` is for OpenAPI generation; routes that need services return 503.
- Env: `SCRIBE_DATA_DIR`, `SCRIBE_INSTALL_TYPE`.

- [ ] **Step 1: Failing tests**

```python
def test_prepare_creates_owned_folders(tmp_path):
    paths = DataPaths(tmp_path / "data")
    assert paths.prepare() is None
    assert paths.db_dir.is_dir() and paths.files.is_dir() and paths.logs.is_dir()


def test_prepare_reports_unwritable_folder_by_name(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    problem = DataPaths(blocker / "data").prepare()
    assert problem is not None and str(blocker / "data") in problem


def test_no_data_dir_is_a_problem_not_a_temp_folder():
    services = build_services({})
    assert services.paths is None and services.data_problem is not None


def test_unknown_install_type():
    assert build_services({"SCRIBE_INSTALL_TYPE": "rpm"}).install_type == "unknown"
```

- [ ] **Step 2:** `uv run pytest tests/core/test_datadir.py`. Expected: import errors.
- [ ] **Step 3:** Implement the above; `serve()` calls `build_services(os.environ)` and passes it to `create_app`.
- [ ] **Step 4: Shell.** Add `fn install_type_name(Option<BundleType>) -> &'static str` in `core_process.rs` (`Nsis→"nsis"`, `Msi→"msi"`, `AppImage→"appimage"`, `Deb→"deb"`, else `"unknown"`) with a `#[cfg(test)]` case per arm. Set both variables on spawn, from `app.path().app_local_data_dir()` and `tauri::utils::platform::bundle_type()`. Debug builds append `dev` to the folder so development never touches installed data.
- [ ] **Step 5:** Neither `pnpm check` nor CI runs Rust tests today: add `cargo test` to the `check` script in `package.json` and to the `shell` job in `.github/workflows/ci.yml`. `pnpm check` passes.
- [ ] **Step 6:** Commit `feat: pass data folder and install type to the core`.

### Task 1.3: `TRAY` protocol line

**Satisfies:** app-shell: Tray icon and menu

**Files:** Create `src/scribe/core/tray.py`, `src-tauri/src/tray.rs`, `tests/core/test_tray.py`. Modify `server/run.py`, `server/services.py`, `core_process.rs`, `CLAUDE.md`.

**Interfaces — Produces:**
- Line format: `TRAY {"items":[{"id":str,"label":str,"action":"open"|"navigate"|"quit"|"retry","page"?:str}]}`
- Python: `TrayItem(id, label, action, page=None)`; `TrayMenu(emit: Callable[[str], None])` with `set_update(version: str | None) -> None` and `publish() -> None`. Both are thread-safe.
- Rust: `pub struct TrayModel { pub items: Vec<TrayItem> }`, `pub fn parse_menu(line: &str) -> Option<TrayModel>`.
- `Services.tray: TrayMenu`.

- [ ] **Step 1: Failing tests**

```python
def test_default_menu():
    out = []
    TrayMenu(out.append).publish()
    items = json.loads(out[0].removeprefix("TRAY "))["items"]
    assert [i["label"] for i in items] == ["Open", "Settings", "Quit"]
    assert items[1] == {
        "id": "settings",
        "label": "Settings",
        "action": "navigate",
        "page": "/settings",
    }


def test_update_adds_item_pointing_at_updates():
    out = []
    TrayMenu(out.append).set_update("0.2.0")
    items = json.loads(out[-1].removeprefix("TRAY "))["items"]
    assert {
        "id": "update",
        "label": "Update available: 0.2.0",
        "action": "navigate",
        "page": "/settings/updates",
    } in items


def test_closed_stdout_does_not_raise():  # Review Focus 1
    def broken(_line):
        raise BrokenPipeError

    TrayMenu(broken).publish()
```

```rust
#[test] fn parses_a_menu() { assert_eq!(parse_menu(r#"TRAY {"items":[{"id":"open","label":"Open","action":"open"}]}"#).map(|m| m.items.len()), Some(1)); }
#[test] fn ignores_garbage() { for l in ["TRAY nope", "TRAY {}", r#"TRAY {"items":[{"id":"x","label":"X","action":"format-disk"}]}"#, "hello"] { assert!(parse_menu(l).is_none()); } }
```

- [ ] **Step 2:** Run both test commands. Expected: FAIL.
- [ ] **Step 3:** Implement. `publish` swallows `OSError`. `run.py` calls `services.tray.publish()` after printing `READY`, with `emit` printing and flushing. `core_process.rs` stores the parsed model for 5.2.
- [ ] **Step 4:** Extend `tests/server/test_run.py` to assert the second stdout line starts with `TRAY `.
- [ ] **Step 5:** Update the protocol paragraph in `CLAUDE.md` and the docstring in `run.py` with `TRAY`, `SCRIBE_DATA_DIR` and `SCRIBE_INSTALL_TYPE`.
- [ ] **Step 6:** Tests PASS; commit `feat: core publishes the tray menu`.

## 2. Logging

### Task 2.1: Log files

**Satisfies:** diagnostics: Problems are logged locally

**Files:** Create `src/scribe/logs/setup.py`, `tests/logs/test_setup.py`. Modify `server/run.py`, `src-tauri/src/lib.rs`.

**Interfaces — Produces:** `setup_logging(logs_dir: Path | None) -> LoggingHandle`; `LoggingHandle.close() -> None`, `.reopen() -> None`. File `core.log`, rotating at 5 MB with 7 backups, `delay=True`. Line format `%(asctime)s %(levelname)s %(name)s %(message)s`.

- [ ] **Step 1: Failing tests**

```python
def test_info_is_written_and_debug_is_not(tmp_path):
    h = setup_logging(tmp_path)
    log = logging.getLogger("scribe.t")
    log.info("kept")
    log.debug("dropped")
    h.close()
    text = (tmp_path / "core.log").read_text("utf-8")
    assert "INFO scribe.t kept" in text and "dropped" not in text


def test_unwritable_log_does_not_raise(tmp_path):
    (tmp_path / "core.log").mkdir()
    h = setup_logging(tmp_path)
    logging.getLogger("scribe.t").error("still running")
    h.close()
```

- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement on the root logger at INFO, with `handleError` swallowing and `logging.raiseExceptions = False`. Pass `log_config=None` to `uvicorn.Config` so its errors use these handlers. Wrap `serve()` so an unexpected exception is logged with `log.critical(..., exc_info=True)` and re-raised.
- [ ] **Step 4:** In the shell, register `tauri_plugin_log` inside `setup` with targets stdout and `TargetKind::Folder { path: data_dir.join("logs"), file_name: Some("shell".into()) }`, `max_file_size(5_000_000)`, `RotationStrategy::KeepAll`.
- [ ] **Step 5:** `pnpm check` passes; `pnpm dev` produces `core.log` and `shell.log`. Commit `feat: write local log files`.

### Task 2.2: Redaction

**Satisfies:** diagnostics: Secrets and meeting content stay out of logs; credential-vault: Stored secrets are only ever shown masked

**Files:** Create `src/scribe/logs/redact.py`, `tests/logs/test_redact.py`. Modify `logs/setup.py`.

**Interfaces — Produces:** `Redactor` with `add_secret(value: str) -> None`, `set_private_root(path: Path) -> None`, `redact(text: str, level: int) -> str`; module instance `REDACTOR`; `private(value: object) -> object` whose `str`/`repr` is `<private>`; `setup_logging(logs_dir, redactor=REDACTOR)`.

- [ ] **Step 1: Failing tests**

```python
SECRET = 'k3y"with\\odd/chars+=='


@pytest.mark.parametrize(
    "form", [SECRET, repr(SECRET), json.dumps(SECRET), urllib.parse.quote(SECRET, safe="")]
)
def test_registered_secret_removed_in_any_form(form):  # Review Focus 4
    r = Redactor()
    r.add_secret(SECRET)
    out = r.redact(f"vendor said {form} is bad", logging.DEBUG)
    assert "k3y" not in out


@pytest.mark.parametrize(
    "text", ["Authorization: Bearer abcdef123456", "api_key=abcdef123456", "sk-abcdef123456"]
)
def test_key_patterns(text):
    assert "abcdef123456" not in Redactor().redact(text, logging.DEBUG)


def test_meeting_paths_hidden_at_info_only(tmp_path):
    r = Redactor()
    r.set_private_root(tmp_path / "files")
    msg = f"failed: {tmp_path / 'files' / 'standup.flac'}"
    assert "standup" not in r.redact(msg, logging.INFO)
    assert "standup" in r.redact(msg, logging.DEBUG)


def test_traceback_is_redacted(tmp_path):
    r = Redactor()
    r.add_secret("topsecretvalue")
    h = setup_logging(tmp_path, r)
    try:
        raise RuntimeError("bad key topsecretvalue")
    except RuntimeError:
        logging.getLogger("t").exception("boom")
    h.close()
    assert "topsecretvalue" not in (tmp_path / "core.log").read_text("utf-8")


def test_private_values_never_print():
    assert f"{private('we should ship friday')}" == "<private>"
```

- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement; a `RedactingFormatter` redacts the fully formatted record, including `exc_text`. Ignore secrets shorter than 4 characters. Match paths with either separator and doubled backslashes. `run.py` registers the core token and `paths.files`.
- [ ] **Step 4:** Tests PASS; commit `feat: redact secrets and meeting paths from logs`.

### Task 2.3: Retention

**Satisfies:** diagnostics: Logs are limited in age and size

**Files:** Create `src/scribe/logs/prune.py`, `tests/logs/test_prune.py`. Modify `logs/setup.py`.

**Interfaces — Produces:** `prune_logs(logs_dir: Path, now: float, max_age_days: int = 14, max_bytes: int = 40 * 1024 * 1024) -> None`. 40 MB leaves room for the two active 5 MB files inside the 50 MB limit.

- [ ] **Step 1: Failing tests** (set ages with `os.utime`)

```python
def test_removes_older_than_14_days(tmp_path):
    old = make(tmp_path / "shell_old.log", age_days=15)
    new = make(tmp_path / "core.log", age_days=13)
    prune_logs(tmp_path, time.time())
    assert not old.exists() and new.exists()


def test_removes_oldest_first_over_size(tmp_path):
    a, b, c = (
        make(tmp_path / n, age_days=d, size=10)
        for n, d in [("a.log", 3), ("b.log", 2), ("c.log", 1)]
    )
    prune_logs(tmp_path, time.time(), max_bytes=20)
    assert [p.exists() for p in (a, b, c)] == [False, True, True]


def test_locked_file_is_skipped(tmp_path, monkeypatch):
    make(tmp_path / "a.log", age_days=20)

    def locked(*_a, **_k):
        raise PermissionError

    monkeypatch.setattr(Path, "unlink", locked)
    prune_logs(tmp_path, time.time())
```

- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement; call it from `setup_logging`, after each rollover, and on the first record more than 24 h after the last prune (long sessions).
- [ ] **Step 4:** Tests PASS; commit `feat: limit log age and size`.

## 3. Credential vault

### Task 3.1: Credential port and keyring adapter

**Satisfies:** credential-vault: Secrets are kept only in the OS credential store; credential-vault: No insecure fallback

**Files:** Create `src/scribe/secrets/keyring_backend.py`, `tests/fakes/credentials.py`, `tests/secrets/test_keyring_backend.py`. Modify `src/scribe/core/ports.py`.

**Interfaces — Produces (in `ports.py`):**

```python
class StoreError(Exception): ...  # message is safe to show


class StoreUnavailable(StoreError): ...


class StoreLocked(StoreError): ...


class StoreAccessFailed(StoreError): ...


class CredentialBackend(Protocol):
    def problem(self) -> str | None: ...  # None when usable
    def get(self, name: str) -> str | None: ...
    def set(self, name: str, value: str) -> None: ...
    def delete(self, name: str) -> None: ...  # absent is not an error
```

- `KeyringBackend(platform: str = sys.platform, factory: Callable[[], KeyringBackendLike] | None = None)`. The default factory builds `keyring.backends.Windows.WinVaultKeyring` on `win32` and `keyring.backends.SecretService.Keyring` on Linux, never `keyring.get_keyring()`. Entry service is `MeetScribe/<name>`, username `meet-scribe`.
- `tests/fakes/credentials.py`: `FakeBackend(limit: int = 1280)` with `items: dict`, `unavailable: str | None`, `error: StoreError | None`, `fail_on_write: int | None` (1-based count of `set` calls); rejects values over `limit`.

- [ ] **Step 1: Failing tests** (factory returns a stub; no real store)

```python
def test_linux_without_secret_service():
    def none():
        raise RuntimeError("no D-Bus service")

    problem = KeyringBackend("linux", none).problem()
    assert "Secret Service" in problem and "GNOME Keyring" in problem and "KWallet" in problem


def test_windows_unavailable_message():
    def none():
        raise ImportError

    assert "Windows Credential Manager is unavailable" in KeyringBackend("win32", none).problem()


def test_locked_is_distinct():
    stub = Stub(get_raises=keyring.errors.KeyringLocked("x"))
    with pytest.raises(StoreLocked):
        KeyringBackend("linux", lambda: stub).get("n")


def test_other_errors_hide_details():
    stub = Stub(set_raises=OSError("value=hunter2hunter2"))
    with pytest.raises(StoreAccessFailed) as e:
        KeyringBackend("win32", lambda: stub).set("n", "hunter2hunter2")
    assert "hunter2" not in str(e.value) and e.value.__cause__ is None


def test_other_platform_has_no_store():
    assert KeyringBackend("darwin").problem() is not None
```

- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement. Build the backend afresh for every call so an unlock takes effect without a restart. Raise `from None`.
- [ ] **Step 4:** Tests PASS; commit `feat: add OS credential store adapter`.

### Task 3.2: Chunked storage

**Satisfies:** credential-vault: Long tokens are stored whole; credential-vault: The user can replace a stored secret

**Files:** Create `src/scribe/secrets/vault.py`, `tests/secrets/test_vault_storage.py`.

**Interfaces — Consumes:** `CredentialBackend`. **Produces:** `KeyringVault(backend, redactor=REDACTOR)` with `save(name: str, secret: str) -> None`, `read(name: str) -> str | None`; `SecretRejected(ValueError)`; `MAX_SECRET_BYTES = 16 * 1024`; `CHUNK_UNITS = 1280` (UTF-16 code units).

Layout: header entry `<name>` = `{"gen","chunks","sha256"}`; chunk entries `<name>#<gen>#<i>`; index entry `__index__` = `{name: [gen, ...]}`, itself stored in chunks. Write order: add gen to index, write chunks, switch header, delete old gen, drop it from the index. On failure delete the new gen and leave the header alone.

- [ ] **Step 1: Failing tests**

```python
@pytest.mark.parametrize("size", [1, 1280, 1281, 8192, 16384])
def test_round_trip(size):
    v = KeyringVault(FakeBackend())
    v.save("a", "x" * size)
    assert v.read("a") == "x" * size


def test_non_bmp_secret_fits_entry_limit():
    backend = FakeUtf16Backend(limit=1280)
    v = KeyringVault(backend)
    v.save("a", "𝔸" * 2000)
    assert v.read("a") == "𝔸" * 2000


@pytest.mark.parametrize("bad", ["", "x" * 16385])
def test_rejected_not_truncated(bad):
    with pytest.raises(SecretRejected):
        KeyringVault(FakeBackend()).save("a", bad)


def test_failure_at_every_write_keeps_old_value():
    for nth in range(1, 12):
        backend = FakeBackend()
        v = KeyringVault(backend)
        v.save("a", "old" * 1000)
        backend.fail_next_write(nth)
        try:
            v.save("a", "new" * 3000)
        except StoreError:
            assert v.read("a") == "old" * 1000
        else:
            assert v.read("a") == "new" * 3000


def test_damaged_chunk_is_unreadable_not_absent():
    backend = FakeBackend()
    v = KeyringVault(backend)
    v.save("a", "x" * 3000)
    del backend.items[next(k for k in backend.items if k.startswith("a#"))]
    with pytest.raises(StoreAccessFailed):
        v.read("a")
```

(`fail_next_write(n)` makes the n-th following `set` raise once. `FakeUtf16Backend` counts `len(value.encode("utf-16-le")) // 2`.)

- [ ] **Step 2:** Run; expect FAIL.
Also assert that a second `KeyringVault` over the same backend reads a saved secret (survives a restart).

- [ ] **Step 3:** Implement; guard all operations with one `threading.RLock`; call `redactor.add_secret` on every save and read. A failure while deleting the old generation does not fail the save.
- [ ] **Step 4:** Tests PASS; commit `feat: store long secrets safely`.

### Task 3.3: Vault operations and masking

**Satisfies:** credential-vault: A locked or failing credential store is reported; credential-vault: The user can remove a stored secret; credential-vault: Stored secrets are only ever shown masked

**Files:** Modify `secrets/vault.py`, `core/ports.py`, `server/services.py`. Create `tests/secrets/test_vault_ops.py`.

**Interfaces — Produces:** `Vault` Protocol in `ports.py`:

```python
class Vault(Protocol):
    def problem(self) -> str | None: ...
    def save(self, name: str, secret: str) -> None: ...
    def read(self, name: str) -> str | None: ...
    def remove(self, name: str) -> None: ...
    def remove_all(self) -> None: ...
    def masked(self, name: str) -> str | None: ...
```

`mask(secret: str) -> str` returns `"••••••••" + secret[-4:]` when `len(secret) >= 12`, else `"••••••••"`. `Services.vault: Vault`; `build_services` accepts `backend: CredentialBackend | None`.

- [ ] **Step 1: Failing tests**

```python
def test_mask_boundary():
    assert mask("abcdefghijk") == "••••••••"
    assert mask("abcdefghijkl") == "••••••••ijkl"

def test_unavailable_store_refuses_and_writes_nothing():
    backend = FakeBackend(); backend.unavailable = "no store"
    with pytest.raises(StoreUnavailable): KeyringVault(backend).save("a", "s" * 20)
    assert backend.items == {}

def test_remove_then_absent(): ...      # save, remove, read is None, no "a" entries left
def test_remove_locked_keeps_secret():  # backend.error = StoreLocked(...) -> raises; clear error -> read == original
def test_removed_outside_app_reads_none():  # delete header entry -> read("a") is None
def test_remove_all_clears_every_entry():   # two long secrets -> remove_all() -> backend.items == {}
```

Write the four commented tests as full functions asserting exactly what each comment states.

- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement. `remove` deletes the header last so a partial failure still lists the secret. `remove_all` walks the index, including leftover generations.
- [ ] **Step 4:** Tests PASS; commit `feat: add vault operations and masking`.

### Task 3.4: [hardware] Real credential stores

**Satisfies:** credential-vault: A locked or failing credential store is reported; credential-vault: Long tokens are stored whole

**Files:** Create `tests/secrets/test_real_store.py`.

- [ ] **Step 1:** Add `@pytest.mark.hardware` tests using `KeyringVault(KeyringBackend())` with names prefixed `hardware-test/`: 8 KB and 16 KB round-trip, replace, remove; remove entries in a `finally`.
- [ ] **Step 2:** Run `uv run pytest -m hardware tests/secrets` on Windows, Linux with GNOME Keyring and Linux with KWallet. Expected: PASS.
- [ ] **Step 3 (a person):** Lock the Linux keyring, run again, dismiss the unlock prompt: expect `StoreLocked`; unlock and rerun: PASS.
- [ ] **Step 4:** Record results for the PR; commit `test: cover real credential stores`. If KWallet exposes no Secret Service, stop and raise it: the specs name KWallet.

## 4. Local data

### Task 4.1: Database and migrations

**Satisfies:** local-data: Upgrades migrate data automatically

**Files:** Create `src/scribe/storage/{database,migrations}.py`, `tests/storage/test_database.py`. Modify `core/ports.py`.

**Interfaces — Produces:**
- `MIGRATIONS: tuple[tuple[str, ...], ...]` (one SQL statement per string). Migration 1: `settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)` and `files(id INTEGER PRIMARY KEY, kind TEXT NOT NULL, path TEXT NOT NULL UNIQUE, size INTEGER NOT NULL, created_at TEXT NOT NULL, details TEXT NOT NULL)`.
- `class DataState(StrEnum)`: `OK="ok"`, `UNWRITABLE="unwritable"`, `NEWER="newer"`, `DAMAGED="damaged"`, `UPGRADE_FAILED="upgradeFailed"`.
- `Database(path: Path, migrations=MIGRATIONS)` with `open() -> None` (never raises), `close()`, `state`, `problem: str | None`, `transaction()` context manager yielding `sqlite3.Connection` and raising `DataUnavailable` unless OK, `snapshot(dest: Path)`.
- In `ports.py`: `SettingsStore` Protocol: `get(key) -> Any | None`, `set(key, value)`, `delete(key)`, values JSON. `Database` implements it.
- In `ports.py`: `DataUnavailable(Exception)`.
- `Database` also accepts `path=None`, and has `mark_unwritable(problem: str)`; `build_services` uses these when there is no data folder or `prepare()` fails.
- `tests/fakes/settings.py`: `FakeSettings` (a dict).
- Test helper `opened(db_dir, migrations=MIGRATIONS) -> Database` opens `db_dir/"scribe.db"`.

Pre-migration copy: `db/scribe.pre-v<old>.db`, only when `old > 0`. Migrations and `PRAGMA user_version` run in one `BEGIN IMMEDIATE` transaction with `isolation_level=None`. Create a new database under a temporary name and rename it, so an interrupted first run never leaves an empty file. Connection uses `check_same_thread=False` behind an `RLock`.

- [ ] **Step 1: Failing tests**

```python
V1 = MIGRATIONS[:1]
def test_upgrade_keeps_data(tmp_path):
    db = opened(tmp_path, V1); db.set("k", {"a": 1}); db.close()
    db2 = opened(tmp_path, (*V1, ("CREATE TABLE extra(x)",)))
    assert db2.state is DataState.OK and db2.get("k") == {"a": 1}
    assert (tmp_path / "scribe.pre-v1.db").exists()

def test_failing_step_leaves_old_version(tmp_path):
    db = opened(tmp_path, V1); db.set("k", 1); db.close()
    bad = opened(tmp_path, (*V1, ("CREATE TABLE extra(x)", "NOT SQL")))
    assert bad.state is DataState.UPGRADE_FAILED
    again = opened(tmp_path, V1); assert again.get("k") == 1 and user_version(tmp_path) == 1

def test_interrupted_migration(tmp_path):
    # a subprocess begins the migration, runs the first statement and calls os._exit(1)
    # reopening with the same migrations ends in state OK with "k" intact and the new table present
```

Write the interrupted case in full using `subprocess.run([sys.executable, "-c", ...])`.

- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement; add `Services.db`.
- [ ] **Step 4:** Tests PASS; commit `feat: add versioned local database`.

### Task 4.2: Newer and damaged data

**Satisfies:** local-data: Data from a newer version is refused; local-data: A corrupt database is reported, never replaced

**Files:** Modify `storage/database.py`. Create `tests/storage/test_bad_states.py`.

Read `user_version` from header bytes 60–63 (big-endian) before opening, so newer data is never opened. If `scribe.db-journal` exists and the version is not newer, open read-write first so SQLite recovers. Then `PRAGMA quick_check` on a `mode=ro` connection. A missing database counts as damaged when `scribe.pre-v*.db` sits beside it or `../files/` is not empty.

- [ ] **Step 1: Failing tests**

```python
def test_newer_is_untouched(tmp_path):
    make_db(tmp_path, user_version=99)
    before = digest_tree(tmp_path)
    db = opened(tmp_path)
    assert db.state is DataState.NEWER and digest_tree(tmp_path) == before
    with pytest.raises(DataUnavailable):
        db.set("k", 1)


@pytest.mark.parametrize("content", [b"garbage" * 100, b""])
def test_damaged_is_reported_and_unchanged(tmp_path, content):
    (tmp_path / "scribe.db").write_bytes(content)
    db = opened(tmp_path)
    assert db.state is DataState.DAMAGED
    assert (tmp_path / "scribe.db").read_bytes() == content


@pytest.mark.parametrize("leftover", ["../files/meeting.flac", "scribe.pre-v1.db"])
def test_missing_database_with_leftovers_is_damaged(tmp_path, leftover):  # Review Focus 2
    db_dir = tmp_path / "db"
    db_dir.mkdir()
    (tmp_path / "files").mkdir()
    (db_dir / leftover).resolve().write_bytes(b"x")
    db = opened(db_dir)
    assert db.state is DataState.DAMAGED and not (db_dir / "scribe.db").exists()


def test_hot_journal_recovers(tmp_path):  # Review Focus 3
    # subprocess: open, BEGIN, insert many rows with PRAGMA cache_size=1, os._exit(1)
    assert opened(tmp_path).state is DataState.OK


def test_damage_found_while_running_stops_writes(tmp_path):
    db = opened(tmp_path)
    db.set("k", "v" * 10000)
    db.close_connection_cache()
    corrupt_pages_after_header(tmp_path / "scribe.db")
    with pytest.raises(DataUnavailable):
        db.get("k")
    assert db.state is DataState.DAMAGED
```

Write the helpers (`make_db`, `digest_tree`, `corrupt_pages_after_header`) and the hot-journal subprocess in the test module. `close_connection_cache()` closes and reopens the connection without re-checking.

- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement. `transaction()` turns `sqlite3.DatabaseError` for corruption (not `OperationalError` such as "locked" or "full") into state `DAMAGED`.
- [ ] **Step 4:** Tests PASS; commit `feat: refuse newer data and report damage`.

### Task 4.3: Large-file store

**Satisfies:** local-data: Large files are kept beside the database

**Files:** Create `src/scribe/storage/files.py`, `tests/storage/test_files.py`.

**Interfaces — Produces:** `FileStore(db: Database, files_dir: Path)`; `add(kind: str, name: str, source: BinaryIO, details: Mapping[str, Any] = {}) -> StoredFile`; `list() -> list[StoredFile]`; `StoredFile(id, kind, path: str, size, created_at, details, missing: bool)` with `path` relative to `files_dir`, `/`-separated; `FileSaveFailed(Exception)` whose message has no path. `Services.files`.

- [ ] **Step 1: Failing tests**

```python
def test_added_file_is_on_disk_and_listed(store):
    f = store.add("recording", "a.flac", io.BytesIO(b"abc"))
    assert (store.files_dir / f.path).read_bytes() == b"abc" and store.list()[0].size == 3


def test_removed_outside_is_missing_not_dropped(store):
    f = store.add("recording", "a.flac", io.BytesIO(b"abc"))
    (store.files_dir / f.path).unlink()
    assert [x.missing for x in store.list()] == [True]


def test_disk_full_lists_nothing(store):
    with pytest.raises(FileSaveFailed):
        store.add("recording", "a.flac", FullDisk())  # read raises OSError(ENOSPC)
    assert store.list() == [] and list(store.files_dir.rglob("*")) == []


@pytest.mark.parametrize("name", ["../x", "a/b", "C:\\x", ""])
def test_unsafe_names_rejected(store, name):
    with pytest.raises(ValueError):
        store.add("recording", name, io.BytesIO(b""))
```

- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement: write `<name>.part`, flush and `fsync`, rename, then insert. A same-named file gets a numeric suffix.
- [ ] **Step 4:** Tests PASS; commit `feat: keep large files beside the database`.

### Task 4.4: Data state in the API and UI

**Satisfies:** local-data: App data lives in one place in the user's data folder; local-data: A corrupt database is reported, never replaced

**Files:** Create `server/errors.py`, `server/routes/data.py`, `tests/server/conftest.py`, `tests/server/test_data_routes.py`, `ui/src/api/client.ts`, `ui/src/pages/DataPage.tsx`, `DataPage.test.tsx`. Modify `server/app.py`, `ui/src/App.tsx`, `ui/src/api/schema.d.ts`.

**Interfaces — Produces:**
- `GET /data` → `DataInfo{state: DataState, problem: str | None, folder: str | None}`.
- `ApiError{code: str, detail: str, missing: list[str] = []}`; `DataUnavailable` → 409 `data-unavailable`; `StoreError` → 503 `store-locked` / `store-unavailable` / `store-failed`.
- Fixture `client_with(tmp_path, **overrides) -> tuple[TestClient, Services]` (token preset, `FakeBackend`).
- UI: `useCore(): CoreClient` from `api/client.ts` (a React context that tests fill with a mocked client from `api/core.ts`).

- [ ] **Step 1: Failing tests:** `GET /data` returns `state == "ok"` with the folder; with a garbage database returns `"damaged"`; with a blocked data root returns `"unwritable"` and `problem` containing the path, and no other folder is created. A file that exists but cannot be read counts as missing in 4.3's list. UI: the `ok` state shows the folder; for each of `unwritable`, `newer`, `damaged`, the page shows an alert containing the folder; `newer` says to update the app.
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement. `App` fetches `/data` first and shows `DataPage` with the alert whenever state is not `ok`.
- [ ] **Step 4:** `pnpm gen:api`; `pnpm check` passes; commit `feat: show data state and location`.

## 5. App shell

### Task 5.1: Close to tray, quit, single instance

**Satisfies:** app-shell: Closing the window keeps the app running; app-shell: Single running instance

**Files:** Create `src-tauri/src/window.rs`. Modify `lib.rs`, `tauri.conf.json`.

**Interfaces — Produces:** `pub fn start_hidden(args: &[String]) -> bool` (true when `--autostart` is present); `pub fn show_main(app: &AppHandle)`; `pub const AUTOSTART_FLAG: &str = "--autostart"`; command `quit_app`.

- [ ] **Step 1: Failing tests**

```rust
#[test] fn hidden_only_for_autostart() {
    assert!(start_hidden(&["app".into(), "--autostart".into()]));
    assert!(!start_hidden(&["app".into()]));
}
```

- [ ] **Step 2:** `cargo test`; expect FAIL.
- [ ] **Step 3:** Implement. Set the window `"visible": false` and show it in `setup` unless `start_hidden`. On `WindowEvent::CloseRequested`, `prevent_close()` and hide. `quit_app` calls `app.exit(0)`. The single-instance callback calls `show_main` unless its args carry `--autostart`.
- [ ] **Step 4:** `cargo test` passes. In `pnpm dev`: close hides, a second launch shows the same window.
- [ ] **Step 5:** Commit `feat: keep running when the window closes`.

### Task 5.2: Tray

**Satisfies:** app-shell: Tray icon and menu

**Files:** Modify `tray.rs`, `lib.rs`, `core_process.rs`.

**Interfaces — Consumes:** `TrayModel`, `CoreStatus`. **Produces:** `pub fn menu_for(status: &CoreStatus, core: Option<&TrayModel>) -> TrayModel`; `pub fn apply(app: &AppHandle, model: &TrayModel)`; events `ui://navigate` (payload: page string).

Fallback menu: `Open`, `Settings`, `Quit`; when `Failed`, also a disabled `Meet Scribe core failed` and `Try again` (action `retry`). The core's model is used only while `Ready`.

- [ ] **Step 1: Failing tests:** `menu_for(&Ready, Some(&m)) == m`; `menu_for(&Starting, Some(&m))` labels are `["Open","Settings","Quit"]`; `menu_for(&Failed{..}, None)` contains ids `open`, `settings`, `quit`, `retry`.
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement with `TrayIconBuilder` and `tauri::menu`; rebuild on every status change and `TRAY` line. `navigate` shows the window and emits `ui://navigate`; `retry` calls 5.3's retry (stub until then). A tray creation error is logged and the app continues.
- [ ] **Step 4:** Tests pass; `pnpm dev` shows the tray. Commit `feat: add tray icon and menu`.

### Task 5.3: Supervision

**Satisfies:** app-shell: The core is restarted automatically; app-shell: Persistent core failure is clear

**Files:** Create `src-tauri/src/restart.rs`. Modify `core_process.rs`, `lib.rs`.

**Interfaces — Produces:** `RestartPolicy::default()`; `fn on_failure(&mut self, ready_for: Option<Duration>) -> Option<Duration>` (delay, or `None` to give up); `fn attempt(&self) -> u32`. `CoreStatus::Failed { reason, log_dir }`. Commands `core_status() -> CoreStatus`, `retry_core()`, `stop_core()`.

- [ ] **Step 1: Failing tests**

```rust
fn secs(s: u64) -> Duration { Duration::from_secs(s) }
#[test] fn five_restarts_then_gives_up() {
    let mut p = RestartPolicy::default();
    let delays: Vec<_> = (0..6).map(|_| p.on_failure(None)).collect();
    assert_eq!(delays, [Some(secs(2)), Some(secs(4)), Some(secs(8)), Some(secs(16)), Some(secs(16)), None]);
}
#[test] fn ten_minutes_ready_resets() {
    let mut p = RestartPolicy::default();
    for _ in 0..5 { p.on_failure(None); }
    assert_eq!(p.on_failure(Some(secs(600))), Some(secs(2)));
}
#[test] fn shorter_ready_does_not_reset() {
    let mut p = RestartPolicy::default();
    for _ in 0..5 { p.on_failure(None); }
    assert_eq!(p.on_failure(Some(secs(599))), None);
}
```

- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement. In `run_once`, kill the child if no `READY` arrives within 20 s. Any exit is a failure unless a `stopping` flag was set by `stop`/`stop_core`. `retry_core` starts a fresh supervision loop with a new policy and does nothing if one is running.
- [ ] **Step 4:** Tests and clippy pass; kill the core process in `pnpm dev` and watch it return. Commit `fix: supervise the core as specified`.

### Task 5.4: Core status in the UI

**Satisfies:** app-shell: Core status is visible; app-shell: Persistent core failure is clear

**Files:** Create `ui/src/api/shell.ts`, `ui/src/CoreGate.tsx`, `CoreGate.test.tsx`, `ui/src/pages/SettingsPage.tsx`. Modify `App.tsx`, `App.test.tsx`.

**Interfaces — Produces:** in `shell.ts`: `type CoreStatus = {state:'starting'} | {state:'ready'} | {state:'restarting', attempt:number} | {state:'failed', reason:string, logDir:string}`; `getCoreStatus()`, `onCoreStatus(cb)`, `onNavigate(cb)`, `retryCore()`, `stopCore()`, `quitApp()`. `<CoreGate>{children}</CoreGate>` renders children (inside the `useCore` provider) only when ready. Pages: `/`, `/settings`, `/settings/{data,providers,updates,diagnostics}`.

- [ ] **Step 1: Failing tests** (mock `./api/shell`): `starting` and `restarting` show their text and no children; `failed` shows `logDir`, a **Try again** button calling `retryCore` and a **Quit** button calling `quitApp`; after `ready → restarting → ready`, `getCoreEndpoint` has been called twice; a `ui://navigate` of `/settings` shows Settings; Settings contains **Quit**.
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement; subscribe to events before querying the status so none is missed. No router library: `App` holds the page string.
- [ ] **Step 4:** `pnpm check` passes; commit `feat: show core status`.

### Task 5.5: Start at login

**Satisfies:** app-shell: Optional start at login

**Files:** Modify `lib.rs`, `ui/src/api/shell.ts`, `SettingsPage.tsx`. Create `ui/src/StartAtLogin.tsx`, `StartAtLogin.test.tsx`.

**Interfaces — Produces:** `autostart: { isEnabled(): Promise<boolean>; enable(): Promise<void>; disable(): Promise<void> }` in `shell.ts`; `<StartAtLogin onResult?: (ok: boolean) => void />`.

- [ ] **Step 1: Failing tests:** toggle reflects `isEnabled()` (false by default); when `enable` rejects, an alert appears and the toggle stays off; the state is re-read when the window regains focus.
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement. Register the plugin with args `[AUTOSTART_FLAG]`. In `setup`, only when the `APPIMAGE` variable is set and the entry is enabled, call `enable()` again to refresh its path.
- [ ] **Step 4:** `pnpm check` passes; commit `feat: optional start at login`.

### Task 5.6: [hardware] Desktop behaviour

**Satisfies:** app-shell: Tray icon and menu; app-shell: Single running instance; app-shell: Optional start at login

- [ ] **Step 1 (a person):** On Windows and a Linux desktop: tray items, close and reopen, second launch, quit leaves no process, login start with no window.
- [ ] **Step 2:** On a Linux desktop without a tray (stock GNOME without the AppIndicator extension): relaunch opens the window; Settings and Quit work.
- [ ] **Step 3:** Disable the entry in Task Manager and in the Linux startup settings; reopen the app: the toggle must read off. If Task Manager's does not, fix it or file it before ticking the box (design risk).
- [ ] **Step 4:** Record results for the PR.

## 6. Backup, restore and delete

### Task 6.1: Backup

**Satisfies:** local-data: The user can back up their data

**Files:** Create `src/scribe/storage/backup.py`, `tests/storage/test_backup.py`.

**Interfaces — Produces:** `create_backup(db: Database, files: FileStore, root: Path, destination: Path) -> BackupResult(ok: bool, error: str | None, missing: list[str])`. Zip layout: `manifest.json` `{"format":1,"schema_version":int,"app_version":str,"files":[rel]}`, `db/scribe.db`, `files/<rel>`.

- [ ] **Step 1: Failing tests**

```python
def test_contains_database_and_files(env):
    env.add_file("a.flac", b"abc")
    r = env.backup(env.out / "b.zip")
    assert r.ok and set(ZipFile(env.out / "b.zip").namelist()) == {
        "manifest.json",
        "db/scribe.db",
        "files/a.flac",
    }


def test_no_secret_in_backup(env):
    env.vault.save("provider/x/key", "plainsecretvalue")
    env.backup(env.out / "b.zip")
    assert all(
        b"plainsecretvalue" not in ZipFile(env.out / "b.zip").read(n)
        for n in ZipFile(env.out / "b.zip").namelist()
    )


def test_write_failure_leaves_nothing(
    env, monkeypatch
): ...  # ZipFile.write raises OSError(ENOSPC): ok False, out dir empty
def test_existing_backup_survives_failure(
    env,
): ...  # destination already exists: bytes unchanged after failure
def test_missing_file_is_named(
    env,
): ...  # unlink a listed file: ok False, missing == ["a.flac"], no zip
def test_destination_inside_data_folder(
    env,
): ...  # env.root / "b.zip": ok False, error mentions another place
```

Write the commented tests in full.

- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement. Hold the database lock for the whole backup; snapshot with the SQLite backup API; write to `<destination>.partial` and `os.replace`. Store audio uncompressed.
- [ ] **Step 4:** Tests PASS; commit `feat: back up user data`.

### Task 6.2: Restore checks and staging

**Satisfies:** local-data: The user can restore a backup

**Files:** Create `src/scribe/storage/restore.py`, `tests/storage/test_restore_checks.py`, `tests/fakes/recording.py`. Modify `core/ports.py`.

**Interfaces — Produces:** `RecordingState` Protocol: `is_recording() -> bool`; `NeverRecording` (production default, in `core/ports.py`); `FakeRecording(active: bool = False)`; `Services.recording`. `stage_restore(source: Path, root: Path, db_state: DataState, recording: RecordingState) -> Path` (staging dir `root/restore-staging`, holding `db/` and `files/`), raising `RestoreRefused(message)`.

- [ ] **Step 1: Failing tests:** each of these raises `RestoreRefused` and leaves `digest_tree(root / "db")` and `root / "files"` unchanged and no staging dir: a non-zip; a zip without `manifest.json`; a listed file absent from the zip; `schema_version` above `len(MIGRATIONS)`; an entry named `../evil` or `files/../../evil`; a damaged `db/scribe.db`; `FakeRecording(active=True)` (message mentions the recording); `db_state=NEWER`; `shutil.disk_usage` patched to 0 free. Plus: a v1 backup staged with two migrations has `user_version == 2`.
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement in that check order, extracting entry by entry only after all names pass.
- [ ] **Step 4:** Tests PASS; commit `feat: validate and stage backups`.

### Task 6.3: Restore swap

**Satisfies:** local-data: The user can restore a backup

**Files:** Modify `storage/restore.py`, `server/services.py`. Create `tests/storage/test_restore_swap.py`.

**Interfaces — Produces:** `swap_in(root: Path, keep_damaged: bool, step: Callable[[str], None] = lambda _: None) -> None`; `recover_restore(root: Path) -> None`; `SWAP_STEPS = ("journal", "db-aside", "files-aside", "db-in", "files-in", "commit", "cleanup")`; `step(name)` is called after each. `restore(services, source) -> None` closes the database, stages, swaps, reopens.

Journal `root/restore.journal` (written atomically): `{"phase": "swapping" | "swapped", "keep_damaged": bool}`. Recovery: `swapping` → for `db` and `files`, if `<name>.old` exists, remove `<name>` and rename it back; `swapped` → finish cleanup. Always remove a leftover staging dir. A damaged old `db` becomes `db.damaged-<YYYYmmddHHMMSS>`.

- [ ] **Step 1: Failing tests**

```python
@pytest.mark.parametrize("stop_at", SWAP_STEPS)
def test_interruption_never_mixes(stop_at, staged_env):
    def crash(name):
        if name == stop_at:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        swap_in(staged_env.root, False, crash)
    recover_restore(staged_env.root)
    assert staged_env.contents() in (staged_env.OLD, staged_env.NEW)
    assert not (staged_env.root / "restore.journal").exists()


def test_damaged_database_kept_aside(
    damaged_env,
): ...  # after swap_in(keep_damaged=True) one db.damaged-* holds the original bytes
```

(`contents()` returns the `settings` rows and every file's bytes.)

- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement; `build_services` calls `recover_restore` before opening the database.
- [ ] **Step 4:** Tests PASS; commit `feat: restore backups atomically`.

### Task 6.4: Delete all

**Satisfies:** local-data: The user can delete all app data

**Files:** Create `src/scribe/storage/wipe.py`, `tests/storage/test_wipe.py`.

**Interfaces — Consumes:** `Services.logging: LoggingHandle` (add the field, set from `setup_logging`). **Produces:** `delete_all(services: Services) -> DeleteResult(ok: bool, remaining: list[str], credentials_remain: bool)`. Owned items under the root: `db`, `db.damaged-*`, `db.old`, `files`, `files.old`, `logs`, `restore-staging`, `restore.journal`. Nothing else (the webview's data lives there).

- [ ] **Step 1: Failing tests:** success leaves no owned item except recreated empty folders and a fresh database with no settings, `backend.items == {}`, and a sibling `EBWebView` folder is untouched; `Path.unlink` raising `PermissionError` for one file → `ok False`, that relative name in `remaining`; a locked backend → `credentials_remain True`, `ok False`, other data still deleted; works when the database state is `DAMAGED`.
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement: vault first, then close database and log handlers, remove item by item continuing past errors, `paths.prepare()`, reopen both in place and reset the tray update item. The core does not exit.
- [ ] **Step 4:** Tests PASS; commit `feat: delete all app data`.

### Task 6.5: Backup, restore and delete in the app

**Satisfies:** local-data: The user can back up their data; local-data: The user can restore a backup; local-data: The user can delete all app data

**Files:** Modify `server/routes/data.py`, `ui/src/api/shell.ts`, `DataPage.tsx` and tests, `schema.d.ts`.

**Interfaces — Produces:** `POST /data/backup {destination}` → `BackupResult`; `POST /data/restore {source}` → `{ok, error}`; `POST /data/delete {confirm: Literal[True]}` → `DeleteResult`. `shell.ts`: `pickSave(defaultName): Promise<string | null>`, `pickOpen(): Promise<string | null>`.

- [ ] **Step 1: Failing tests:** route tests for each happy path and for `confirm: false` → 422 with nothing deleted. UI: cancelled picker or confirmation makes no request; delete confirmation text includes "cannot be undone"; after a successful delete `autostart.disable` is called and the app reloads; `remaining` and `credentials_remain` are listed; missing files are named; restore is offered when state is `damaged`.
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement; confirmations are in-page dialogs, not `window.confirm`.
- [ ] **Step 4:** `pnpm gen:api`; `pnpm check` passes; commit `feat: manage data from settings`.

## 7. Provider registry

### Task 7.1: Declarations and registry

**Satisfies:** provider-registry: Vendors are listed by provider kind

**Files:** Create `src/scribe/core/registry.py`, `tests/core/test_registry.py`, `tests/fakes/vendor.py`. Modify `core/ports.py`, `providers/__init__.py`.

**Interfaces — Produces:**

```python
# ports.py
class CredentialsRejected(Exception): ...


class VendorUnreachable(Exception): ...


class VendorFailed(Exception): ...


class ConnectionTester(Protocol):
    def test(self, credentials: Mapping[str, str], timeout: float) -> None: ...


# registry.py
class ProviderKind(StrEnum):
    TRANSCRIPTION = "transcription"
    LLM = "llm"


@dataclass(frozen=True)
class CredentialField:
    id: str
    label: str
    secret: bool = True
    required: bool = True


@dataclass(frozen=True)
class VendorDeclaration:
    id: str
    name: str
    kind: ProviderKind
    capabilities: tuple[str, ...]
    fields: tuple[CredentialField, ...]
    tester: ConnectionTester


class ProviderRegistry:
    def __init__(self, declarations: Iterable[VendorDeclaration]) -> None: ...
    def vendors(self, kind: ProviderKind) -> list[VendorDeclaration]: ...
    def get(self, vendor_id: str) -> VendorDeclaration | None: ...
```

`providers.BUILTIN_VENDORS: tuple[VendorDeclaration, ...] = ()`. `FakeTester(outcome: Exception | None = None, delay: float = 0)` records `calls`; `fake_vendor(**overrides) -> VendorDeclaration` (id `fake-llm`, field `api_key`).

- [ ] **Step 1: Failing tests:** empty id, id not matching `[a-z0-9-]+`, empty name, no fields, duplicate field ids and a duplicate vendor id are each skipped while a valid vendor is still listed; `vendors(TRANSCRIPTION) == []` when none; `BUILTIN_VENDORS == ()`.
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement; log a warning naming a skipped vendor.
- [ ] **Step 4:** Tests PASS; commit `feat: add provider registry`.

### Task 7.2: Save, replace and remove credentials

**Satisfies:** provider-registry: The user can add a vendor's credentials; provider-registry: The user can replace and remove a vendor's credentials

**Files:** Create `src/scribe/core/providers.py`, `tests/core/test_providers.py`. Modify `server/errors.py`.

**Interfaces — Consumes:** `Vault`, `SettingsStore`, `ProviderRegistry`. **Produces:** `ProviderService(registry, vault, settings)`: `save(vendor_id, values: Mapping[str, str]) -> None`, `remove(vendor_id) -> None`, `ConnectionResult(status: Literal["ok","rejected","unreachable","vendorError","unreadable"], message: str)`, `status(vendor_id) -> VendorStatus(configured: bool, values: dict[str, str], masked: dict[str, str | None], test: ConnectionResult | None)`; `MissingFields(fields: list[str])`; `UnknownVendor`. Secret names `provider/<vendor>/<field>`; settings key `providers.<vendor>`.

- [ ] **Step 1: Failing tests:** missing required value → `MissingFields(["api_key"])`, nothing written; with two secret fields and the second write failing, a new vendor stays unconfigured with no entries and an existing one keeps both old values; `FakeTester.calls == []` after save; replace clears `test`; remove deletes secrets and settings; failing removal leaves `configured True`; secret deleted outside → `configured False`; locked store → `configured True`, `masked == {"api_key": None}`.
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement; read previous values before writing and restore them on failure. Never store a secret field in settings.
- [ ] **Step 4:** In `errors.py`, override the `RequestValidationError` handler to drop `input` and `ctx`; add a test posting a malformed body containing `"hunter2hunter2"` and asserting it is not in the response.
- [ ] **Step 5:** Tests PASS; commit `feat: manage vendor credentials`.

### Task 7.3: Connection test

**Satisfies:** provider-registry: The user can test a connection

**Files:** Modify `core/providers.py`. Create `tests/core/test_connection.py`.

**Interfaces — Produces:** `ProviderService.test(vendor_id) -> ConnectionResult`; constructor gains `timeout: float = 30.0`.

- [ ] **Step 1: Failing tests:** one per outcome (`None`, `CredentialsRejected`, `VendorUnreachable`, `VendorFailed`, any other exception → `vendorError`); `FakeTester(delay=1)` with `timeout=0.05` → `unreachable`; locked vault → `unreadable` and `calls == []`; after every failure the secret is unchanged; messages never contain the credential even when the exception text does.
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement: run the tester in a daemon thread and stop waiting at `timeout`. Messages are fixed strings, never the exception's.
- [ ] **Step 4:** Tests PASS; commit `feat: test vendor connections`.

### Task 7.4: Providers page

**Satisfies:** provider-registry: Vendors are listed by provider kind; provider-registry: The user can test a connection; credential-vault: Stored secrets are only ever shown masked

**Files:** Create `server/routes/providers.py`, `tests/server/test_provider_routes.py`, `ui/src/pages/ProvidersPage.tsx` and test. Modify `providers/__init__.py`, `services.py`, `schema.d.ts`.

**Interfaces — Produces:** `GET /providers` → `{kinds: [{kind, vendors: [{id, name, capabilities, fields, configured, values, masked, test}]}]}`; `PUT /providers/{id}/credentials {values: dict[str, SecretStr]}` (422 `missing-fields`); `DELETE /providers/{id}/credentials`; `POST /providers/{id}/test` → `ConnectionResult`; `GET /credential-store` → `{usable: bool, problem: str | None}`.

- [ ] **Step 1: Failing tests:** route test saving a key then asserting the key string appears in no response body; unknown vendor → 404; with an unavailable backend, `GET /data` and `GET /providers` still succeed and saving a key returns 503. UI: both kinds show "No providers available yet"; a fake vendor shows capabilities and a password field per secret; a configured one shows the mask and has no reveal or copy control; each test status renders its message; the field is cleared after save.
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement. Document in the `providers` docstring: add `providers/<kind>/<vendor>.py`, declare a `VendorDeclaration`, append it to `BUILTIN_VENDORS`, import the SDK only there.
- [ ] **Step 4:** `pnpm gen:api`; `pnpm check` passes; commit `feat: add providers settings`.

## 8. Onboarding

### Task 8.1: Steps and progress

**Satisfies:** onboarding: Setup is offered on first run; onboarding: The user can skip and resume; onboarding: Later features can add steps

**Files:** Create `src/scribe/core/onboarding.py`, `tests/core/test_onboarding.py`.

**Interfaces — Produces:** `OnboardingStep(id: str, order: int)`; `FOUNDATION_STEPS = (("credential-store",10), ("start-at-login",20), ("update-checks",30))` as `OnboardingStep`s; `Onboarding(settings: SettingsStore, steps=FOUNDATION_STEPS)` with `view() -> OnboardingView(open: bool, current: str | None, new_steps: list[str], steps: list[StepView(id, status: "pending"|"done"|"skipped")])`, `record(step_id, status: "done"|"skipped")`, `leave()`.

State (settings key `onboarding`): `statuses: dict`, `closed_with: list[str] | None`. `open` is `closed_with is None`; it closes on `leave()` or when no step is pending. `current` is the first pending step while open, otherwise the first step not `done`. `new_steps` are those in neither `closed_with` nor `statuses`. Unavailable data → `open False`.

- [ ] **Step 1: Failing tests**

```python
def test_first_run():
    v = Onboarding(FakeSettings()).view()
    assert v.open and v.current == "credential-store" and v.new_steps == []


def test_quit_during_setup_resumes_at_first_untouched():
    s = FakeSettings()
    o = Onboarding(s)
    o.record("credential-store", "done")
    o.record("start-at-login", "skipped")
    assert Onboarding(s).view().current == "update-checks"


def test_leave_then_resume_goes_to_first_not_done():
    s = FakeSettings()
    o = Onboarding(s)
    o.record("credential-store", "skipped")
    o.leave()
    v = Onboarding(s).view()
    assert not v.open and v.current == "credential-store"
    assert v.steps[0].status == "skipped"


def test_added_step_is_announced_not_forced():
    s = FakeSettings()
    Onboarding(s).leave()
    more = (*FOUNDATION_STEPS, OnboardingStep("devices", 15))
    v = Onboarding(s, more).view()
    assert not v.open and v.new_steps == ["devices"] and [x.id for x in v.steps][1] == "devices"


def test_unknown_step_rejected():
    with pytest.raises(KeyError):
        Onboarding(FakeSettings()).record("nope", "done")
```

- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Tests PASS; commit `feat: track setup progress`.

### Task 8.2: Setup flow

**Satisfies:** onboarding: Setup is offered on first run; onboarding: The user can skip and resume; onboarding: Later features can add steps

**Files:** Create `server/routes/onboarding.py`, route tests, `ui/src/onboarding/OnboardingFlow.tsx`, `steps.tsx`, test. Modify `App.tsx`, `SettingsPage.tsx`, `schema.d.ts`.

**Interfaces — Produces:** `GET /onboarding` → `OnboardingView`; `POST /onboarding/steps/{id} {status}`; `POST /onboarding/leave`. `STEP_COMPONENTS: Record<string, (p: {done(): void}) => JSX.Element>` in `steps.tsx`.

- [ ] **Step 1: Failing tests:** `open` view renders the flow at `current`; **Skip** posts `skipped` and advances; **Leave setup** posts leave and shows the app; closed view does not render the flow; Settings has **Resume setup**; non-empty `new_steps` shows a notice while the app stays usable; a step id with no component is passed over.
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement; add a comment in `steps.tsx` and `core/onboarding.py` saying a later change adds a step in both places.
- [ ] **Step 4:** `pnpm gen:api`; `pnpm check` passes; commit `feat: add first-run setup`.

### Task 8.3: Foundation steps

**Satisfies:** onboarding: Foundation setup steps

**Files:** Modify `ui/src/onboarding/steps.tsx` and test.

**Interfaces — Consumes:** `GET /credential-store`, `<StartAtLogin>`. The update step writes `PUT /updates/settings` from 10.1; until then it is built against a mocked client.

- [ ] **Step 1:** Add `PUT /updates/settings {auto_check: bool}` and `core/updates.py` with only `UpdateSettings(settings).auto_check: bool` (default `True`) and `set_auto_check`, with a route test; `pnpm gen:api`.
- [ ] **Step 2: Failing UI tests:** usable store shows "Keys can be stored safely"; unusable shows `problem`, **Check again** refetches, and **Continue** is still enabled; start at login is off unless chosen and a rejected `enable` shows the error without posting `done`; update checks default on and unchecking sends `auto_check: false`.
- [ ] **Step 3:** Implement the three components.
- [ ] **Step 4:** `pnpm check` passes; commit `feat: add foundation setup steps`.

## 9. Diagnostics export

### Task 9.1: Open the log folder

**Satisfies:** diagnostics: The user can open the log folder

**Files:** Create `src/scribe/system/opener.py`, `tests/system/test_opener.py`, `server/routes/diagnostics.py`. Modify `core/ports.py`.

**Interfaces — Produces:** `FolderOpener` Protocol `open(path: Path) -> None` (raises `OSError`); `SystemFolderOpener(platform=sys.platform, run=subprocess.run, startfile=getattr(os, "startfile", None), env=os.environ)`; `POST /diagnostics/open-logs` → `{opened: bool, path: str}`.

- [ ] **Step 1: Failing tests**

```python
def test_windows_uses_startfile(tmp_path):
    seen = []; SystemFolderOpener("win32", startfile=seen.append).open(tmp_path); assert seen == [tmp_path]

def test_linux_restores_library_path(tmp_path):                # Review Focus 5
    calls = []
    env = {"LD_LIBRARY_PATH": "/tmp/_MEI1", "LD_LIBRARY_PATH_ORIG": "/usr/lib/x", "HOME": "/h"}
    SystemFolderOpener("linux", run=lambda *a, **k: calls.append((a, k)), env=env).open(tmp_path)
    args, kwargs = calls[0]
    assert args[0] == ["xdg-open", str(tmp_path)] and kwargs["env"]["LD_LIBRARY_PATH"] == "/usr/lib/x" and kwargs["check"]

def test_failure_returns_path(client):   # opener raising OSError -> {"opened": False, "path": <logs dir>}
```

Without `LD_LIBRARY_PATH_ORIG`, `LD_LIBRARY_PATH` is removed; add that case.

- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement with `timeout=10`, converting `subprocess` errors to `OSError`.
- [ ] **Step 4:** Tests PASS; commit `feat: open the log folder`.

### Task 9.2: Diagnostics bundle

**Satisfies:** diagnostics: The user can export a diagnostics bundle

**Files:** Create `src/scribe/diagnostics/export.py`, `tests/diagnostics/test_export.py`.

**Interfaces — Produces:** `export_bundle(logs_dir: Path, destination: Path, info: Mapping[str, str], redactor: Redactor, home: Path) -> None` (raises `OSError`). `POST /diagnostics/export {destination, core_status}` → `{ok, error}`. `info` keys: `app_version`, `os`, `install_type`, `core_status`.

Level is read from core lines (`date time LEVEL name`) and shell lines `^\[date\]\[time\](\[target\])?\[LEVEL\]`; DEBUG/TRACE lines and their continuation lines are dropped.

- [ ] **Step 1: Failing tests:** bundle holds only `info.json` and `logs/*`; DEBUG lines of both formats and a following traceback line are absent, INFO kept; the home path in forward-slash, backslash and doubled-backslash forms becomes `<home>` (any letter case on Windows); a registered secret is absent; a write failure raises and leaves neither destination nor `.partial`.
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement; read logs with `errors="replace"`, write `.partial` then `os.replace`.
- [ ] **Step 4:** Tests PASS; commit `feat: export diagnostics`.

### Task 9.3: Diagnostics page and no telemetry

**Satisfies:** diagnostics: The user can open the log folder; diagnostics: The user can export a diagnostics bundle; diagnostics: No telemetry or usage analytics

**Files:** Create `ui/src/pages/DiagnosticsPage.tsx` and test, `tests/server/test_no_network.py`. Modify `README.md`, `schema.d.ts`.

- [ ] **Step 1: Failing tests:** UI: **Open log folder** shows the path when `opened` is false; export uses `pickSave`, passes the current core status, reports success or failure. Core: patch `socket.socket.connect` to fail on any non-loopback address, then build services, `GET /data`, `GET /providers`, record an onboarding step and change update settings: all succeed.
- [ ] **Step 2:** Run; the UI tests FAIL.
- [ ] **Step 3:** Implement; add to `README.md`: "Meet Scribe collects no telemetry, usage analytics or crash reports."
- [ ] **Step 4:** `pnpm gen:api`; `pnpm check` passes; commit `feat: add diagnostics settings`.

## 10. App updates

### Task 10.1: Update policy

**Satisfies:** app-updates: Automatic update checks; app-updates: Never interrupt a recording

**Files:** Modify `core/updates.py` (replaces 8.3's `UpdateSettings`), `server/routes/updates.py`, `services.py`. Create `tests/core/test_updates.py`.

**Interfaces — Produces:** `UpdateService(settings, recording: RecordingState, install_type: InstallType, tray: TrayMenu, clock: Callable[[], datetime])` with `view() -> UpdatesView(auto_check, check_due, last_success: datetime | None, install_type, self_updating, install_allowed, blocked_reason: str | None, available: AvailableUpdate(version, notes: str | None) | None)`, `set_auto_check(bool)`, `record_result(ok: bool, available: AvailableUpdate | None)`. `GET /updates`, `PUT /updates/settings`, `POST /updates/result`.

Due when `auto_check` and no attempt yet this launch or the last was 24 h ago. Unreadable settings → `check_due False`. `self_updating` for `nsis`, `msi`, `appimage`. `install_allowed = self_updating and not recording`.

- [ ] **Step 1: Failing tests:** due at start; not due 23 h after an attempt, due at 24 h; off → never due; unreadable settings → not due; a failed result keeps `last_success` and `available`; a successful `None` clears `available` and the tray item; success persists `last_success` across a new service; recording → not allowed with a reason; `deb` and `unknown` → not self-updating.
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** `pnpm gen:api`; tests PASS; commit `feat: decide when to check and install updates`.

### Task 10.2: Checking and telling

**Satisfies:** app-updates: Automatic update checks; app-updates: Checking on demand; app-updates: The user is told what changed

**Files:** Create `ui/src/updates/useUpdates.ts`, `ui/src/pages/UpdatesPage.tsx` and tests. Modify `api/updates.ts`, `App.tsx`, `CoreGate.tsx`.

**Interfaces — Produces:** `useUpdates(): { view, status: 'idle'|'checking'|'upToDate'|'available'|'failed', update: Update | null, checkNow(): Promise<void> }`. It polls `GET /updates` every 15 minutes and checks when `check_due`.

- [ ] **Step 1: Failing tests** (mock `api/updates`): automatic failure raises no alert and posts `ok: false`; manual check shows "up to date", the version, or "check failed"; empty `body` shows "No release notes were provided"; the result is posted so the tray updates; notes render as plain text; with the core `failed`, `CoreGate` still offers **Check for updates**; an available update shows a notice in the main window; the page shows when a check last succeeded.
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement; mount the hook once in `App` so checks run while the window is hidden.
- [ ] **Step 4:** `pnpm check` passes; commit `feat: check for updates`.

### Task 10.3: Installing

**Satisfies:** app-updates: Installing requires consent; app-updates: A failed update leaves the app usable; app-updates: Debian package installs are guided, not updated; app-updates: Never interrupt a recording

**Files:** Modify `api/updates.ts`, `UpdatesPage.tsx`, `CoreGate.tsx` and tests.

**Interfaces — Produces:** `downloadUpdate(update, onEvent?)`, `installAndRelaunch(update)` (calls `stopCore()`, `install()`, `relaunch()`; on any error calls `retryCore()` and rethrows). `downloadAndInstall` is removed. `RELEASES_URL = "https://github.com/srprasanna/meet-scribe/releases/latest"`.

- [ ] **Step 1: Failing tests:** nothing downloads before **Install** is clicked; **Later** leaves the update listed; order is download → `GET /updates` → install; if that second answer is not allowed, install is not called and the user is asked again once allowed; a rejected download (network or signature) shows the failure and offers retry; a rejected install calls `retryCore`; an AppImage write error also shows `RELEASES_URL`; `deb` shows version, notes, the link and `sudo apt install ./<file>.deb` with no **Install** button; recording disables **Install** and shows `blocked_reason`; with a failed core, install works without calling `/updates`.
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement. For `unknown` install type show the link only.
- [ ] **Step 4:** `pnpm check` passes; commit `feat: install updates with consent`.

### Task 10.4: Release notes

**Satisfies:** app-updates: The user is told what changed

**Files:** Create `CHANGELOG.md`, `scripts/release_notes.py`, `tests/test_release_notes.py`. Modify `.github/workflows/release.yml`.

**Interfaces — Produces:** `release_notes(changelog: str, version: str) -> str`: the body under `## <version>`, raising `ValueError` if absent or empty.

- [ ] **Step 1: Failing tests:** returns only that version's section; `0.1.0` does not match `0.1.01`; missing section raises.
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement, with `python scripts/release_notes.py <version>` printing the section; add a `## 0.1.0` entry; add a workflow step that writes it to a step output and pass it as `releaseBody` to `tauri-action`.
- [ ] **Step 4:** Tests PASS; commit `ci: publish release notes`.
- [ ] **Step 5 (needs the user's go-ahead, because it pushes a tag):** push a test tag and confirm the draft release's `latest.json` has the notes.

## 11. Integration on built installers

These need real machines or a published release. Ask before pushing tags or publishing anything.

### Task 11.1: [hardware] Packaged core

**Satisfies:** credential-vault: Secrets are kept only in the OS credential store

- [ ] **Step 1:** In `scripts/build_sidecar.py` add `--hidden-import keyring.backends.Windows` on Windows, `--hidden-import keyring.backends.SecretService --collect-submodules secretstorage` on Linux, and `--collect-submodules win32ctypes` on Windows.
- [ ] **Step 2:** `pnpm build` on both. In the installed app, `GET /credential-store` reports usable (setup step shows it), and saving then reading a credential works (use a temporary build that registers the fake vendor; do not commit it).
- [ ] **Step 3:** Commit `build: bundle keyring backends`.

### Task 11.2: [live] Upgrades

**Satisfies:** app-updates: Installing requires consent; local-data: Upgrades migrate data automatically

- [ ] **Step 1:** Publish two test versions. Upgrade NSIS, MSI and AppImage installs.
- [ ] **Step 2:** Confirm same installer type (no second entry in Installed apps), restart on the new version, data kept, no "file in use" from `scribe-core`.
- [ ] **Step 3:** If MSI receives the NSIS installer (`updaterJsonPreferNsis`), or the core locks its file, fix it, or raise it with the user before ticking the box.

### Task 11.3: [live] Update failures

**Satisfies:** app-updates: A failed update leaves the app usable; app-updates: Debian package installs are guided, not updated

- [ ] **Step 1:** `.deb` guidance; tampered signature; network cut mid-download; AppImage in a read-only folder; cancelled Windows installer. In each, the installed version still starts.
- [ ] **Step 2:** Record results for the PR.

### Task 11.4: [hardware] Installed behaviour

**Satisfies:** local-data: The user can delete all app data; diagnostics: Problems are logged locally; diagnostics: No telemetry or usage analytics

- [ ] **Step 1:** Check data and log locations on both platforms (`%LOCALAPPDATA%\com.srprasanna.meetscribe`, `$XDG_DATA_HOME` or `~/.local/share` equivalent).
- [ ] **Step 2:** Delete all with the app running, including `shell.log` on Windows.
- [ ] **Step 3:** With update checks off, watch connections (Resource Monitor / `ss -tp`): none leave the machine.

### Task 11.5: Verification and PR

**Satisfies:** all requirements of `add-foundation`

- [ ] **Step 1:** Run `pnpm check` and `openspec validate add-foundation --strict`. Expected: both exit 0.
- [ ] **Step 2:** Use `superpowers:verification-before-completion`; put the output and the hardware and live results in the PR.
- [ ] **Step 3:** After merge approval, `openspec archive add-foundation`.
