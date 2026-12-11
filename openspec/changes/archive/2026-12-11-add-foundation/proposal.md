# Proposal

## Why

Every later change (calendars, capture, transcription, insights) needs the same base: somewhere safe to keep the user's own API keys and OAuth tokens, a local store for the app's own data that survives upgrades, a uniform way to add bring-your-own-key vendors, an always-available desktop presence, a guided first-run setup that later features extend, logs that never leak meeting content, and a way to ship fixes to installed copies. Today the app only proves that the shell can start the core. Building this base first means each feature plugs into one set of rules instead of inventing its own secret handling, setup flow and logging, which is where a desktop app that holds third-party keys usually leaks them.

## What Changes

- **App shell:** tray icon with a menu (open, settings, quit; later changes add items), main window, a single running instance, optional start at login (off by default), and a visible status for the core, including automatic restart and a clear failed state.
- **Local data:** the app's data (settings, setup progress, provider configuration, and later meetings) lives in one local database in the user's data folder, separate from secrets. Upgrades migrate it automatically; the app refuses to open data written by a newer version instead of damaging it; a corrupt database is reported, not silently replaced with an empty one. Recordings and other large files are kept as files beside the database, which stores only their details and location. The user can back up their data, restore a backup, and delete all of it; each covers the database and these files.
- **Credential vault:** API keys and OAuth tokens are stored only in the OS credential store (Windows Credential Manager; Secret Service on Linux). If no credential store is available the app refuses to store secrets and says what is missing. Stored secrets are shown masked and can be replaced or removed.
- **Provider registry:** provider kinds (transcription, LLM) whose vendors declare their capabilities and the credentials they need. The user adds a key, tests the connection and removes it. This change ships no real vendor; the first real vendors arrive with the transcription and insights changes.
- **Onboarding:** a first-run setup flow that later changes add steps to; the user can skip it and resume where they left off.
- **Diagnostics:** local log files with redaction. Secrets, tokens, transcript text and meeting file paths never appear at INFO level or above. The user can open the log folder and export a redacted diagnostics bundle. The app collects no telemetry or usage analytics.
- **App updates:** the app checks for new versions periodically and on demand, shows what changed, and installs only when the user agrees. It never installs or restarts while a recording is in progress. Windows installers and the Linux AppImage update themselves; `.deb` installs are told a new version exists and how to get it.

## Capabilities

### New Capabilities
- `app-shell`: tray presence and menu, main window, single instance, start at login, and the visible lifecycle and status of the core.
- `local-data`: where the app's data lives, upgrades and downgrades between app versions, corruption handling, backup and restore, and deleting all app data.
- `credential-vault`: storing, masking, replacing and removing the user's API keys and OAuth tokens in the OS credential store, and refusing insecure fallbacks.
- `provider-registry`: provider kinds, how a vendor declares capabilities and required credentials, adding and removing a vendor's credentials, and testing a connection.
- `onboarding`: the first-run setup flow, how later changes contribute steps, and skip/resume behaviour.
- `diagnostics`: what is logged, what is never logged, log retention, the user-initiated diagnostics export, and no telemetry or usage analytics.
- `app-updates`: when the app checks for updates, how the user is told, consent to install, when installing is blocked, and which install types update themselves (Windows installers, Linux AppImage) versus only being told how to get the new version (`.deb`).

### Modified Capabilities
- None (no existing specs).

## Out of Scope

- Any real calendar, transcription or LLM vendor integration (later changes).
- Processing profiles and enforcement of local-only mode. They arrive with `add-transcription`, the first change that sends meeting content anywhere.
- Meeting-specific storage rules (meeting files, retention, per-meeting deletion). They arrive with `add-device-detection-and-capture`, the first change that creates meeting content, on top of `local-data`.
- Background job queue, core-to-UI event stream and OS notifications. Each arrives with the first change that needs it (likely `add-calendar-and-reminders`). Until then, update and core-failure messages appear in the app window and the tray.
- Recording, device detection, reminders and notifications.
- Windows code signing, macOS, multi-user use.

## Data Leaving the Machine

No meeting content exists yet. This change sends only:

- **Update checks** to the project's GitHub Releases feed: the request reveals the user's IP address and app version to GitHub. The user can turn automatic checks off and check manually.
- **Connection tests** the user starts for a provider: the user's own key goes to the vendor the user chose, only when they press "test".

Diagnostics bundles are written locally; sharing one is the user's decision.

## Impact

- **Python core:** local SQLite database with versioned migrations, credential vault, provider registry, onboarding state and logging configuration; new HTTP endpoints for them in `scribe.server`, with regenerated UI types.
- **UI:** settings pages (providers, updates, diagnostics), the onboarding flow, and core status display.
- **Rust shell:** stays limited to what Tauri does natively: tray icon and menu wiring, autostart registration, and update installation through the existing updater plugin. The core decides the tray menu's contents.
- **Dependencies:** `keyring` (Python); `tauri-plugin-autostart` and `tauri-plugin-dialog` (Rust).
- **New runtime requirement on Linux:** a Secret Service provider (GNOME Keyring or KWallet).
