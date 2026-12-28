# Design

## Context

See proposal.md for motivation and evidence. Facts that shape the approach, each checked on the Windows 11 ARM64 PC or in the source of the version in use:

- **Python.** On Windows `platform.machine()` gives the computer's architecture and `sysconfig.get_platform()` the interpreter's own, fixed when it was compiled. On this PC x64 Python 3.13 and 3.14 report `ARM64` and `win-amd64`; ARM64 Python 3.15 reports `ARM64` and `win-arm64`. On Linux both read the kernel's machine name (`os.uname()`), and `_PYTHON_HOST_PLATFORM` can override `sysconfig`, so neither is the interpreter's own.
- **Tauri updater 2.14.1.** The architecture is fixed when the shell is compiled (`cfg!(target_arch)`). It looks in the feed for `{os}-{arch}-{installer}`, then `{os}-{arch}`. The core looks only for `{os}-{arch}`.
- **tauri-action v1.** Building and uploading are one step: with a `releaseId` or `tagName` it uploads as soon as the build ends. With neither, it only builds and outputs `artifactPaths`. Its `latest.json` is merged by each job in turn, with three retries on a clash, and nothing checks that every platform is in it. Jobs that start together can each create a draft.
- **Update signatures** cover the file and the version, not the architecture. A correctly signed file under the wrong feed entry would be installed.
- **clang.** `ring` 0.17.14 (used by the updater through rustls) compiles its C code with `clang` on Windows ARM64, whatever compiler is found first. The build on this PC had LLVM's clang on PATH.
- **Native Python packages.** The lockfile already has win_arm64 and Linux aarch64 wheels for the native packages used on each system, so no dependency changes.
- **Constraint.** The shell/core protocol in CLAUDE.md is fixed and does not carry an architecture.

## Goals / Non-Goals

**Goals:**
- One definition of "the app's architecture", used by the build, the update check and diagnostics.
- A wrong-architecture build cannot reach a user: stopped at build time, and checked again from the finished files before anything is uploaded.
- x64 build commands, installer names and feed entries stay the same.

**Non-Goals:**
- Cross-compiling. Every target is built on a machine of its own architecture.
- Moving an installed x64 copy to ARM64. The user installs the ARM64 build instead.

## Decisions

### D1. The app's architecture comes from the interpreter itself; no protocol change
New `src/scribe/system/architecture.py` (Python core):
- `file_architecture()` reads the machine field of a PE or ELF header. The build scripts (D3, D4) use it too.
- `app_architecture()` maps `sysconfig.get_platform()` on Windows, and reads the ELF header of `sys.executable` on Linux. In the frozen core, that is the core's own file.
- `computer_architecture()` maps `platform.machine()`, and returns `None` when it is empty.

The results are `x86_64` or `aarch64`. Any other value is passed through in lower case, so that it can be shown and named in errors. If the header cannot be read, the app's architecture is `unknown`: the update check then finds no entry and offers nothing.

*Rejected:* `sysconfig` on Linux, which reports the computer (see Context). *Rejected:* the shell passing its own architecture in an environment variable. It is the most direct source, but it changes the fixed protocol on both sides, and D3 and D4 already guarantee that shell and core match.

### D2. The update check looks up the same feed entries as the updater
`platform_key()` uses `app_architecture()`. `CheckForUpdate` accepts a version when the feed has `{os}-{arch}-{install type}` or `{os}-{arch}`, in the updater's order. The install type (`nsis`, `msi`, `appimage`, `deb`) already reaches the core in `SCRIBE_INSTALL_TYPE` and uses the updater's names; for `unknown` only the second entry is tried. `Services` passes it through `builtin_job_kinds`. The User-Agent keeps its form and names the build's platform.

When a newer release has no entry for this copy, the core records a successful check with no update, and the updater plugin returns an error, which the page shows as a failed check. Neither offers anything, so this stays as it is. With D6 it can happen only for a feed not made by this workflow.

Owner: Python core. The shell and the UI are unchanged, because the updater plugin already does this.

