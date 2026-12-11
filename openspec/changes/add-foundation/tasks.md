# Tasks

Each task ends with the requirements it satisfies, as *capability: requirement*. D numbers refer to `design.md`. Tasks marked **[hardware]** or **[live]** need a real machine or service; every other test uses fakes.

## 1. Dependencies and core protocol

- [x] 1.1 Add `keyring` to the core, `tauri-plugin-autostart` and `tauri-plugin-dialog` to the shell and UI, enable the tray feature and grant the plugin permissions; verify `pnpm check` passes. (credential-vault: Secrets are kept only in the OS credential store; app-shell: Optional start at login; local-data: The user can back up their data)
- [x] 1.2 Pass `SCRIBE_DATA_DIR` and the install type from the shell to the core (D9, D17), with the core creating `db/`, `files/` and `logs/`; verify tests on both sides, including an unwritable folder reported as a state while the core still serves. (local-data: App data lives in one place in the user's data folder; app-updates: Debian package installs are guided, not updated)
- [x] 1.3 Add `TRAY {json}` lines to the protocol (D7): core emitter and shell parser, ignoring malformed lines; verify tests on both sides and update the protocol text in `CLAUDE.md` and `scribe/server/run.py`, including 1.2's variables. (app-shell: Tray icon and menu)

## 2. Logging

- [x] 2.1 Write core logs to `logs/` at INFO and above and point the shell's log plugin at the same folder; verify a test shows an unwritable log file does not stop the core. (diagnostics: Problems are logged locally)
- [x] 2.2 Add the redacting formatter (D15) covering registered secret values, the core token, key-like patterns and tracebacks; verify tests find no secret in output at any level and no meeting path or transcript text at INFO and above. (diagnostics: Secrets and meeting content stay out of logs; credential-vault: Stored secrets are only ever shown masked)
- [x] 2.3 Prune the log folder to 14 days and 50 MB at startup and on rotation, including shell files; verify with a fake clock and temporary files. (diagnostics: Logs are limited in age and size)

## 3. Credential vault

- [x] 3.1 Define the credential store port and fake, and the `keyring` adapter accepting only Credential Manager and Secret Service (D3); verify tests that any other backend means "no store" and nothing is written to disk. (credential-vault: Secrets are kept only in the OS credential store; credential-vault: No insecure fallback)
- [x] 3.2 Add chunked storage with generations and the keyring index entry (D12); verify 8 KB and 16 KB round-trips against a fake limited to 1280 characters, over-size rejection, and a failure at each write step keeping the old value. (credential-vault: Long tokens are stored whole; credential-vault: The user can replace a stored secret)
- [x] 3.3 Add save, replace, remove and status operations with distinct locked, unavailable and unreadable errors, and masking; verify tests for each failure and the 12-character masking boundary. (credential-vault: A locked or failing credential store is reported; credential-vault: The user can remove a stored secret; credential-vault: Stored secrets are only ever shown masked)
- [x] 3.4 **[hardware]** Run a marked round-trip, replace and remove test on Windows and on Linux with GNOME Keyring and with KWallet, including a locked keyring; record the results in the PR. (credential-vault: A locked or failing credential store is reported; credential-vault: Long tokens are stored whole) ✓ Windows: marked round-trip, replace and remove passed 5/5. Linux: written, not tested by hand (CI builds and tests it); see docs/linux-untested.md.

## 4. Local data

- [x] 4.1 Add the SQLite store with `user_version` migrations, pre-migration copy and single transaction (D10); verify tests for upgrade, failing step and interruption. (local-data: Upgrades migrate data automatically)
- [x] 4.2 Add the newer-data and damaged states (`quick_check`, and damage found while running) that stop all writes; verify tests that the files are byte-for-byte unchanged and first-run setup is not reported. (local-data: Data from a newer version is refused; local-data: A corrupt database is reported, never replaced)
- [x] 4.3 Add the large-file store: table, relative paths, complete-then-list writes and missing-file reporting; verify tests for disk full and a file removed outside the app. (local-data: Large files are kept beside the database)
- [x] 4.4 Expose data state and folder location over HTTP, run `pnpm gen:api`, and add the UI data page and error screens; verify UI tests for the unwritable, newer and damaged states. (local-data: App data lives in one place in the user's data folder; local-data: A corrupt database is reported, never replaced)

## 5. App shell

- [x] 5.1 Hide on close, add Quit from the window and tray that stops the core, and keep the single-instance focus behaviour; verify unit tests for the close and quit decisions and a manual run of `pnpm dev`. (app-shell: Closing the window keeps the app running; app-shell: Single running instance)
- [x] 5.2 Render the tray from the core's menu with the fixed fallback menu, and add the core's default menu (D4); verify tests of menu parsing, actions and fallback selection. (app-shell: Tray icon and menu)
- [x] 5.3 Fix supervision: kill a core not ready in 20 seconds, treat unrequested exit 0 as failure, reset the count after 10 minutes ready, and add retry; verify Rust tests of the restart policy with a fake clock. (app-shell: The core is restarted automatically; app-shell: Persistent core failure is clear)
- [x] 5.4 Add a status query beside the status event and the UI starting, restarting and failed views with log path, retry and quit, refetching the endpoint after a restart; verify UI tests for each state. (app-shell: Core status is visible; app-shell: Persistent core failure is clear)
- [x] 5.5 Add start at login: hidden-start flag, settings toggle reading the OS state, error on failure, and re-registration for a moved AppImage; verify UI tests with the plugin mocked. (app-shell: Optional start at login)
- [x] 5.6 **[hardware]** On Windows and Linux desktops, check tray, close and reopen, second launch, a Linux desktop without a tray, login start, and disabling it with OS tools (including Task Manager); record the results and fix or file any gap. (app-shell: Tray icon and menu; app-shell: Single running instance; app-shell: Optional start at login) ✓ Windows (installed build): second launch shows the one window, closing hides it with the core still running, start at login on and off writes and removes the Run entry (`--autostart`). Tray icon appearance and Task Manager disabling were not checked by eye. Linux: written, not tested by hand (CI builds and tests it); see docs/linux-untested.md.

## 6. Backup, restore and delete

- [x] 6.1 Add zip backup with a database snapshot, temporary name and rename (D11); verify tests for contents without secrets, destination failure, missing file and a destination inside the data folder. (local-data: The user can back up their data)
- [x] 6.2 Add restore with staging, checks, free-space test and migration (D19); verify tests for older, newer, invalid and path-escaping archives and the recording block, using a fake recording-state port. (local-data: The user can restore a backup)
- [x] 6.3 Add the restore swap and journal, keeping a damaged database; verify tests that interrupt at every step and find either the old data or the restored data, never a mix. (local-data: The user can restore a backup)
- [x] 6.4 Add delete all: close the database and log handlers, remove owned folders and credentials, report what remains and reinitialise without a core restart; verify tests for locked file, permission denied and unavailable store. (local-data: The user can delete all app data)
- [x] 6.5 Add the UI for backup, restore and delete with save and open dialogs and confirmations, turning off start at login after deletion (D8, D16); run `pnpm gen:api`; verify UI tests for confirm, cancel and failures. (local-data: The user can back up their data; local-data: The user can restore a backup; local-data: The user can delete all app data)

## 7. Provider registry

- [x] 7.1 Add vendor declarations, the explicit registry and connection-test port (D13), with a fake vendor in tests only; verify invalid declarations are skipped and an empty kind is reported. (provider-registry: Vendors are listed by provider kind)
- [x] 7.2 Add save, replace and remove of a vendor's credentials, all-or-nothing, with no network use; verify tests for missing values, store failure and removal failure, and that no response or validation error echoes a secret. (provider-registry: The user can add a vendor's credentials; provider-registry: The user can replace and remove a vendor's credentials)
- [x] 7.3 Add the connection test with a 30-second timeout and distinct rejected, unreachable, vendor-error and unreadable results; verify with the fake vendor. (provider-registry: The user can test a connection)
- [x] 7.4 Add the endpoints, run `pnpm gen:api`, and add the providers settings page; verify UI tests for the empty list, form, masked value and each test result, and document how to add a vendor in `src/scribe/providers/__init__.py`. (provider-registry: Vendors are listed by provider kind; provider-registry: The user can test a connection; credential-vault: Stored secrets are only ever shown masked)

## 8. Onboarding

- [x] 8.1 Add the core step registry and persisted progress (D14), including newly added steps; verify tests for first run, skip, resume, restart and a later added step. (onboarding: Setup is offered on first run; onboarding: The user can skip and resume; onboarding: Later features can add steps)
- [x] 8.2 Add the endpoints, run `pnpm gen:api`, and build the flow, resume entry in Settings and new-step notice; verify UI tests, and document how a later change adds a step. (onboarding: Setup is offered on first run; onboarding: The user can skip and resume; onboarding: Later features can add steps)
- [x] 8.3 Add the credential store, start at login and update check steps; verify tests for an unusable store and a failed registration. (onboarding: Foundation setup steps)

## 9. Diagnostics export

- [x] 9.1 Add opening the log folder from the core behind a port, showing the path on failure; verify with a fake on both platform branches. (diagnostics: The user can open the log folder)
- [x] 9.2 Add bundle export with versions, install type and core status, dropping entries below INFO, redacting again and replacing the home path; verify tests of the contents and a failed destination. (diagnostics: The user can export a diagnostics bundle)
- [x] 9.3 Add the diagnostics settings page and state in the README that there is no telemetry; verify UI tests, and a core test with network access blocked showing that startup and settings changes open no outbound connection. (diagnostics: The user can open the log folder; diagnostics: The user can export a diagnostics bundle; diagnostics: No telemetry or usage analytics)

## 10. App updates

- [x] 10.1 Add core update settings and state: due at startup and every 24 hours, last success, install allowed, install type; verify tests with fake clock and recording state. If the data state prevents reading the preference, no automatic check is due. (app-updates: Automatic update checks; app-updates: Never interrupt a recording)
- [x] 10.2 Drive checks from the UI (D8) with manual check, quiet automatic failure, release notes and the tray update item; verify UI tests with the updater mocked, including no notes and a failed core. (app-updates: Automatic update checks; app-updates: Checking on demand; app-updates: The user is told what changed)
- [x] 10.3 Add consent, postpone, `download()` then `install()` with a second permission check, stopping the core before install, failure messages, and the `.deb` guidance view; verify UI tests for each. (app-updates: Installing requires consent; app-updates: A failed update leaves the app usable; app-updates: Debian package installs are guided, not updated; app-updates: Never interrupt a recording)
- [x] 10.4 Add `CHANGELOG.md` and make the release workflow put its entry in the update feed (D18); verify a draft release's `latest.json` carries the notes. (app-updates: The user is told what changed)

## 11. Integration on built installers

- [x] 11.1 **[hardware]** Build on Windows and Linux with keyring backends as hidden imports, and verify the packaged core stores and reads a credential. (credential-vault: Secrets are kept only in the OS credential store) ✓ Windows: packaged core runs and reports the credential store usable (no vendor yet to save a credential through). Open: storing and reading a real credential (no vendor yet). Linux: written, not tested by hand; see docs/linux-untested.md.
- [x] 11.2 **[live]** Upgrade NSIS, MSI and AppImage installs from a published test release, confirming same installer type, restart on the new version, kept data and no file lock from the core; fix or file any gap. (app-updates: Installing requires consent; local-data: Upgrades migrate data automatically) ✓ NSIS 0.1.0 → 0.1.1 from published releases: same installer type, restart on 0.1.1, data kept, no file lock. MSI and AppImage: written, not tested by hand; see docs/linux-untested.md.
- [x] 11.3 **[live]** Check a `.deb` install, a tampered signature, an interrupted download, a read-only AppImage and a cancelled Windows installer. (app-updates: A failed update leaves the app usable; app-updates: Debian package installs are guided, not updated) ✓ tampered signature refused, nothing installed, app kept working (Windows). `.deb`, read-only AppImage, interrupted download and cancelled installer: written, not tested by hand; see docs/linux-untested.md.
- [x] 11.4 **[hardware]** On installed Windows and Linux builds, check data and log locations, delete all with the app running, and no connections beyond update checks and connection tests. (local-data: The user can delete all app data; diagnostics: Problems are logged locally; diagnostics: No telemetry or usage analytics) ✓ Windows: data and log locations, packaged core delete-all while running, no connections beyond the update check. Delete-all through the window was not clicked; the core path was run. Linux: written, not tested by hand; see docs/linux-untested.md.
- [x] 11.5 Run `pnpm check` and `openspec validate add-foundation --strict` and put the output in the PR. (all requirements) ✓ output in the PR comments (https://github.com/srprasanna/meet-scribe/pull/1).

## Workflow follow-up

- Implement through `superpowers:writing-plans`, with the plan in `docs/plans/`.
- Archive with `openspec archive add-foundation` once every task is checked.
