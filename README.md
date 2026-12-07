# Meet Scribe

Local-first meeting scribe for Windows and Linux. Tauri 2 shell, React UI, Python core as a sidecar.

```
src-tauri/   Rust shell: window, single instance, starts and supervises the core
ui/          React + Vite + TypeScript
src/scribe/  Python core (domain, OS integration, providers) + thin HTTP API (scribe.server)
openspec/    Specs (what). docs/plans/ — Superpowers plans (how). See CLAUDE.md.
scripts/     build_sidecar.py — freezes the core for bundling
```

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

## Distribution (before first release)

- Change `identifier` in `src-tauri/tauri.conf.json` from the `com.example.meetscribe` placeholder. It is baked into install paths and app data locations, so changing it after users install breaks upgrades.
- Replace the default icons: `pnpm tauri icon path/to/icon.png`.
- Windows code signing (otherwise SmartScreen warns) and Tauri's updater plugin are not set up yet.
- The core is frozen with PyInstaller `--onefile`, which unpacks on every start (~1–2 s). Switch to `--onedir` if startup time matters.
