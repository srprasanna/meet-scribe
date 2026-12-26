# ARM64 Support Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver native Windows 11 ARM64 and Linux ARM64 builds, with updates that follow the installed build, and with checks that stop a wrong-architecture file before it reaches a release.

**Architecture:** One core module, `scribe.system.architecture`, defines the app's architecture. The update check, diagnostics and the build scripts all use it. CI and the release run native runners for all four targets and check finished files from their PE/ELF headers. The release becomes three jobs: make the draft, build and check, write the feed.

**Tech Stack:** Python 3.15, pytest, FastAPI/pydantic, React 19 + Chakra UI v3 + TanStack Query, Vitest, PyInstaller, NSIS (Tauri 2.13), GitHub Actions, `tauri-action` v1.

**Spec:** change `add-arm64-support`: `openspec/changes/add-arm64-support/{proposal.md,design.md,tasks.md,specs/*/spec.md}`. Read all of them. "T1.1" below means task 1.1 of `tasks.md`; "D1" means decision D1 of `design.md`.

**Requirement ids used below:**

| Id | Requirement | Spec file |
|---|---|---|
| UPD | Updates match the installed build | app-updates |
| BUNDLE | The user can export a diagnostics bundle (modified) | diagnostics |
| VIS | The app and computer architectures are visible | diagnostics |
| PLAT | Supported platforms | platform-support |
| NATIVE | Builds are native throughout | platform-support |
| CORE | The core is never packaged for the wrong architecture | platform-support |
| INST | Installers for every platform | platform-support |
| ARMONLY | The Windows ARM64 installer runs only on ARM64 | platform-support |
| FEED | The release feed covers every platform | platform-support |
| DEV | Every supported platform can be developed on | platform-support |

## Decisions to confirm in review

Reading the source of Tauri 2.13.0's NSIS template and of `tauri-action` v1 showed four places where following the design to the letter would miss its own spec. The plan already contains the fix for each. None changes a requirement. Each task that departs from `design.md` updates it in the same commit.

1. **D11, silent guard: use a section, not `NSIS_HOOK_PREINSTALL` (Task 7).** The template runs its WebView2 section, then `SetOutPath $INSTDIR`, and only then the hook. A refused silent install could therefore install WebView2 and would leave an empty app folder, but ARMONLY says "before it changes or removes anything". A `Section` declared in the hook file is declared first, so it runs first.
2. **D6, re-running a failed job skips `draft` (Task 12).** GitHub's "Re-run failed jobs" does not repeat jobs that passed. If the release was published in the meantime, a repeated `build` job would overwrite its files. The upload step therefore checks for a draft itself, and removes an existing `latest.json` before replacing files that it points to.
3. **D4/D5, one shared check for CI and release (Task 9).** The extract-and-check steps go in a composite action, `.github/actions/check-bundle`, so that a release runs exactly what CI has run.
4. **D5, x64 bundles in CI (Task 9): not in the plan, your call.** CI builds only NSIS and deb for x64, so the MSI and x64 AppImage checks first run on release day. That is the reason D5 gives for building the ARM64 AppImage in CI. Recommendation: set the x64 entries to `nsis,msi` and `deb,appimage`. It costs a few minutes per run on `main`. The plan follows D5 as written until you say so.

## Global Constraints

- Internal architecture names: `x86_64`, `aarch64`. Shown to people: `x64`, `ARM64`. Unknown values pass through in lower case; an unreadable app architecture is `unknown`.
- Every target is built on a machine of its own architecture. No cross-compiling.
- Runners: `windows-11-arm`, `ubuntu-24.04-arm` (tests), `ubuntu-22.04-arm` (bundles).
- Installers: NSIS and MSI for Windows x64; NSIS only for Windows ARM64; deb and AppImage for both Linux targets. Names stay as Tauri makes them.
- x64 build commands, installer names, asset labels and feed entries do not change.
- No change to the shell's Rust code, the core protocol or the database. No new runtime dependency.
- The release stays a draft; no step publishes. **Do not push a tag.**
- `MEET_SCRIBE_*` values reach the sidecar build step only, and `TAURI_SIGNING_*` the Tauri build step only.
- `scripts/` is type-checked, and PyInstaller is only in the `build` group, so import it lazily with `importlib`.
- UI: Chakra components and semantic tokens only; `renderWithProviders`; query by role and label.
- Every task: failing test first, `pnpm check` passes, tick its box in `tasks.md`, commit with the attribution lines the session gives.

**Where steps run.** Steps marked **[ARM64 PC]** need the maintainer's Windows 11 ARM64 PC, and steps marked **[Actions]** need the branch pushed. A cloud session cannot do the first kind: leave the box open, say so, and go on. `ci.yml` runs on pull requests and by `workflow_dispatch`; bundles run only by dispatch or on `main`. Ask before opening a pull request.

## Review Focus

1. **Re-running a failed release job after the release was published:** nothing in the published release may change. Pinned in Task 12.
2. **ARM64 installer run silently on a clean x64 computer:** no app folder is left behind. Pinned in Task 10.
3. **uv picking an x64 Python on `windows-11-arm`:** the tests must not pass under emulation and look like ARM64 results. Pinned in Task 8.
4. **An installer missing from a build** (for example the AppImage was not produced): a check that finds other files must not pass. Pinned in Task 9.
5. **Asset names with dots:** GitHub stores `Meet Scribe_0.1.0_x64-setup.exe` as `Meet.Scribe_0.1.0_x64-setup.exe`; the feed must match that name to its signature. Pinned in Task 11.

## File map

| File | Responsibility | Task |
|---|---|---|
| `src/scribe/system/architecture.py` (new) | What the app, the computer and a file are built for | 1 |
| `src/scribe/jobs/kinds/update_check.py`, `__init__.py`, `server/services.py` | Feed entry lookup | 2 |
| `src/scribe/server/routes/diagnostics.py` | Bundle fields, `GET /diagnostics/system` | 3 |
| `ui/src/diagnostics/queries.ts` (new), `ui/src/pages/DiagnosticsPage.tsx` | Showing both | 4 |
| `scripts/build_sidecar.py` | Build guard | 5 |
| `scripts/check_arch.py` (new), `package.json` | Checking finished files | 6 |
| `src-tauri/nsis/arm64-only.nsh`, `src-tauri/tauri.arm64.conf.json` (new) | Installer guard | 7 |
| `.github/workflows/ci.yml`, `.github/actions/check-bundle/action.yml` (new) | CI | 8–10 |
| `scripts/updater_manifest.py` (new) | `latest.json` | 11 |
| `.github/workflows/release.yml` | Release | 12 |
| `README.md`, `CLAUDE.md`, `openspec/config.yaml`, `CHANGELOG.md`, `docs/linux-untested.md` | Docs and rules | 13, 14 |

