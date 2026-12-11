# Design

## Context

See `proposal.md` for motivation and `specs/` for behaviour.

Today the shell enforces a single instance, starts the core and restarts it, and hands the UI its endpoint. The core serves `/health` only. The UI has a thin wrapper over the updater plugin. There is no database, tray, secret storage or log file of the core's own.

Constraints: the layering and core protocol in `CLAUDE.md`; no core-to-UI event stream in this change; the core cannot currently send anything to the shell after `READY`.

Gaps between the current shell and `app-shell`:

- the restart count never resets;
- a core that never prints `READY` is never killed;
- an unrequested exit with code 0 is not restarted.

## Goals / Non-Goals

**Goals:** one owner for each behaviour; ports and fakes for every OS dependency; later changes add vendors, setup steps, tray items and data tables without reshaping this base.

**Non-Goals:** database encryption at rest; a general plugin system; a job queue or event stream.

## Layer ownership

| Behaviour | Owner | Why anything is in the shell |
|---|---|---|
| Window, close-to-hide, hidden start, single instance | Shell | Native Tauri window and plugin APIs |
| Tray icon, rendering the menu, handling clicks | Shell | Only the shell can reach the tray |
| Tray menu contents | Core | |
| Fallback tray menu when the core is not ready | Shell | The core cannot describe its own failure when it is dead |
| Core start, timeout, restart, status | Shell | It is the parent process |
| Start at login registration | Shell (plugin) | Native registration |
| Update download, verification, install | Shell (plugin) | Native updater |
| Update settings, schedule, recording block, state | Core | |
| Database, backup, restore, delete all, secrets, providers, onboarding, core logs, bundle export, open log folder | Core | |
| Pages, status display, calling shell plugins | UI | |

## Decisions

**D1. SQLite with versioned migrations**, through the standard library `sqlite3`. Main alternative to SQLite: a JSON settings file, rejected because later meeting data needs queries and transactions.

**D2. Large files sit beside the database** in the data folder; rows hold details and a path relative to that folder. Alternative: blobs in SQLite, rejected because recordings would bloat the database and every backup step.

**D3. Secrets only in the OS keyring, no plaintext fallback.** Library: `keyring`. Main alternative: calling Credential Manager and Secret Service directly, rejected as two adapters to maintain. The core accepts only the Windows Credential Manager and Secret Service backends and treats any other backend as "no credential store", so an installed plaintext backend is never picked up. The adapter sits behind a port in `scribe/core/ports.py`.

**D4. The shell stays native-only and the core decides the tray menu.** The menu is data: items with an id, a label and one of a fixed set of actions (open window, go to page, quit, retry core).

**D5. Start at login uses `tauri-plugin-autostart`.** Main alternative: writing the registry Run key and XDG autostart file from the core, rejected as duplicating the plugin. The plugin registers a flag that makes the shell start with the window hidden. The OS registration is the source of truth; the setting is not copied into the database.

**D6. Updates use the existing `tauri-plugin-updater` and the GitHub Releases feed.** Main alternative: an own downloader, rejected because it would repeat signature verification and installer handling.

**D7. How the core reaches the shell: extra stdout lines.** After `READY`, the core prints `TRAY {json}` whenever the menu changes; the shell already reads stdout. This extends the core protocol, so both sides and their tests change together.
*Alternative:* the shell polls an authenticated endpoint every few seconds. No protocol change, but constant requests and delayed updates.

**D8. Who calls the updater and autostart plugins: the UI, following the core's state.** The UI asks the core whether a check is due or an install is allowed, calls the plugin, and reports the result back. It uses `download()` then `install()` so the core can be asked again in between (recording started). Delete all uses the same route to turn off start at login. The hidden window keeps running, so scheduled checks still happen. If the core has failed, the UI still offers a manual check and install, so an update can repair a broken core; no recording can be running then.
*Alternative:* the core sends commands to the shell over D7's channel. Policy and action are closer, but it needs a two-way protocol and more Rust.

**D9. Data folder: the shell passes Tauri's per-user local data folder to the core** in `SCRIBE_DATA_DIR`, which matches where the shell's log plugin already writes. The core uses subfolders it owns (`db/`, `files/`, `logs/`) and never deletes the folder wholesale, because the webview keeps its own data there.
*Alternative:* the core works it out with `platformdirs`. Self-contained, but two places could disagree.

**D10. Migrations: numbered SQL steps tracked by `PRAGMA user_version`.** Before migrating, copy the database with SQLite's backup API; run the steps in one transaction. A higher `user_version` than known means "newer data". `PRAGMA quick_check` at startup detects damage. In either bad state the core still serves, reports the state, and opens nothing for writing.
*Alternative:* Alembic. Mature, but brings SQLAlchemy for a handful of tables.