### D3. The sidecar build checks the interpreter first and its result last
`scripts/build_sidecar.py`:
1. Removes a leftover `_builtin_values.py`, as today.
2. Compares `app_architecture()` with the first part of the Rust target. `rustc -vV` runs in `src-tauri`, where Cargo runs, so a toolchain override there counts. A mismatch or an unsupported architecture raises `SystemExit` before PyInstaller runs.
3. After PyInstaller, checks the header of the new file before copying it to `src-tauri/binaries/`. An existing file there is not touched by a failed build.

The message has this form, with the interpreter's name built from `.python-version`, the operating system and the Rust target:

> Python is x64 but the Rust target is ARM64 (aarch64-pc-windows-msvc). The core must match the shell. Run `uv python install cpython-3.15-windows-aarch64-none`, delete `.venv`, and run `uv sync --python cpython-3.15-windows-aarch64-none`.

On Linux ARM64 the name is `cpython-3.15-linux-aarch64-gnu`. `.python-version` says `3.15`, so any 3.15 release is accepted and an ARM64 environment stays valid when a newer one comes out. It does not state an architecture, so when `.venv` is created without `--python`, uv may pick an x64 Python; step 2 catches that.

`pnpm build` runs `check_arch.py --sidecar` (D4) between the sidecar build and `tauri build`, so a left-over file cannot be bundled.

*Rejected:* choosing a matching interpreter automatically. It hides the cause and leaves `.venv` wrong for everything else.

### D4. Finished files are checked from their headers
New `scripts/check_arch.py` uses `file_architecture()` and exits 1, naming the file, what it found and what was expected. It recognises PE and ELF files by content, never by extension.

| Use | Checks |
|---|---|
| `--expect ARCH FILE...` | each file |
| `--packed` | also everything inside a PyInstaller file, with PyInstaller's archive reader from the `build` group |
| `--sidecar` | every file in `src-tauri/binaries/`, and what is packed in it, against the target in its name |
| `--tree DIR` | every program and library in a folder, except the NSIS `uninstall.exe` |
| `--installer-names DIR` | each installer name states the architecture |

A folder or list with nothing to check is an error, so that a wrong path cannot pass.

CI and release run it on the frozen core, the shell, and the contents of every installer: `dpkg-deb -x` for deb, `--appimage-extract` for AppImage, a silent install into an empty folder for NSIS, and `msiexec /a` for MSI. Both use one composite action, `.github/actions/check-bundle`, which also fails when an expected installer is missing. The expected value is written in the job matrix, not detected, so that a runner of the wrong kind also fails. The python job checks its interpreter the same way, so that emulated tests cannot pass as ARM64 tests.

*Rejected:* the `file` command, which is not on every runner and whose text output varies.

The NSIS installer and uninstaller are 32-bit x86 programs on every Windows target, as Tauri documents. They run under emulation, install native files and are exempt.

### D5. CI
- python, ui, shell: add `windows-11-arm` and `ubuntu-24.04-arm` to the existing two systems.
- bundle: add `windows-11-arm` (nsis, with the D11 config) and `ubuntu-22.04-arm` (deb and AppImage), and build the MSI and the AppImage for x64 too. Otherwise the first build of an installer, or its first check, would happen during a release.
- New `arm64-installer-refused` job on `windows-latest` after bundle: tests D11 with the two Windows artifacts.
- The API-types check stays on one system (`ubuntu-latest`); its present condition, `runner.os == 'Linux'`, would run it twice.
- Jobs on `windows-11-arm` that compile Rust run `clang --version` first, so a missing clang fails with a clear cause. The image has LLVM 22.1.8 and Visual Studio 2026.
- `ubuntu-latest` is now Ubuntu 26.04, so x64 and ARM64 tests run on different Ubuntu versions. Accepted: it covers more, and `ubuntu-24.04-arm` was asked for.