---

# Part A: Architecture checks

## Task 1: One definition of an architecture (T1.1, D1)

**Satisfies:** the shared basis of UPD, VIS and CORE (scenario "Interpreter and Linux kernel disagree").

**Files:** Create `src/scribe/system/architecture.py`, `tests/fakes/binaries.py`, `tests/system/test_architecture.py`

**Interfaces (produces):**

```python
# scribe/system/architecture.py
UNKNOWN = "unknown"
def read_architecture(stream: BinaryIO) -> str | None   # None: not a PE or ELF file, or cut short
def file_architecture(path: Path) -> str | None         # the same for a file; OSError passes through
def app_architecture() -> str                           # UNKNOWN when it cannot be read
def computer_architecture() -> str | None               # None when the OS gives nothing
def display_name(architecture: str) -> str              # "x64", "ARM64", or the name as it is

# tests/fakes/binaries.py
def pe(machine: int) -> bytes      # "MZ", e_lfanew at 0x3C, "PE\0\0", little-endian u16 machine
def elf(machine: int) -> bytes     # 64-bit little-endian header, u16 e_machine at offset 18
PE_X64, PE_ARM64, PE_X86 = 0x8664, 0xAA64, 0x014C
ELF_X64, ELF_ARM64, ELF_X86 = 62, 183, 3
```

`read_architecture` seeks to the PE header address, so callers pass a seekable stream (`io.BytesIO` for packed files). Other machine values: `x86` for the two 32-bit ones above, otherwise `machine-0x01c4` style. ELF byte order comes from byte 5. `app_architecture` branches on `platform.system()`: Windows maps `sysconfig.get_platform()` (`win-amd64`, `win-arm64`; anything else lower-cased), every other system reads `sys.executable`. `computer_architecture` maps `amd64`/`x86_64` and `arm64`/`aarch64` from `platform.machine()`.

- [x] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (pe(PE_X64), "x86_64"),
        (pe(PE_ARM64), "aarch64"),
        (pe(PE_X86), "x86"),
        (elf(ELF_X64), "x86_64"),
        (elf(ELF_ARM64), "aarch64"),
        (elf(ELF_X86), "x86"),
        (pe(0x01C4), "machine-0x01c4"),
        (b"", None),
        (b"MZ", None),
        (b"#!/bin/sh\n", None),
        (elf(ELF_X64)[:19], None),
    ],
)
def test_reads_the_header(data: bytes, expected: str | None) -> None:
    assert read_architecture(io.BytesIO(data)) == expected


def test_x64_python_on_a_windows_arm64_computer(monkeypatch) -> None:
    # platform.system "Windows", sysconfig.get_platform "win-amd64", platform.machine "ARM64"
    assert app_architecture() == "x86_64"
    assert computer_architecture() == "aarch64"


def test_arm64_python_on_windows(monkeypatch) -> None: ...  # win-arm64 -> aarch64
def test_unsupported_windows_python_passes_through(monkeypatch) -> None: ...  # "win32" -> "win32"


def test_on_linux_the_interpreters_header_wins(monkeypatch, tmp_path) -> None:
    # sys.executable is a file holding elf(ELF_ARM64); platform.machine says "x86_64" and
    # _PYTHON_HOST_PLATFORM is "linux-x86_64"
    assert app_architecture() == "aarch64"


def test_an_unreadable_interpreter_is_unknown(
    monkeypatch, tmp_path
) -> None: ...  # missing file, and a text file
def test_computer_passes_unknown_names_through(
    monkeypatch,
) -> None: ...  # "RISCV64" -> "riscv64", "" -> None
def test_display_names() -> None: ...  # x64, ARM64, "riscv64" unchanged
```

- [x] **Step 2:** `uv run pytest tests/system/test_architecture.py` fails on import.
- [x] **Step 3:** Implement the module and the fakes.
- [x] **Step 4:** The same command passes.
- [x] **Step 5:** Commit `feat(core): read the architecture of the app, the computer and a file`.

## Task 2: The update check follows the installed build (T1.2, D2)

**Satisfies:** UPD, all five scenarios. (Installing the update and ending with a working build is Task 15.)

**Files:** Modify `src/scribe/jobs/kinds/update_check.py`, `src/scribe/jobs/kinds/__init__.py`, `src/scribe/server/services.py` (`_make_job_kinds`), `tests/jobs/test_update_check.py`, `ui/src/updates/updates.test.tsx`

**Interfaces:**
- Consumes: `app_architecture()`.
- Produces: `CheckForUpdate(updates, feed_url, app_version, platform_key, http=default_client, install_type: str = "unknown")`; `builtin_job_kinds(..., install_type: str = "unknown")`; `platform_key() -> str` keeps its signature.

- [x] **Step 1: Write the failing tests.** Add `platform` and `install_type` parameters to the test file's `kind()` helper, and a helper that builds a 0.2.0 feed from a list of entry names.

```python
def test_platform_key_uses_the_builds_architecture(monkeypatch) -> None:
    # system "Windows", machine "ARM64", app_architecture -> "x86_64"
    assert platform_key() == "windows-x86_64"


def test_x64_build_ignores_an_arm64_only_release() -> None:
    # platform "windows-x86_64", entries ["windows-aarch64", "windows-aarch64-nsis"]
    assert recorder.results == [(True, None)]


@pytest.mark.parametrize(
    "platform", ["windows-x86_64", "windows-aarch64", "linux-x86_64", "linux-aarch64"]
)
def test_each_platform_finds_its_own_entry(platform: str) -> None: ...  # feed("newer") -> v0.2.0


