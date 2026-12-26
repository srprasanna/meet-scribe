# Tasks

Plan file: `docs/plans/YYYY-MM-DD-add-arm64-support.md` (written with `superpowers:writing-plans`). Code tasks are test-first. Requirement names are in quotes.

## 1. Architecture in the core

- [x] 1.1 Add `src/scribe/system/architecture.py` with `file_architecture()`, `app_architecture()` and `computer_architecture()` (D1). For "Updates match the installed build", "The app and computer architectures are visible" and "The core is never packaged for the wrong architecture". Verify: `uv run pytest tests/system/test_architecture.py`, with small made-up PE and ELF headers for x64 and ARM64, x64 Python on an ARM64 PC (`win-amd64` with `ARM64`), a Linux kernel name and `_PYTHON_HOST_PLATFORM` that disagree with the ELF header (the header wins), an unreadable file, an unknown name and an empty one.
- [x] 1.2 Make `platform_key()` use `app_architecture()`, and have `CheckForUpdate` try `{os}-{arch}-{install type}` then `{os}-{arch}`, with the install type passed from `Services` (D2). For "Updates match the installed build". Verify: `uv run pytest tests/jobs/test_update_check.py`, with cases for x64 on an ARM64 PC (the feed's ARM64 entry alone gives no update), all four platforms, an installer-specific entry only, install type `unknown`, architecture `unknown`, and the User-Agent; and a Vitest case that a manual check shows "failed" and offers nothing when the updater finds no entry.

## 2. Diagnostics

- [x] 2.1 Add both architectures to the bundle's `info.json` and add `GET /diagnostics/system` (D8); run `pnpm gen:api` and commit the result. For "The user can export a diagnostics bundle" and "The app and computer architectures are visible". Verify: server tests for native, x64 on ARM64 and unknown, and for a request without the token; `pnpm gen:api && git diff --exit-code ui/src/api/schema.d.ts`.
- [x] 2.2 Show both on the Diagnostics page through `useSystemInfo()` (D8). For "The app and computer architectures are visible". Verify: Vitest with `renderWithProviders` for native, mixed, unknown, and a failed query that leaves both buttons working.

## 3. Build guard

- [x] 3.1 Make `scripts/build_sidecar.py` stop on a mismatch or an unsupported architecture before PyInstaller runs, read the Rust target in `src-tauri`, and check the finished file before copying it (D3). For "The core is never packaged for the wrong architecture". Verify: `uv run pytest tests/scripts/test_build_sidecar.py`, with cases for each mismatch, x64 throughout on an ARM64 computer, an unknown architecture, a finished file of the wrong architecture, no file written or replaced, the interpreter name in the message for Windows and Linux, and leftover registration values still removed.
- [ ] 3.2 Add `scripts/check_arch.py` with the uses in D4. For "Builds are native throughout" and "Installers for every platform". Verify: `uv run pytest tests/scripts/test_check_arch.py`, with a wrong library inside a packed file and inside a folder, a library without a usual extension, the exempt uninstaller, a file that is neither format, an empty folder (an error), a sidecar whose name and header differ, and good and bad installer names; then run it on the real sidecar on this PC with `--expect aarch64` (exit 0) and `--expect x86_64` (exit 1).
- [x] 3.3 Run `check_arch.py --sidecar` in `pnpm build` between the sidecar build and `tauri build` (D3). For "The core is never packaged for the wrong architecture". Verify: with a copy of an x64 program named as the ARM64 core, the check step stops and names the file; then restore the real one.
- [ ] 3.4 Add `src-tauri/nsis/arm64-only.nsh` and `src-tauri/tauri.arm64.conf.json` (D11). For "The Windows ARM64 installer runs only on ARM64". Verify: the ARM64 installer builds with this config and installs on this PC. Refusal on x64 is tested in 4.3.

## 4. CI

- [ ] 4.1 Add `windows-11-arm` and `ubuntu-24.04-arm` to the python, ui and shell jobs, with the interpreter check, `clang --version` on Windows ARM64, and the API-types check on `ubuntu-latest` only (D5). For "Supported platforms". Verify: a pull request run where all 12 jobs pass and the logs show ARM64 on the ARM runners.
- [ ] 4.2 Add `windows-11-arm` (nsis, with the ARM64 config) and `ubuntu-22.04-arm` (deb and AppImage) to the bundle job, build the MSI and the AppImage for x64 too, and run `check_arch.py` on the core, the shell, and the installers' contents and names for all four entries (D4, D5). For "Builds are native throughout" and "Installers for every platform". Verify: a `workflow_dispatch` run on the branch where all four entries pass, including the existing "Frozen core starts" step, and four artifacts are uploaded.
- [ ] 4.3 Add the `arm64-installer-refused` job on `windows-latest`: install the x64 artifact, then run the ARM64 one with `/S`, again with `/P`, and once with its window (D11). Run it with `/S` before the x64 one is installed too. For "The Windows ARM64 installer runs only on ARM64". Verify: in the same run as 4.2, every attempt ends with a failure code, the first leaves no folder behind, the one with a window shows the message that the x64 installer is needed, and the x64 app's files are unchanged and its core still reports READY.

## 5. Release workflow

- [x] 5.1 Add `scripts/updater_manifest.py` (D6). For "The release feed covers every platform". Verify: `uv run pytest tests/scripts/test_updater_manifest.py`: the same feed for every order of the four platforms' files; failures that name a missing platform or signature; x64 entries identical in keys, address form and signature to what tauri-action writes today; each entry points to a file for its platform; `CheckForUpdate` accepts the feed for each platform.
- [x] 5.2 Split `release.yml` into `draft`, `build` and `feed` with a per-tag `concurrency` group (D6), adding Windows ARM64 (nsis, with the ARM64 config) and Linux ARM64 (deb, AppImage). Registration secrets still go to the sidecar step only, and the signing key to the build step only. For "Installers for every platform", "Builds are native throughout" and "The release feed covers every platform". Verify: `actionlint` passes, and a diff review confirms: the `tauri-action` step has no `releaseId` or `tagName`; `check_arch.py` runs before the upload step; `draft` fails on a published release and empties a reused draft; `feed` has `needs: build` and checks for a draft; no step publishes. Do not push a tag.

## 6. Documentation and rules

- [ ] 6.1 README: ARM64 setup (D9), a table of which installer to choose, the Windows ARM64 build command (`pnpm build --bundles nsis --config src-tauri/tauri.arm64.conf.json`), and the new release steps. For "Every supported platform can be developed on" and "Installers for every platform". Verify: run each documented Windows command on this PC; `uv run python` prints `win-arm64`; a test compares the Python version in README with `.python-version`. Linux commands are covered by the ARM jobs in 4.1 and 4.2.
- [ ] 6.2 README: if pnpm exits silently in the project folder, install the exact version pinned in `package.json` (D9). For "Every supported platform can be developed on". Verify: a test compares the pnpm version in README with `packageManager`, and `pnpm --version` in the project folder on this PC prints it.
- [ ] 6.3 Add ARM64 and the four-target rule to `openspec/config.yaml` and `CLAUDE.md` (D10). For "Supported platforms" and "Every supported platform can be developed on". Verify: `openspec instructions design --change add-arm64-support --json` shows the new platforms and rule.
- [ ] 6.4 Add an ARM64 entry to `CHANGELOG.md`, and the untested Linux ARM64 desktop scenarios to `docs/linux-untested.md`, each with what to try. For "Supported platforms". Verify: `uv run pytest tests/scripts`, and every Linux ARM64 scenario without a test or CI result is listed.

## 7. Verification

- [ ] 7.1 On this Windows ARM64 PC, run `pnpm check` and the Windows ARM64 build command from 6.1. For "Builds are native throughout" and "Every supported platform can be developed on". Verify: both exit 0, and `check_arch.py` passes on the core, the shell and the installer name.
- [ ] 7.2 Needs real hardware: install that NSIS build on this PC and start it. For "Supported platforms" and "Builds are native throughout". Verify: the window opens, the core is ready, Task Manager shows both processes as ARM64, Diagnostics shows ARM64 twice, and `check_arch.py --tree` passes on the installed folder.
- [ ] 7.3 Needs real hardware: install the x64 NSIS artifact from 4.2 on this PC. For "Updates match the installed build" and "The app and computer architectures are visible". Verify: Diagnostics shows x64 for the app and ARM64 for the computer.
- [ ] 7.4 Needs real hardware: real updates with a local feed on this PC. With a throwaway signing key and an uncommitted config that points the updater at a local server, build two versions each for ARM64 and x64 (x64 Python and x64 Rust), and serve a feed made by `updater_manifest.py` with all four platforms, its addresses pointed at the local server. For "Updates match the installed build", "Supported platforms" and "The core is never packaged for the wrong architecture". Verify: after updating each install, the new version starts and `check_arch.py --tree` finds only x64 files in the x64 install and only ARM64 files in the ARM64 one; then uninstall both and delete the key and config.
- [ ] 7.5 Run `openspec validate add-arm64-support --strict` and put the evidence from 4.1 to 4.3, 7.1 to 7.4 in the pull request. For all requirements. Verify: validation passes, and each scenario has a test or a recorded result, or, only if it needs a Linux desktop, an entry in `docs/linux-untested.md`.

## Workflow follow-up

- Archive the change after review, with `openspec archive add-arm64-support`.
- The first release after this change is the first real run of the new release workflow. Review its draft and `latest.json` before publishing.