### D6. Release: one job makes the draft, builds are checked before upload, one job writes the feed
1. `draft`: checks tag and version, and reads the notes. If the tag's release is published, it fails. If there is more than one draft, it fails too. If there is one, it deletes all its files, so no earlier feed or installer can remain; otherwise it creates the draft. It outputs the release id.
2. `build` (four platforms, `needs: draft`):
   - first it deletes a `latest.json` that is already there, so that a build that runs again and fails leaves no feed;
   - today's steps up to the sidecar build;
   - `tauri-action` with neither `releaseId` nor `tagName`, so it only builds. `windows-11-arm` passes `--bundles nsis` and the D11 config. Linux ARM64 uses `ubuntu-22.04-arm`, matching the glibc of the x64 build, for deb and AppImage;
   - `check_arch.py` on the core, the shell and the installers' contents and names (D4);
   - only then, a separate step uploads the files in `artifactPaths` to the draft, replacing files of the same name so that a failed job can be run again. Before each file it checks that the draft is still a draft and the only release for the tag, because `gh release upload` finds a release by its tag.
3. `feed` (`needs: build`, so it runs only if all four succeeded): checks again that the release is a draft, runs the new `scripts/updater_manifest.py` on the release's files and their signatures, and uploads `latest.json`.

The workflow has a `concurrency` group per tag, without cancelling, so two runs for one tag cannot mix.

`updater_manifest.py` takes the release's files (name and id), signatures, version and notes, and returns the feed. It writes `{os}-{arch}-{installer}` for every signed file, and `{os}-{arch}` pointing to NSIS on Windows and AppImage on Linux. It fails when any of the seven installers or a signature is missing: without its own entry, a deb would be offered the AppImage. Addresses are `https://api.github.com/repos/<repo>/releases/assets/<id>`, exactly what tauri-action writes today, so x64 entries do not change. They stay valid when the draft is published.

The release stays a draft; nothing publishes it.

*Rejected:* tauri-action's own upload and merge. Nothing can be checked between build and upload, and it does not check that all four platforms are present. *Rejected:* `releases/download/<tag>/<name>` addresses, which would change x64 entries for no gain. *Rejected:* building the platforms one after another, which is slower and still leaves a partial feed when one fails.

### D7. Installer names stay as Tauri makes them
They already state the architecture: `_x64-setup.exe` / `_arm64-setup.exe`, `_x64_en-US.msi`, `_amd64.deb` / `_arm64.deb`, `_amd64.AppImage` / `_aarch64.AppImage`. CI checks this (D4), and README has a table saying which file to choose. *Rejected:* one spelling everywhere through `releaseAssetNamePattern`: it would rename x64 files, and `amd64`/`arm64` is what Debian users expect.

### D8. Diagnostics
Core: `export` adds `app_architecture` and `computer_architecture` to `info.json`. New `GET /diagnostics/system` returns both, with `computer_architecture` null when unknown. Values are `x64`, `ARM64`, or the raw name.

UI: `ui/src/diagnostics/queries.ts` has `useSystemInfo()` with key `['diagnostics', 'system']`; there are no mutations. `DiagnosticsPage` shows the two values with Chakra's `DataList`, and "Unknown" for null. No store, no new tokens or recipes, no user input to validate. If the query fails, the page shows the core's `detail`, and the two buttons still work.

### D9. Setup instructions
README gets an ARM64 section:
- **uv:** install the native build, and put its folder before any other `uv` on PATH (`Get-Command uv -All` lists them). Use a current version: 0.9.26 offers no Python 3.15 newer than 3.15.0a5, while 0.14.0 offers 3.15.3.
- **Python:** `uv python install cpython-3.15-windows-aarch64-none`, then `uv sync --python` with the same name (`cpython-3.15-linux-aarch64-gnu` on Linux). A test compares the version in README with `.python-version`. Check with `uv run python -c "import sysconfig; print(sysconfig.get_platform())"`, which must print `win-arm64`. The shared `.python-version` (`3.15`) stays without an architecture, so x64 is unaffected.
- **Node, pnpm, Rust:** ARM64 Node (`node -p process.arch` prints `arm64`), the pinned pnpm (10.28.0), and the `aarch64-pc-windows-msvc` toolchain.
- **C++:** Visual Studio Build Tools with the ARM64 C++ tools (`Microsoft.VisualStudio.Component.VC.Tools.ARM64`).
- **clang:** needed on Windows ARM64 because of `ring`, and must be on PATH. Not needed for Windows x64.
- **Linux ARM64:** the same packages as x64.
- **pnpm exits silently in the project folder:** install the exact version named in `packageManager` in `package.json`: `npm install -g pnpm@10.28.0`, then check that `pnpm --version` in the project folder prints it. This is what fixed it for the maintainer; README states the fix and claims no cause. The test that compares the Python version also compares this one.