def test_an_entry_for_this_installer_type_only_is_enough() -> None:
    ...
    # entries ["windows-aarch64-nsis"]: found for install_type "nsis", not for "msi"


def test_an_unknown_install_type_uses_the_general_entry_only() -> None:
    ...
    # entries ["linux-aarch64-unknown"] -> none; ["linux-aarch64"] -> found


def test_an_unknown_architecture_finds_nothing() -> (
    None
): ...  # platform "linux-unknown", feed("newer")
def test_the_request_names_the_builds_platform() -> None:
    ...
    # user-agent == "MeetScribe/0.1.0 (windows-x86_64)" with install_type "nsis": the type is not sent


def test_services_pass_the_install_type() -> None:
    ...
    # build_services with SCRIBE_INSTALL_TYPE=nsis: the updates.check kind finds a "-nsis" only feed
```

- [x] **Step 2: Add the Vitest case** `a manual check says it failed and offers nothing when the release has no entry for this copy`: `checkForUpdate` rejects with `None of the fallback platforms were found`; the alert reads "The update check failed" and there is no Install button.
- [x] **Step 3:** `uv run pytest tests/jobs/test_update_check.py` fails. The Vitest case passes already: the page treats every updater error this way, and the test keeps it so.
- [x] **Step 4:** Implement. `_newer` looks for `{platform}-{install_type}` (skipped for `unknown`), then `{platform}`.
- [x] **Step 5:** Both suites pass. Commit `fix(updates): look for the installed build's architecture, not the computer's`.

## Task 3: Architectures in the bundle and the API (T2.1, D8)

**Satisfies:** BUNDLE (Architectures in the bundle), VIS (the core side).

**Files:** Modify `src/scribe/server/routes/diagnostics.py`, `tests/server/test_diagnostics_routes.py`; regenerate `ui/src/api/schema.d.ts`

**Interfaces (produces):** `GET /diagnostics/system`, `operation_id="getSystemInfo"`, model `SystemInfo(app_architecture: str, computer_architecture: str | None)` with display names. `info.json` gains both keys, with `"unknown"` for a computer that reports nothing. The route needs no data folder and no `Services`.

- [x] **Step 1: Write the failing tests:** native (`ARM64`/`ARM64`), x64 on ARM64 (`x64`/`ARM64`), unknown computer (`null` in the API, `"unknown"` in the bundle), 401 without the token, and an answer with no data folder. Change the exact key set in `test_exports_a_bundle` to include the two new keys.
- [x] **Step 2:** `uv run pytest tests/server/test_diagnostics_routes.py` fails.
- [x] **Step 3:** Implement, then run `pnpm gen:api`.
- [x] **Step 4:** Tests pass. Commit with the schema, then `pnpm gen:api && git diff --exit-code ui/src/api/schema.d.ts` exits 0. Message `feat(diagnostics): report the app's and the computer's architecture`.

## Task 4: The Diagnostics page shows both (T2.2, D8)

**Satisfies:** VIS, all three scenarios.

**Files:** Create `ui/src/diagnostics/queries.ts`; modify `ui/src/pages/DiagnosticsPage.tsx`, `ui/src/pages/DiagnosticsPage.test.tsx`

**Interfaces (produces):** `useSystemInfo()`, query key `['diagnostics', 'system']`.

- [x] **Step 1: Write the failing tests.** The file's `show()` helper gets a `GET` answer (default native ARM64), with a `response` field because `orThrow` reads it. Find each value through its term, "App architecture" and "Computer architecture".
  - native: both `ARM64`; mixed: `x64` and `ARM64`; `null`: `Unknown` for the computer, and the app's value still shown;
  - failed query: the core's `detail` in an alert, both buttons enabled, and Export still works.
- [x] **Step 2:** `pnpm --dir ui test DiagnosticsPage` fails.
- [x] **Step 3:** Implement with Chakra's `DataList` (`Root`, `Item`, `ItemLabel`, `ItemValue`) and `Banner` for the error. Add architectures to the sentence that says what a bundle holds.
- [x] **Step 4:** Tests pass, including the existing ones. Commit `feat(ui): show the app's and the computer's architecture`.

## Task 5: The sidecar build stops on a mismatch (T3.1, D3)

**Satisfies:** CORE: x64 Python on a Windows ARM64 computer; Mismatch on Linux; Interpreter and Linux kernel disagree; x64 tools throughout; Unknown architecture.

**Files:** Modify `scripts/build_sidecar.py`, `tests/scripts/test_build_sidecar.py`

**Interfaces:**
- Consumes: `app_architecture`, `file_architecture`, `display_name`.
- Produces: `target_triple() -> str` (now runs `rustc -vV` with `cwd=ROOT / "src-tauri"`); `interpreter_name(triple: str) -> str`; `check_interpreter(triple: str) -> None`; `check_result(path: Path, triple: str) -> None`. The last two raise `SystemExit`.

Order in `main`: remove the left-over values module, `check_interpreter`, read the registration values, freeze, `check_result` on `build/sidecar/scribe-core[.exe]`, copy. Supported: `x86_64` and `aarch64`, on `windows` and `linux` triples.

The message, exactly (D3), with the interpreter name built from `.python-version` and the triple:

```text
Python is x64 but the Rust target is ARM64 (aarch64-pc-windows-msvc). The core must match the shell. Run `uv python install cpython-3.15-windows-aarch64-none`, delete `.venv`, and run `uv sync --python cpython-3.15-windows-aarch64-none`.
```

- [x] **Step 1: Update the fixture.** `target_triple` returns `x86_64-unknown-linux-gnu`, `app_architecture` returns `x86_64`, `.python-version` (`3.15`) is written in `tmp_path`, and `FakePyInstaller` writes `elf(ELF_X64)` as its result file. Record copies instead of ignoring them.
- [x] **Step 2: Write the failing tests.**

```python
@pytest.mark.parametrize(("python", "triple", "name"), [
    ("x86_64", "aarch64-pc-windows-msvc", "cpython-3.15-windows-aarch64-none"),
    ("aarch64", "x86_64-pc-windows-msvc", "cpython-3.15-windows-x86_64-none"),
    ("x86_64", "aarch64-unknown-linux-gnu", "cpython-3.15-linux-aarch64-gnu"),
    ("aarch64", "x86_64-unknown-linux-gnu", "cpython-3.15-linux-x86_64-gnu"),
])
def test_a_mismatch_stops_before_pyinstaller(...) -> None:
    # SystemExit; "x64" and "ARM64" and the triple in the message; name appears twice;
    # no PyInstaller call; an existing file in src-tauri/binaries keeps its bytes

