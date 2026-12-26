# Meet Scribe

Local-first meeting scribe for Windows and Linux, on x64 and ARM64. Tauri 2 shell, React UI, Python core as a sidecar.

```
src-tauri/   Rust shell: window, single instance, starts and supervises the core
ui/          React + Vite + TypeScript
src/scribe/  Python core (domain, OS integration, providers) + thin HTTP API (scribe.server)
openspec/    Specs (what). docs/plans/ — Superpowers plans (how). See CLAUDE.md.
scripts/     build_sidecar.py — freezes the core for bundling; check_arch.py — checks finished files
```

Meet Scribe collects no telemetry, usage analytics or crash reports. See the [privacy policy](PRIVACY.md).

## Which file to download

| Operating system | Processor | File name ends with |
|---|---|---|
| Windows 10 (2004+) or 11 | x64 (Intel, AMD) | `_x64-setup.exe`, or `_x64_en-US.msi` |
| Windows 11 | ARM64 (such as Snapdragon) | `_arm64-setup.exe` |
| Debian, Ubuntu | x64 | `_amd64.deb` |
| Debian, Ubuntu | ARM64 | `_arm64.deb` |
| Other Linux with PipeWire | x64 | `_amd64.AppImage` |
| Other Linux with PipeWire | ARM64 | `_aarch64.AppImage` |

The x64 build also runs on Windows ARM64, under emulation, and keeps updating to x64 builds. To
change to ARM64, run the ARM64 installer. The Diagnostics page shows what the app and the computer
are. The ARM64 installer refuses to run on an x64 computer.

## Prerequisites