### D10. Four-target rule
`openspec/config.yaml` (platforms, distribution, and a design rule) and `CLAUDE.md` (Engineering rules) say: a new native dependency must support Windows x64, Windows ARM64, Linux x64 and Linux ARM64, and the design that adds it says how this was checked. CI on all four enforces it.

### D11. The ARM64 installer refuses other computers
Tauri's NSIS template does not check the processor, and the x64 and ARM64 installers use the same folder. New `src-tauri/nsis/arm64-only.nsh` tests `${IsNativeARM64}` in two places, because neither covers every case:
- When the installer window opens (`MUI_CUSTOMFUNCTION_GUIINIT`). This must come first: the template's reinstall page can remove the existing app before any install hook runs.
- In a section declared in that file, for silent installs, which open no window. The template includes the file before it declares its own sections, and sections run in the order they are declared, so nothing has changed yet. *Rejected:* `NSIS_HOOK_PREINSTALL`: it runs after the template's WebView2 section and after `SetOutPath` has created the app's folder.

Both end the installer with a failure code. A message is shown only when it is neither silent nor passive (`/P`, used by updates). The file reads `/P` from the command line itself, because the template declares its variable for it later.

New `src-tauri/tauri.arm64.conf.json` sets this file as `installerHooks` and is passed with `--config` only for Windows ARM64, so x64 installers are built exactly as today. *Rejected:* one hook file for both that tests the template's `ARCH`: the template includes the hook file before it defines `ARCH`.

## Risks / Trade-offs

- [Linux ARM64 has never been built or run] → CI builds, tests and bundles it, and starts the frozen core. A desktop test stays open in `docs/linux-untested.md`, as for x64.
- [The packaged app has not been started on ARM64] → A manual task on the Windows ARM64 PC before this change is done.
- [Windows code signing on ARM64 is unverified: `artifact-signing-cli` may need x64 tools] → Signing is optional and off unless configured. If it is configured and fails, the build job fails and no feed is written.
- [The new release workflow cannot be fully tried without a tag] → `updater_manifest.py` and `check_arch.py` are tested with fixtures, `check_arch.py` also runs on real installers in CI, and task 7.4 tests real updates with a local feed. The first real run makes a draft, which the maintainer reviews before publishing.
- [`platform.machine()` can fall back to the emulated architecture when Windows does not answer] → It affects only what Diagnostics shows for the computer, never updates or builds.
- [Requiring all four platforms means a failed ARM64 build holds back the x64 release] → Accepted, because the feed must always hold all four. The failed job can be run again on its own; for a lasting failure, see the rollback below.
- [`ubuntu-22.04` sets the oldest glibc we support, and GitHub's policy is to retire the oldest image once a newer one is out; no date was found] → x64 and ARM64 move together, in a change of their own that states the new minimum.
- [The installer guard depends on the order of events in Tauri's NSIS template] → The `arm64-installer-refused` job runs it on x64 with the x64 app installed, so a Tauri update that breaks it fails CI.
- [ARM runners add CI time] → Accepted. The jobs run in parallel, and bundling stays off pull requests.

## Migration Plan

Nothing to migrate on users' computers. Installed x64 copies keep finding `windows-x86_64` and `linux-x86_64`. The first release with ARM64 is made as usual, as a draft. No release has been published yet, so no public feed changes either. To roll back, remove the ARM64 matrix entries and the two ARM64 platforms that `updater_manifest.py` requires.

An x64 build of 0.1.0 already installed on an ARM64 PC still has the old check. Once a release has ARM64 entries it will announce that release, and the Tauri updater will install the x64 one, so the result is right.