**D11. Backup format: one `.zip`** holding a database snapshot and the files it lists, written to a temporary name and renamed when complete.
*Alternative:* a folder copy. Easier to browse and faster for large audio, but easy to leave half-copied.

**D12. Long and replaced secrets: split into chunks.** One Windows credential holds at most 1280 characters through `keyring` (measured; 1281 fails). Write the new chunks under a new generation, then switch one header entry to it, then delete the old ones. An index entry in the keyring lists stored names, so delete all works even with a damaged database. The database records only that a credential is configured, never any characters of it.
*Alternative:* one encryption key in the keyring and secrets in an encrypted file. No size limit, but conflicts with "secrets only in the credential store".

**D13. Providers: an explicit in-code registry.** Each vendor module declares kind, capabilities and credential fields, and implements a connection test behind a port. This change registers none; tests register a fake.
*Alternative:* Python entry-point plugins. Open to third parties, which nothing needs, and awkward in a PyInstaller bundle.

**D14. Onboarding: the core owns the step list and progress; the UI maps each step id to a component.**
*Alternative:* steps described fully as data and rendered generically. No UI work per step, but too rigid for later device selection.

**D15. Logging: standard `logging`; the core writes its own files** in `logs/`, with a formatter that redacts known secret values and key-like patterns, including in tracebacks. The core prunes the whole folder to 14 days and 50 MB, covering shell files too.
*Alternative:* `structlog`. Better structure, one more dependency.

**D16. Choosing save locations: add `tauri-plugin-dialog`** for backup, restore and export.
*Alternative:* the user types a path. No dependency, poor to use.

**D17. Install type: the shell passes it to the core** at startup, from Tauri's bundle type information.
*Alternative:* the core guesses from `APPIMAGE` and package queries. Fragile.

**D18. Release notes: the release workflow takes them from `CHANGELOG.md`** at build time, so they reach the update feed.
*Alternative:* GitHub's generated notes. No upkeep, but written for developers.

**D19. Restore: unpack into a staging folder, check, then swap.** The core reads the zip with the standard library, rejects entries that would land outside the staging folder, and checks the database (`quick_check`, `user_version`) and that every listed file is present. It migrates the staged copy, then renames the current `db/` and `files/` aside and the staged ones in, recording the step in a small journal so a start after an interruption can finish or undo it. A damaged database is kept; otherwise the old copy is removed after success. Restore is refused while the current data is from a newer version.
*Alternative:* import the backup's rows into the live database. No folder swap, but it turns into a merge with conflicts and cannot repair a damaged database.

## Risks / Trade-offs

Items marked *unverified* have not been checked against the library or an installed build.

- [`keyring` on Python 3.15: checked 2026-12-10] → `keyring` 25.7.0 round-tripped on Windows (Python 3.15.2) and against GNOME Keyring on Ubuntu 24.04 under WSL (`secretstorage` 3.5.0, `cryptography` 51.0.1, wheels only). With no Secret Service it selects its `fail` backend. KWallet, a locked keyring and the PyInstaller bundle were not tested.
- [PyInstaller may miss keyring backends] → Name them as hidden imports and test the built sidecar on both platforms.
- [MSI installs may be offered the NSIS update, since the workflow prefers NSIS; *unverified*] → Test an MSI upgrade; publish per-installer feed entries, or drop MSI.
- [The running sidecar may lock its file during a Windows update, *unverified*] → Stop the core before `install()`.
- [Start at login disabled in Task Manager may still read as on, *unverified*] → Test; if so, read the OS state in the plugin's place.
- [A moved AppImage breaks the login entry] → Re-register at startup when enabled.
- [Open log files cannot be deleted on Windows] → The core closes its handlers before delete all; verify the shell's log file can be removed.
- [Pattern redaction can miss an unfamiliar secret] → Register every secret value read from the keyring with the redactor; accept the remainder.
- [Secret Service may be locked or absent] → Report it as specified; no fallback.
- [With the core failed, bundle export is unavailable] → Accepted; the failed state shows the log folder path.
- [Restore needs free space for a second copy of all files] → Check space first and fail before touching current data.
- [The database and backups are not encrypted] → Accepted; they rely on the user's OS account.

## Migration Plan

There is no existing user data, so the first migration creates the schema. A bad release is fixed by publishing a higher version; an older app refuses newer data by design, and the pre-migration database copy allows manual recovery.