def test_the_message_is_the_documented_one(...) -> None: ...      # equality with the text above
def test_x64_throughout_on_an_arm64_computer_builds(...) -> None: ...  # platform.machine "ARM64"; copied
@pytest.mark.parametrize(...)
def test_an_unsupported_architecture_is_named(...) -> None: ...   # python "riscv64", python "unknown", triple "i686-pc-windows-msvc"
def test_a_result_of_the_wrong_architecture_is_not_copied(...) -> None: ...  # result elf(ELF_ARM64): SystemExit names both, old file kept
def test_left_over_values_go_when_the_architectures_differ(...) -> None: ...
def test_the_target_is_read_in_src_tauri(...) -> None: ...        # subprocess.run got cwd=ROOT/"src-tauri"
```

- [x] **Step 3:** `uv run pytest tests/scripts/test_build_sidecar.py` fails.
- [x] **Step 4:** Implement; the same command passes, including every existing test.
- [x] **Step 5:** `pnpm build:sidecar` still exits 0 on this machine. Commit `feat(build): stop when Python and the Rust target differ in architecture`.

## Task 6: Check finished files (T3.2, T3.3, D4)

**Satisfies:** NATIVE (Wrong architecture in a build), INST (A name without its architecture), CORE (Left-over core file).

**Files:** Create `scripts/check_arch.py`, `tests/scripts/test_check_arch.py`; modify `package.json`

**Interfaces (produces), the command line used by Tasks 8 to 10 and 15:**

```text
check_arch.py --expect ARCH [--packed] FILE...
check_arch.py --expect ARCH [--packed] --tree DIR
check_arch.py --expect ARCH --installer-names DIR
check_arch.py --sidecar
```

`ARCH` is `x86_64` or `aarch64`. Exit 0 prints how many files were checked; exit 1 prints one line per problem: `<file>: found <found>, expected <expected>`. A packed file is written `scribe-core.exe!_ssl.pyd`.

```python
def open_archive(path: Path) -> Archive | None   # PyInstaller's CArchiveReader, None when not an archive
class Archive(Protocol):
    toc: Mapping[str, object]
    def extract(self, name: str) -> bytes: ...
```

Rules:
- Named files must be PE or ELF; in a folder, other files are skipped. Symbolic links are skipped.
- `--packed` also checks everything in a PyInstaller file. With named files, a file that is not one is an error; in a folder, only those that are one get opened.
- `--tree` skips a file named `uninstall.exe`.
- `--sidecar` takes the expected value from each name in `src-tauri/binaries/` (`scribe-core-<triple>[.exe]`) and always looks inside.
- `--installer-names` looks at `.exe`, `.msi`, `.deb` and `.AppImage` files in any subfolder. Accepted: `x64` (exe, msi) and `amd64` (deb, AppImage) for x86_64; `arm64` (exe, deb) and `aarch64` (AppImage) for aarch64. The word must stand between `_` and one of `-`, `_`, `.`.
- Nothing to check is an error, in every mode.

- [x] **Step 1: Write the failing tests**, with files from `tests/fakes/binaries.py` and `open_archive` replaced by a fake holding a dict of names to bytes. PyInstaller is not installed for the test job; the real reader runs in Step 4 and in CI.
  - a right file passes; a wrong one is named with both architectures;
  - a wrong library inside a packed file, and inside a folder; a library without an extension is still found;
  - `uninstall.exe` that is x86 passes in a folder, and any other x86 file fails;
  - a text file passes in a folder and fails when named; a missing file fails;
  - an empty folder, a folder with only text files, and an empty `binaries/` all fail;
  - a sidecar whose name says `aarch64-pc-windows-msvc` and whose header says x64 fails; two correct sidecars for different targets pass;
  - names: `Meet Scribe_0.1.0_x64-setup.exe`, `_arm64-setup.exe`, `_x64_en-US.msi`, `_amd64.deb`, `_arm64.deb`, `_amd64.AppImage`, `_aarch64.AppImage` pass for their own architecture and fail for the other; `Meet Scribe_0.1.0-setup.exe` fails.
- [x] **Step 2:** `uv run pytest tests/scripts/test_check_arch.py` fails, then implement until it passes.
- [x] **Step 3:** Change `build` in `package.json` to `pnpm build:sidecar && uv run --group build python scripts/check_arch.py --sidecar && tauri build --config src-tauri/tauri.bundle.conf.json`. Extra arguments still reach `tauri build`, because it stays last. Add a test that reads `package.json` and checks this order.
- [x] **Step 4:** Run it on a real sidecar here: `--sidecar` exits 0, `--expect` with this machine's architecture and `--packed` exits 0, and `--expect` with the other one exits 1. Then copy the real file to a name with the other architecture's triple: `--sidecar` exits 1 and names it. Delete the copy.
- [ ] **Step 5 [ARM64 PC]:** the same with `--expect aarch64` (0) and `--expect x86_64` (1), and with an x64 program named `scribe-core-aarch64-pc-windows-msvc.exe` in place of the real one: `pnpm build`'s check step stops. Restore the real file.
- [x] **Step 6:** Commit `feat(build): check the architecture of finished files`.

---

# Part B: CI

## Task 7: ARM64 installer guard (T3.4, D11)

**Satisfies:** ARMONLY (the behaviour; Task 10 proves it).

**Files:** Create `src-tauri/nsis/arm64-only.nsh`, `src-tauri/tauri.arm64.conf.json`, `tests/scripts/test_arm64_installer_config.py`; modify `openspec/changes/add-arm64-support/design.md` (D11, decision 1 above)

- [x] **Step 1:** Update D11 in `design.md`: the silent guard is a section declared in the hook file, and why. Run `openspec validate add-arm64-support --strict`.
- [x] **Step 2: Write the failing test:** `tauri.arm64.conf.json` sets `bundle.windows.nsis.installerHooks` to `nsis/arm64-only.nsh`, that file exists under `src-tauri/`, and no other `src-tauri/tauri*.conf.json` names `installerHooks`.
- [x] **Step 3:** Write the config and the hook file. The order of events is the point here, so the structure is fixed:

```nsis
; Before any page: the reinstall page can remove the installed app, also with /P.
!define MUI_CUSTOMFUNCTION_GUIINIT Arm64OnlyGuiInit
Function Arm64OnlyGuiInit
  ${IfNot} ${IsNativeARM64}
    ; The template declares $PassiveMode after including this file, so read /P here.
    ClearErrors
    ${GetOptions} $CMDLINE "/P" $R9
    ${If} ${Errors}
      MessageBox MB_OK|MB_ICONSTOP "This installer is for ARM64 computers. Download the x64 installer instead."
    ${EndIf}
    SetErrorLevel 3
    Quit
  ${EndIf}
