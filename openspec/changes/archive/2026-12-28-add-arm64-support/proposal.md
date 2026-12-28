# Proposal

## Why

Meet Scribe is released for x64 only, so people with ARM64 computers run it under emulation (Windows) or not at all (Linux). A check on a Windows 11 ARM64 PC on 2026-12-26 showed that the project already builds and passes its tests there natively. What is missing is correct updates, CI, releases and setup instructions.

### Evidence

From that check (Windows 11 ARM64, Python 3.15.3, Node 24.24.0, Rust 1.101.0 `aarch64-pc-windows-msvc`):

- **Nothing failed.** `uv sync`, `pnpm install`, `pnpm check` (3,522 Python, 674 UI and 57 Rust tests passed) and `pnpm build:sidecar` all exited 0. The frozen core and all 36 native libraries packed in it are ARM64.
- **One defect, found by reading the code and confirmed on the same PC.** The update check names its platform with `platform.machine()`. x64 Python 3.13 and 3.14 both return `ARM64` from it on this PC, so an installed x64 build would look for ARM64 updates, while the Tauri updater looks for x64 ones. Update signatures do not cover the architecture, so the feed entry is the only thing that decides it.
- **One setup trap.** PATH found an x64 `uv` 0.9.26 before the native ARM64 `uv` 0.14.0. The build still came out ARM64 because the only Python 3.15 installed was ARM64. With an x64 Python 3.15 present, nothing would stop an x64 core from being named and bundled as ARM64.
- **pnpm.** The maintainer also saw pnpm exit silently in the project folder. Installing the exact version pinned in `package.json` (`pnpm@10.28.0`) fixed it, with no other change. It did not happen during the check, which ran with that version. The cause was not investigated.

Not tested: Linux ARM64, starting the packaged app, and building an installer on ARM64.

## What Changes

- Windows 11 ARM64 and Linux ARM64 become supported platforms, with native builds only: shell, Python core and every native library match the target.
- The sidecar build stops with a clear error when the Python interpreter's own architecture differs from the Rust target, and checks the finished core before it is used.
- The update check uses the architecture of the installed build and the same feed entries as the Tauri updater, including for an x64 build on an ARM64 PC.
- The Diagnostics page and the diagnostics bundle show the app's architecture and the computer's.
- CI runs the python, ui and shell jobs on `windows-11-arm` and `ubuntu-24.04-arm` too, bundles on `windows-11-arm` (NSIS) and `ubuntu-22.04-arm` (deb and AppImage), and fails if the frozen core, the shell or anything inside an installer has the wrong architecture. The ARM64 AppImage is built in CI so that release day is not its first build.
- The release workflow also builds NSIS for Windows ARM64, and deb and AppImage for Linux ARM64. Files are checked before they are uploaded. One final job writes `latest.json` after all builds, so it always holds all four platforms. Releases stay drafts, and a run never changes a published release.
- Installer names state the architecture, and CI checks this.
- The Windows ARM64 installer refuses to run on an x64 computer, where it would replace a working app with one that cannot start.
- README gains ARM64 setup. `openspec/config.yaml` and `CLAUDE.md` list ARM64 and gain a rule that every new native dependency supports all four targets.

### Effect on x64

Installers, their names, feed entries and app behaviour stay the same for x64 computers. Three things do change:

- An x64 build on an ARM64 PC now looks for x64 updates (the defect above).
- `pnpm build` and the workflows also check architectures, and stop on a mismatch.
- A release needs all four platforms, so a failed ARM64 build holds back the x64 release too. CI bundles likewise wait for the ARM64 tests.

Out of scope: macOS, 32-bit ARM, Windows 10 on ARM, universal installers, an MSI for ARM64, moving an installed x64 copy to ARM64 through an update, and publishing a release.

Nothing new leaves the machine. The update request already carries the app version and platform; for an x64 build on an ARM64 PC, the platform it names becomes the build's instead of the computer's.

## Capabilities

### New Capabilities
- `platform-support`: which operating systems and architectures Meet Scribe is delivered for, that each build is native, that installers and the release feed cover every one of them, and that each can be developed on.

### Modified Capabilities
- `app-updates`: new requirement that updates match the installed build's architecture.
- `diagnostics`: the bundle includes both architectures; new requirement that the Diagnostics page shows them.

## Impact

- Core: `src/scribe/jobs/kinds/update_check.py` and `__init__.py`, `src/scribe/server/services.py` (passes the install type), `src/scribe/server/routes/diagnostics.py`, new `src/scribe/system/architecture.py`.
- API: new read-only `GET /diagnostics/system`, then `pnpm gen:api`.
- UI: `ui/src/pages/DiagnosticsPage.tsx`, new `ui/src/diagnostics/queries.ts`.
- Scripts: `scripts/build_sidecar.py`, new `scripts/check_arch.py` and `scripts/updater_manifest.py`, and the `build` script in `package.json`.
- Installer: new `src-tauri/tauri.arm64.conf.json` and `src-tauri/nsis/arm64-only.nsh`, used only for Windows ARM64.
- Workflows: `.github/workflows/ci.yml`, `.github/workflows/release.yml`.
- Docs: `README.md`, `CLAUDE.md`, `openspec/config.yaml`, `CHANGELOG.md`, `docs/linux-untested.md`.
- No new runtime dependency, no database change, no change to the shell's code or the core protocol.
