# Linux: written, not tested by hand

Change `add-foundation` was verified by hand on Windows only. The Linux code and its tests are written, and CI builds and tests them on ubuntu-latest (green), but nobody has run the app on a Linux desktop. Come back to these when a Linux machine is at hand. Each item names the task in `openspec/changes/add-foundation/tasks.md` it belongs to.

| Task | What to try on Linux | Where the code is |
|---|---|---|
| 3.4, 11.1 | Round-trip, replace and remove a credential (including a long one) with GNOME Keyring and with KWallet; a locked keyring (prompt, then retry after unlocking); a secret surviving a restart; the packaged core finding a keyring backend (`build_sidecar.py` has no keyring hidden imports for Linux yet). | `src/scribe/secrets/` |
| 5.6 | Tray icon and menu, close and reopen, second launch, a desktop without a tray (window must stay reachable), start at login that opens no window, turning it off with OS tools. | `src-tauri/src/{tray,window,autostart}.rs` |
| 5.3 | `process_tree.rs` Linux branch (process group kill) was only compile-checked by CI; check that quit and restore leave no stray core process. | `src-tauri/src/process_tree.rs` |
| 11.2 | AppImage upgrade from a published release: same installer type, restart on the new version, data kept, no file lock. MSI upgrade was also not tested (needs an MSI install, not the NSIS one used on Windows). | `src-tauri/`, `ui/src/updates/` |
| 11.3 | `.deb` install shows the guidance and does not update in place; a read-only AppImage; an interrupted download; a cancelled Windows installer (Windows, not staged). | `ui/src/updates/InstallControls.tsx` |
| 11.4 | Data and log locations on an installed build; delete all while the app runs; no connections beyond update checks and connection tests. | `src/scribe/storage/`, `src/scribe/logs/` |
| tests | 6 tests are skipped on Windows (5 symlink, 1 POSIX permission) and run only on Linux CI. | `tests/` |

Other things to remember:
- Windows installer upgrade and tampered-signature refusal were tested; the updater code path is shared, so Linux mostly differs in how the new version is put in place.
- A signed Windows build needs the Azure signing secrets; without them installers trigger SmartScreen.

## Change `add-arm64-support`

CI runs all tests on Linux ARM64, builds the deb and the AppImage there, starts the frozen core and checks the architecture of every file in both packages. Nobody has opened the app on a Linux ARM64 desktop.

| Requirement | What to try on Linux | Where the code is |
|---|---|---|
| Supported platforms | On an ARM64 desktop with PipeWire, install and start the deb, then start the AppImage: the window opens and the core is ready. | `.github/workflows/`, `src-tauri/` |
| Builds are native throughout | While it runs, `file -L /proc/<pid>/exe` says ARM aarch64 for both the shell and the core. | `scripts/check_arch.py` |
| The app and computer architectures are visible | The Diagnostics page shows ARM64 for the app and for the computer. | `src/scribe/system/architecture.py`, `ui/src/diagnostics/` |
| Updates match the installed build | An ARM64 AppImage is offered a newer release, updates, and is still ARM64. | `src/scribe/jobs/kinds/update_check.py`, `ui/src/updates/` |
| Supported platforms (existing x64 users) | An x64 AppImage updates to a release that also has ARM64 files, and is still x64. | `scripts/updater_manifest.py` |