FunctionEnd

; Silent installs open no window. Declared first, so it runs before the template's WebView2
; section and before Section Install creates the app folder.
Section "-Arm64Only"
  ${IfNot} ${IsNativeARM64}
    SetErrorLevel 3
    Quit
  ${EndIf}
SectionEnd
```

  This structure was compiled with NSIS 3.09 against a reduced copy of the template's include order. The real template is compiled in Step 5 and Task 9.
- [x] **Step 4:** The test passes. Commit `feat(installer): refuse to install the ARM64 build on other computers`.
- [ ] **Step 5 [ARM64 PC]:** `pnpm build --bundles nsis --config src-tauri/tauri.arm64.conf.json` exits 0 without a warning from `arm64-only.nsh`, and the installer installs.

## Task 8: Test jobs on four systems (T4.1, D5)

**Satisfies:** PLAT, DEV (Dependency without ARM64 support; the checks half of Setting up Linux ARM64).

**Files:** Modify `.github/workflows/ci.yml`; create `tests/test_ci_workflow.py`

- [x] **Step 1: Write the failing test.** It reads `ci.yml` as text, as `test_release_workflow.py` does: python, ui and shell each name all four systems; every `uv sync --python` name in the matrix carries the version in `.python-version`; the API-types step has `if: matrix.os == 'ubuntu-latest'`.
- [x] **Step 2:** Use this matrix in all three jobs, and set `name: python (${{ matrix.os }})` (`ui`, `shell` alike), so that existing check names stay the same:

```yaml
include:
  - { os: ubuntu-latest, arch: x86_64, node: x64, python: cpython-3.15-linux-x86_64-gnu }
  - { os: windows-latest, arch: x86_64, node: x64, python: cpython-3.15-windows-x86_64-none }
  - { os: ubuntu-24.04-arm, arch: aarch64, node: arm64, python: cpython-3.15-linux-aarch64-gnu }
  - { os: windows-11-arm, arch: aarch64, node: arm64, python: cpython-3.15-windows-aarch64-none }
```

- [x] **Step 3: Add the tool checks**, all with `shell: bash`:
  - python: `uv sync --python ${{ matrix.python }}`, then check the real interpreter, because `.venv\Scripts\python.exe` is only a launcher:

```bash
python=$(uv run python -c "import sys; print(sys._base_executable, end='')")
uv run python scripts/check_arch.py --expect ${{ matrix.arch }} "$python"
```

  - ui: `[ "$(node -p process.arch)" = "${{ matrix.node }}" ]`.
  - shell: `rustc -vV | grep "^host: ${{ matrix.arch }}-"`, and `clang --version` first when `matrix.os == 'windows-11-arm'`.
- [x] **Step 4:** `uv run pytest tests/test_ci_workflow.py` and `uvx --from actionlint-py actionlint` pass. Commit `ci: test on Windows ARM64 and Linux ARM64`.
- [ ] **Step 5 [Actions]:** all 12 jobs pass, and the ARM jobs' logs show `aarch64`. Keep the run's address for the pull request.

## Task 9: Bundles for four systems (T4.2, D4, D5)

**Satisfies:** NATIVE (Wrong architecture in a build), INST (all scenarios, for what CI builds), DEV (packages half of Setting up Linux ARM64).

**Files:** Create `.github/actions/check-bundle/action.yml`; modify `.github/workflows/ci.yml`, `tests/test_ci_workflow.py`, `openspec/changes/add-arm64-support/design.md` (D4: the shared action)

**Interfaces (produces):** composite action `./.github/actions/check-bundle` with inputs `arch` (`x86_64` or `aarch64`) and `installers` (space-separated: `nsis`, `msi`, `deb`, `appimage`). It needs uv, the `build` group, and a finished `tauri build` in `src-tauri/target/release`.

What the action does, each check with `--expect ${{ inputs.arch }}`:
1. `--packed` on `src-tauri/binaries/scribe-core-*`; plain on `src-tauri/target/release/meet-scribe[.exe]`.
2. `--installer-names src-tauri/target/release/bundle`.
3. For each name in `installers`: exactly one matching file in `bundle/<name>/`, otherwise fail (Review Focus 4). Unpack it into its own new folder under `$RUNNER_TEMP`, then `--packed --tree` on that folder.

| Installer | Unpack |
|---|---|
| deb | `dpkg-deb -x FILE DIR` |
| appimage | `chmod +x`, then `FILE --appimage-extract` run inside DIR |
| nsis | pwsh: `Start-Process FILE -ArgumentList '/S',"/D=DIR" -Wait -PassThru`, exit code 0 |
| msi | pwsh: `Start-Process msiexec -ArgumentList '/a',"`"FILE`"",'/qn',"TARGETDIR=DIR" -Wait -PassThru`, exit code 0 |

- [ ] **Step 1: Extend the failing test:** the bundle job has the four entries below; the action runs after `tauri build` and before `upload-artifact`; `tauri.arm64.conf.json` is used by `windows-11-arm` only.

