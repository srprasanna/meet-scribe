# Meet Scribe

Local-first meeting scribe for Windows and Linux. Tauri 2 shell, React UI, Python core as a sidecar.

```
src-tauri/   Rust shell: window, single instance, starts and supervises the core
ui/          React + Vite + TypeScript
src/scribe/  Python core (domain, OS integration, providers) + thin HTTP API (scribe.server)
openspec/    Specs (what). docs/plans/ — Superpowers plans (how). See CLAUDE.md.
scripts/     build_sidecar.py — freezes the core for bundling
```

Meet Scribe collects no telemetry, usage analytics or crash reports. See the [privacy policy](PRIVACY.md).

## Prerequisites

- Python tooling: [uv](https://docs.astral.sh/uv/)
- Node 22.19+ (or 24 LTS) + pnpm 10
- Rust stable (`rustup`)
- OpenSpec: `npm i -g @fission-ai/openspec@latest`
- **Windows:** Microsoft C++ Build Tools, WebView2 (preinstalled on Windows 11)
- **Linux (Debian/Ubuntu):** `sudo apt install libwebkit2gtk-4.1-dev libayatana-appindicator3-dev librsvg2-dev libxdo-dev libssl-dev build-essential`

## Run

```bash
uv sync && pnpm install
pnpm dev            # Vite + Tauri; the shell starts the core with `uv run python -m scribe`
pnpm check          # Python, UI and Rust checks
pnpm gen:api        # after changing API models in scribe.server
pnpm build          # freezes the core, then builds installers (NSIS/MSI on Windows, deb/AppImage on Linux)
```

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
`version` in `src-tauri/tauri.conf.json`. It publishes a **draft** GitHub Release with installers,
`.sig` files and `latest.json` (the updater feed). Review the draft, then publish it; installed apps
only see versions from published releases.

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