- Python tooling: [uv](https://docs.astral.sh/uv/)
- Node 22.19+ (or 24 LTS) + pnpm 10
- Rust stable (`rustup`)
- OpenSpec: `npm i -g @fission-ai/openspec@latest`
- **Windows:** Microsoft C++ Build Tools, WebView2 (preinstalled on Windows 11)
- **Linux (Debian/Ubuntu):** `sudo apt install libwebkit2gtk-4.1-dev libayatana-appindicator3-dev librsvg2-dev libxdo-dev libssl-dev build-essential`
- **ARM64:** see [ARM64 setup](#arm64-setup)

## Run

```bash
uv sync && pnpm install
pnpm dev            # Vite + Tauri; the shell starts the core with `uv run python -m scribe`
pnpm check          # Python, UI and Rust checks
pnpm gen:api        # after changing API models in scribe.server
pnpm build          # freezes the core, then builds installers (NSIS/MSI on Windows, deb/AppImage on Linux)
```

### pnpm exits silently

If `pnpm` prints nothing and does nothing in the project folder, install the exact version that
`packageManager` in `package.json` names, then check that pnpm prints it there:

```bash
npm install -g pnpm@10.28.0
pnpm --version      # 10.28.0
```

## ARM64 setup

The core must have the same architecture as the shell, so every tool must be ARM64. An x64 tool runs
under emulation on Windows without saying so. `pnpm build` stops when Python and Rust differ.

### Windows 11 on ARM64

1. **Visual Studio Build Tools** with the ARM64 C++ tools
   (`Microsoft.VisualStudio.Component.VC.Tools.ARM64`).
2. **clang**, on PATH: the updater's TLS library needs it on Windows ARM64 only. `clang --version`
   prints a target that starts with `aarch64`.
3. **Rust:** `rustup default stable-aarch64-pc-windows-msvc`. `rustc -vV` prints
   `host: aarch64-pc-windows-msvc`.
4. **Node:** the ARM64 installer. `node -p process.arch` prints `arm64`.
5. **pnpm:** `npm install -g pnpm@10.28.0`.
6. **uv:** a current ARM64 build, before any other `uv` on PATH; `Get-Command uv -All` lists them.
   An old one offers only early versions of Python 3.15: 0.9.26 stops at 3.15.0a5.
7. **Python and the project:**

   ```powershell
   uv python install cpython-3.15-windows-aarch64-none
   uv sync --python cpython-3.15-windows-aarch64-none
   uv run python -c "import sysconfig; print(sysconfig.get_platform())"
   ```

   The last line must print `win-arm64`. If it prints `win-amd64`, the environment uses x64 Python:
   delete the `.venv` folder and run the `uv sync` line again.

`pnpm dev` and `pnpm check` work as on x64. Build the installer with:

```powershell
pnpm build --bundles nsis --config src-tauri/tauri.arm64.conf.json
```

The config adds the check that keeps this installer off x64 computers, where it would replace a
working app with one that cannot start. There is no MSI for ARM64.

### Linux on ARM64

The packages are the same as on x64. For Python:

```bash
uv python install cpython-3.15-linux-aarch64-gnu
uv sync --python cpython-3.15-linux-aarch64-gnu
uv run python -c "import sysconfig; print(sysconfig.get_platform())"   # linux-aarch64
```

`rustc -vV` prints `host: aarch64-unknown-linux-gnu`, and `node -p process.arch` prints `arm64`.
`pnpm build` makes the deb and the AppImage.

## Spec workflow

```bash
openspec new change <change-id>
openspec instructions proposal --change <change-id>
openspec status --change <change-id>
openspec validate <change-id> --strict
# superpowers:writing-plans -> docs/plans/YYYY-MM-DD-<change-id>.md, implement, verify
openspec archive <change-id>
```

## Distribution

Releases are built by `.github/workflows/release.yml` when you push a tag `vX.Y.Z` that matches
`version` in `src-tauri/tauri.conf.json`. It makes a **draft** GitHub Release with installers,
`.sig` files and `latest.json` (the updater feed). Review the draft, then publish it; installed apps
only see versions from published releases.

It works in three steps:
1. `draft` makes the draft. If a draft for the tag is there already, it **deletes all its files**.
2. `build` runs on Windows and Linux, x64 and ARM64. Each build uploads its files only after the
   architecture of everything in them has been checked.
3. `feed` writes `latest.json`, and only if all four builds succeeded. A draft without `latest.json`
   is not complete: do not publish it.

If a job fails, use "Re-run failed jobs". A version that is published cannot be built again; release a
new version instead.

### Updater (one-time)
1. `pnpm tauri signer generate -w ~/.tauri/meet-scribe.key` (set a password).
2. Put the contents of `~/.tauri/meet-scribe.key.pub` into `plugins.updater.pubkey` in `src-tauri/tauri.conf.json`.
3. Add repo secrets `TAURI_SIGNING_PRIVATE_KEY` (contents of the `.key` file) and `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`.
4. Back up the private key and password somewhere durable. If you lose them, installed copies can never update again.

Update-capable bundles: NSIS/MSI on Windows, AppImage on Linux. `.deb` installs do not self-update.

### Windows code signing (Azure Artifact Signing)
1. Create an Artifact Signing account + identity validation + certificate profile in Azure.
2. Create an app registration (service principal) with the *Artifact Signing Certificate Profile Signer* role on the account.
3. Repo secrets: `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_CLIENT_SECRET`.
   Repo variables: `AZURE_SIGNING_ENDPOINT`, `AZURE_SIGNING_ACCOUNT`, `AZURE_SIGNING_PROFILE`.
4. Signing switches on automatically when all three variables are set. Tauri signs the app, the bundled
   Python core and the installers.

SmartScreen still warns on early releases until the publisher identity builds reputation; that is
expected for every certificate type since 2024.

### Releasing
Bump `version` in `src-tauri/tauri.conf.json` (keep `src-tauri/Cargo.toml` and `pyproject.toml` in step),
commit, then `git tag vX.Y.Z && git push --tags`.

### Still open
- Replace the default icons: `pnpm tauri icon path/to/icon.png`.
- The core is frozen with PyInstaller `--onefile`, which unpacks on every start (~1–2 s) and is
  sometimes flagged by antivirus heuristics. Revisit before wide distribution.

## License

Source-available under the [PolyForm Shield License 1.0.0](LICENSE.md). You may use, modify and
share meet-scribe for any purpose, including at work, **except** to provide a product that competes
with it (for example a rebranded or forked meeting scribe, paid or free). For other terms, contact
the copyright holder via https://github.com/srprasanna.

Contributions: by submitting a pull request you agree that the copyright holder may license your
contribution under these terms and under other terms of their choosing.