```yaml
include:
  - { os: windows-latest, arch: x86_64, bundles: nsis, installers: nsis, python: cpython-3.15-windows-x86_64-none }
  - { os: windows-11-arm, arch: aarch64, bundles: nsis, installers: nsis, python: cpython-3.15-windows-aarch64-none, config: --config src-tauri/tauri.arm64.conf.json }
  - { os: ubuntu-22.04, arch: x86_64, bundles: deb, installers: deb, python: cpython-3.15-linux-x86_64-gnu }
  - { os: ubuntu-22.04-arm, arch: aarch64, bundles: "deb,appimage", installers: deb appimage, python: cpython-3.15-linux-aarch64-gnu }
```

- [ ] **Step 2:** Write the action and the matrix. Before `pnpm build:sidecar`: `uv sync --group build --python ${{ matrix.python }}`, and `clang --version` on `windows-11-arm`. Install `patchelf` on Linux, as the release does. The "Frozen core starts" step stays as it is, for all four. On `windows-11-arm` also run `gh --version && jq --version`: the release needs both there, and this shows it before release day.
- [ ] **Step 3:** The test and `actionlint` pass. Commit `ci: build and check bundles for all four targets`.
- [ ] **Step 4 [Actions]:** `gh workflow run ci.yml --ref <branch>` (from a cloud session: `gh api -X POST repos/srprasanna/meet-scribe/actions/workflows/ci.yml/dispatches -f ref=<branch>`). All four entries pass, "Frozen core starts" included, and four artifacts are uploaded.
- [ ] **Step 5 [Actions]: Prove that the check can fail.** On a throwaway branch, set the `arch` of `ubuntu-22.04-arm` to `x86_64` and dispatch: the job fails and names a file with both architectures. Delete the branch.

## Task 10: The ARM64 installer refuses an x64 computer (T4.3, D11)

**Satisfies:** ARMONLY, scenarios "x64 computer with Meet Scribe installed" and "Silent install on an x64 computer". ("ARM64 computer" is proven by the NSIS check in Task 9 and by Task 15.)

**Files:** Modify `.github/workflows/ci.yml`, `tests/test_ci_workflow.py`

- [ ] **Step 1: Extend the failing test:** a job `arm64-installer-refused` with `runs-on: windows-latest` and `needs: bundle` downloads `bundle-windows-latest` and `bundle-windows-11-arm`.
- [ ] **Step 2:** Write the job in pwsh. Start every installer with `-PassThru` and wait at most 60 seconds, so that an unexpected dialog fails the job instead of hanging it. App folder: `$env:LOCALAPPDATA\Meet Scribe`.
  1. **Clean computer:** ARM64 installer with `/S`: exit code is not 0, and the app folder does not exist.
  2. Install the x64 artifact with `/S`: exit code 0. Record a SHA-256 of every file in the app folder.
  3. ARM64 installer with `/S`, then with `/P`: each exit code is not 0, and the recorded hashes are unchanged after each.
  4. **With a window:** ARM64 installer without arguments. Through UI Automation (`UIAutomationClient`), find the text `Download the x64 installer instead.` in a window of that process, close it, and check that the exit code is not 0 and the hashes are unchanged. `tasks.md` 4.3 does not list this, but ARMONLY requires the message.
  5. The installed `scribe-core.exe` still prints `READY`, started as in the "Frozen core starts" step.
- [ ] **Step 3:** The test and `actionlint` pass. Add step 2.4 to T4.3 in `tasks.md`. Commit `ci: check that the ARM64 installer refuses x64 computers`.
- [ ] **Step 4 [Actions]:** the job passes in a dispatched run.

---

# Part C: Release

## Task 11: The feed is written once, from all files (T5.1, D6)

**Satisfies:** FEED (Builds finish in any order; A signature is missing), UPD (feed side).

**Files:** Create `scripts/updater_manifest.py`, `tests/scripts/test_updater_manifest.py`

**Interfaces (produces):**

```python
@dataclass(frozen=True)
class ReleaseFile:
    name: str   # as GitHub stores it, e.g. "Meet.Scribe_0.1.0_x64-setup.exe"
    id: int

class ManifestError(ValueError): ...

def build_manifest(
    files: Sequence[ReleaseFile],
    signatures: Mapping[str, str],   # by the signed file's name, without ".sig"; content unchanged
    *, repo: str, version: str, notes: str, pub_date: str,
) -> dict[str, object]
```

Command line: `updater_manifest.py --assets assets.json --signatures DIR --repo OWNER/NAME --version X.Y.Z --notes FILE --out latest.json`. `assets.json` is a list of `{"name", "id"}`; DIR holds the `.sig` files under their asset names. `pub_date` is now, in UTC, as `2026-12-14T22:03:07.010Z`.

| File name ends with | Entry | Also `{os}-{arch}` |
|---|---|---|
| `_x64-setup.exe`, `_arm64-setup.exe` | `windows-x86_64-nsis`, `windows-aarch64-nsis` | yes |
| `_x64_en-US.msi` | `windows-x86_64-msi` | no |
| `_amd64.AppImage`, `_aarch64.AppImage` | `linux-x86_64-appimage`, `linux-aarch64-appimage` | yes |
| `_amd64.deb`, `_arm64.deb` | `linux-x86_64-deb`, `linux-aarch64-deb` | no |

`.sig` files and `latest.json` are skipped. Any other name, a name without `_{version}_`, two files for one entry, a file in the table without a signature, or a missing `{os}-{arch}` entry raises `ManifestError`, naming the file or platform. Key order: `version`, `notes`, `pub_date`, `platforms`.

- [ ] **Step 1: Write the failing tests.** The x64 part of the fixture copies the unpublished `v0.1.0` draft, which `tauri-action` made on 2026-12-14: asset ids 881966597 (setup.exe), 881966358 (msi), 881967143 (AppImage), 881966968 (deb).

```python
def test_x64_entries_are_what_tauri_action_writes() -> None:
    # exactly these six x64 keys: windows-x86_64, -nsis, -msi, linux-x86_64, -appimage, -deb
    assert (
        platforms["windows-x86_64"]
        == platforms["windows-x86_64-nsis"]
        == {
            "signature": SIGNATURES["Meet.Scribe_0.1.0_x64-setup.exe"],
            "url": "https://api.github.com/repos/srprasanna/meet-scribe/releases/assets/881966597",
        }
    )
    # linux-x86_64 points to 881967143, -msi to 881966358, -deb to 881966968


def test_the_order_of_the_files_does_not_matter() -> (
    None
): ...  # every permutation of the four platforms' groups
def test_each_entry_points_to_a_file_for_its_platform() -> None: ...
@pytest.mark.parametrize("platform", FOUR_PLATFORMS)
def test_a_missing_platform_is_named(platform) -> None: ...
@pytest.mark.parametrize("platform", FOUR_PLATFORMS)
def test_a_missing_signature_is_named(platform) -> None: ...
def test_a_missing_deb_or_msi_signature_fails_too() -> None: ...
def test_a_file_from_another_version_fails() -> None: ...  # Meet.Scribe_0.0.9_x64-setup.exe
def test_two_files_for_one_entry_fail() -> None: ...
def test_signatures_are_kept_byte_for_byte() -> None: ...  # a trailing newline stays
@pytest.mark.parametrize("platform", FOUR_PLATFORMS)
def test_the_update_check_accepts_the_feed(
    platform,
) -> None: ...  # CheckForUpdate at 0.0.9 records 0.1.0
def test_the_command_writes_the_file_and_fails_without_one() -> (
    None
): ...  # exit 1, no output file, message on stderr
```

- [ ] **Step 2:** `uv run pytest tests/scripts/test_updater_manifest.py` fails; implement until it passes.
- [ ] **Step 3:** Commit `feat(release): write the update feed from a release's files`.

## Task 12: Release in three jobs (T5.2, D6)

**Satisfies:** INST, NATIVE ("none of that build's files are added to a release"), FEED (One build fails; Release is not published automatically; Release already published).

**Files:** Modify `.github/workflows/release.yml`, `tests/test_release_workflow.py`, `openspec/changes/add-arm64-support/design.md` (D6: decision 2 above)

- [ ] **Step 1: Write the failing tests** on the workflow's text. Replace the split in `test_only_the_sidecar_build_step_gets_the_registrations` with a helper that returns `{job: (head, steps)}`: with three jobs, the old split would hide a job-level `env` in the previous job's last step. Then:

```python
def test_the_signing_key_reaches_the_tauri_build_only() -> None: ...
def test_tauri_action_only_builds() -> (
    None
): ...  # no tagName, releaseId, releaseDraft, releaseBody in the file
def test_files_are_checked_before_they_are_uploaded() -> (
    None
): ...  # tauri-action < check-bundle < upload step
def test_every_step_that_changes_a_release_checks_for_a_draft() -> None: ...
def test_the_feed_waits_for_every_build() -> (
    None
): ...  # needs: [draft, build]; no always(), no continue-on-error
def test_nothing_publishes() -> None: ...  # no "draft=false", "--draft=false", "release edit"
def test_runs_for_one_tag_do_not_overlap() -> (
    None
): ...  # group release-${{ github.ref }}, cancel-in-progress: false
def test_the_four_platforms_and_their_installers() -> None: ...
```

- [ ] **Step 2: `draft`** (`ubuntu-latest`; output `release_id`). Keep the tag check, and write `release_notes.py`'s output to a file instead of a step output. List the releases with the token (`gh api --paginate "repos/$GITHUB_REPOSITORY/releases?per_page=100"`; drafts cannot be fetched by tag) and pick those with this `tag_name`:
  - none: create it with `draft=true`, name `Meet Scribe v<version>` and `-F body=@<notes file>`;
  - one draft: delete each of its assets, then set its name and body again;
  - a published one, or more than one: `::error::` and exit 1, before anything is changed.
- [ ] **Step 3: `build`** (`needs: draft`):

```yaml
include:
  - { platform: windows-latest, arch: x86_64, installers: nsis msi, python: cpython-3.15-windows-x86_64-none, args: "" }
  - { platform: windows-11-arm, arch: aarch64, installers: nsis, python: cpython-3.15-windows-aarch64-none, args: "--bundles nsis --config src-tauri/tauri.arm64.conf.json" }
  - { platform: ubuntu-22.04, arch: x86_64, installers: deb appimage, python: cpython-3.15-linux-x86_64-gnu, args: "" }
  - { platform: ubuntu-22.04-arm, arch: aarch64, installers: deb appimage, python: cpython-3.15-linux-aarch64-gnu, args: "" }
```

  Steps in order: today's set-up; `clang --version` on `windows-11-arm`; `uv sync --group build --python ${{ matrix.python }}`; `pnpm build:sidecar` with the registrations; `check_arch.py --sidecar`; the config arguments with today's Windows signing, then `matrix.args`; `tauri-action` with `id: tauri`, the signing variables and `args` only; `check-bundle`; upload.
- [ ] **Step 4: The upload step** (bash; `TAG`, `RELEASE_ID` and `ARTIFACTS: ${{ steps.tauri.outputs.artifactPaths }}` through `env`):
  1. stop unless `gh api "repos/$GITHUB_REPOSITORY/releases/$RELEASE_ID" --jq .draft` prints `true`;
  2. delete an asset named `latest.json`, if there is one: it may point to files that are about to be replaced;
  3. for each path in the JSON list (turn `\` into `/`, drop `\r`), copy the file to a name with dots for spaces, and run `gh release upload "$TAG" "<copy>#<original name>" --clobber`. The label keeps today's display name, `Meet Scribe_0.1.0_x64-setup.exe`.
- [ ] **Step 5: `feed`** (`ubuntu-latest`, `needs: [draft, build]`): the same draft check; list the assets (`per_page=100`) into `assets.json`; download each `.sig` by id with `Accept: application/octet-stream`; run `updater_manifest.py` with the version and notes of the tag; upload `latest.json`.
- [ ] **Step 6:** Update the comment at the top of the file, and D6. `uv run pytest tests/test_release_workflow.py` and `uvx --from actionlint-py actionlint` pass.
- [ ] **Step 7:** Review the diff against T5.2's list. Commit `ci(release): check files before upload and write the feed once`. Do not push a tag.

---

# Part D: Documentation and verification

## Task 13: README (T6.1, T6.2, D7, D9)

**Satisfies:** DEV (Setting up Windows ARM64; Wrong Python on Windows ARM64; Setting up Linux ARM64), INST (Choosing a Windows installer; Choosing a Linux package).

**Files:** Modify `README.md`; create `tests/test_setup_docs.py`

- [ ] **Step 1: Write the failing tests:** every `cpython-X.Y-` name in README has the version in `.python-version`, and both ARM64 names from D9 are there; every `pnpm@X.Y.Z` equals `packageManager` in `package.json`, and there is at least one; the installer table names all seven file endings from Task 11's table.
- [ ] **Step 2: Write the sections:**
  - "ARM64 setup": every point of D9 with its commands, and for each tool how to confirm that it is ARM64. For a wrong Python: `uv run python -c "import sysconfig; print(sysconfig.get_platform())"` must print `win-arm64`; if not, delete `.venv` and run `uv sync --python cpython-3.15-windows-aarch64-none`.
  - Windows ARM64 build: `pnpm build --bundles nsis --config src-tauri/tauri.arm64.conf.json`, and why the config is needed.
  - "Which file to download": operating system, processor, file ending.
  - "pnpm exits silently": `npm install -g pnpm@10.28.0`, then `pnpm --version` in the project folder. State no cause.
  - "Distribution": the three release jobs, that all four platforms are required, that a failed job can be run again, and that a published version cannot be rebuilt.
- [ ] **Step 3:** Tests pass. Commit `docs: ARM64 setup, installer choice and release steps`.
- [ ] **Step 4 [ARM64 PC]:** run each documented Windows command. The last check prints `win-arm64`, and `pnpm --version` prints `10.28.0`.

## Task 14: Rules, changelog and what is untested (T6.3, T6.4, D10)

**Satisfies:** PLAT, DEV (native dependencies support all four targets).

**Files:** Modify `openspec/config.yaml`, `CLAUDE.md`, `CHANGELOG.md`, `docs/linux-untested.md`

- [ ] **Step 1:** `openspec/config.yaml`: the Platforms line becomes Windows 10 (2004+) and Windows 11 on x64, Windows 11 on ARM64, and Linux desktops running PipeWire on x64 and ARM64. Distribution lists the installers per target. Add a design rule, and the same rule under "Engineering rules" in `CLAUDE.md`: a new native dependency must support Windows x64, Windows ARM64, Linux x64 and Linux ARM64, and the design that adds it says how this was checked.
- [ ] **Step 2:** `openspec instructions design --change add-arm64-support --json` shows the platforms and the rule.
- [ ] **Step 3:** `CHANGELOG.md`: add the ARM64 entry under `## 0.1.0`. That version is still current, and its release is an unpublished draft.
- [ ] **Step 4:** `docs/linux-untested.md`: add an `add-arm64-support` table with what to try, for: installing and starting the deb and the AppImage on an ARM64 desktop (PLAT); both processes native (NATIVE); both values ARM64 on the Diagnostics page (VIS); an AppImage updating to a newer ARM64 AppImage (UPD); an x64 Linux copy updating to a release that adds ARM64 (PLAT).
- [ ] **Step 5:** `uv run pytest tests/test_release_notes.py tests/scripts` passes. Commit `docs: list ARM64 as supported and what is untested`.

## Task 15: Verification (T7.1 to T7.5)

**Satisfies:** the results that need real hardware: PLAT (Windows 11 on ARM64; Existing x64 users), NATIVE (Windows ARM64 build), UPD (x64 build on a Windows ARM64 computer: installs and works), VIS, DEV, ARMONLY (ARM64 computer).

- [ ] **Step 1 [ARM64 PC] (T7.1):** `pnpm check` and the Windows ARM64 build exit 0; `check_arch.py` passes on the core (`--packed`), the shell and the installer name.
- [ ] **Step 2 [ARM64 PC] (T7.2):** install and start that build. The window opens, the core is ready, Task Manager shows both processes as ARM64, Diagnostics shows ARM64 twice, and `check_arch.py --expect aarch64 --packed --tree` passes on the installed folder.
- [ ] **Step 3 [ARM64 PC] (T7.3):** install the x64 artifact from Task 9: Diagnostics shows x64 and ARM64.
- [ ] **Step 4 [ARM64 PC] (T7.4): real updates.** Use a throwaway key from `pnpm tauri signer generate`, and an uncommitted config with its `pubkey`, a local endpoint, `createUpdaterArtifacts` and `plugins.updater.dangerousInsecureTransportProtocol: true`. Build 0.1.0 and 0.1.1 for ARM64 and for x64 (x64 Python and x64 Rust). Change the version in all places that `tests/test_versions.py` compares, uncommitted. Make the feed with `updater_manifest.py` for all four platforms (the Linux files can be placeholders) and point its addresses at the local server. After each update the new version starts, and `--packed --tree` finds only that build's architecture. Then uninstall both, and delete the key, the config and the version changes; `git status` is clean.
- [ ] **Step 5 (T7.5):** `openspec validate add-arm64-support --strict` passes. Write a list for the pull request with one line per scenario: its test, its recorded result or its entry in `docs/linux-untested.md`.

---

## Requirement coverage

**Requirements with no task: none.** All ten map to a task:

| Requirement | Tasks |
|---|---|
| UPD | 1, 2, 11, 15 |
| BUNDLE | 3 |
| VIS | 1, 3, 4, 15 |
| PLAT | 8, 14, 15 |
| NATIVE | 6, 9, 12, 15 |
| CORE | 1, 5, 6 |
| INST | 6, 9, 12, 13 |
| ARMONLY | 7, 10, 15 |
| FEED | 11, 12 |
| DEV | 8, 9, 13, 14, 15 |

**Covered by a task, but not fully proven when the change is done:**

- **PLAT "Linux on ARM64" and NATIVE "Linux ARM64 build":** CI starts the frozen core and checks every file, but nobody opens the app on an ARM64 Linux desktop. Listed in `docs/linux-untested.md` (Task 14).
- **PLAT "Existing x64 users":** Task 15 updates an x64 copy on the ARM64 PC, under emulation. No task does it on a real x64 Windows computer. T7.5 allows an open entry only for Linux desktops, so either accept the emulated result for this scenario or add one check on an x64 PC.
- **FEED "One build fails", "Release already published" and "Release is not published automatically":** checked from the workflow's text and by review. They first run for real with the next tag, which design.md accepts as a risk.
