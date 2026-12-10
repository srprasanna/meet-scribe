# Meet Scribe — Agent Working Agreement

## Source-of-truth split (read this first)
OpenSpec and Superpowers both want to own "the spec". They must not.

- **OpenSpec owns WHAT.** Requirements and scenarios live only in `openspec/specs/` (current truth) and `openspec/changes/<id>/` (proposed). If behaviour changes, the change folder changes first.
- **Superpowers owns HOW.** Implementation plans, TDD loops, reviews, branch finishing.
- **Do not run `superpowers:brainstorming` for a change that already has an OpenSpec proposal.** Go straight to `superpowers:writing-plans`, feeding it `proposal.md`, `design.md`, `tasks.md` and the spec deltas of that change. Brainstorming is only for ideas that do not yet have a change folder; its output becomes an OpenSpec change, not a `docs/superpowers/specs/*` file.
- Plans go to `docs/plans/YYYY-MM-DD-<change-id>.md` and must reference the change id and each requirement they satisfy.
- A change is done when: all tasks checked, `openspec validate <id> --strict` passes, `superpowers:verification-before-completion` evidence is in the PR, then `openspec archive <id>`.


## Architecture (fixed)
Tauri 2 shell (Rust) + React/TypeScript UI + Python core running as a sidecar process.
- `src-tauri/` — Rust shell: window, tray, single instance, starting/supervising the core. **No business logic in Rust.**
- `ui/` — React + Vite + TypeScript. Talks to the core over HTTP on 127.0.0.1 using the endpoint + token from the `core_endpoint` Tauri command. Never calls vendor APIs directly.
- `src/scribe/` — Python core: all domain logic, OS integration, providers, storage. `scribe.server` is a thin HTTP layer over `scribe.core`.
- Core protocol: the shell sets `SCRIBE_CORE_TOKEN`, `SCRIBE_DATA_DIR` (per-user data folder) and `SCRIBE_INSTALL_TYPE` (`nsis`, `msi`, `appimage`, `deb` or `unknown`); the core binds 127.0.0.1:0, prints `READY {"port": N}` on stdout, then `TRAY {"items": [...]}` (the whole tray menu, again on every change; item: `id`, `label`, `action` of `open`/`navigate`/`quit`/`retry`, optional `page`; the shell ignores malformed lines), requires `Authorization: Bearer <token>` on every request, and exits when stdin closes. Do not change this without changing both sides and their tests.
- API types: pydantic models in `scribe.server` are the source of truth. After changing them run `pnpm gen:api` and commit `ui/src/api/schema.d.ts`; CI fails if it is stale. Never hand-write request/response types in the UI.
- Long-running or crash-prone work (audio capture, local models) runs in a supervised child process of the core, not in the HTTP process.

## Engineering rules
- Python 3.15, `uv` for env/lock, `ruff` (lint+format), `pyright` strict on `src/scribe/core` and `src/scribe/providers`, `pytest`.
- Every OS-specific module sits behind a `Protocol` in `scribe/core/ports.py`; tests use fakes. No test may require real audio hardware, a real calendar, or a network call. Integration tests that do are marked `@pytest.mark.hardware` / `@pytest.mark.live` and skipped by default.
- Never log secrets, tokens, transcript text, or audio paths at INFO or above.
- Secrets only via `scribe.secrets` (OS keyring). No plaintext keys in config, env files, or SQLite.
- Provider SDKs are imported only inside `scribe/providers/<kind>/<vendor>.py`.
- UI: TypeScript strict (`~5.9`; tooling is not TS 7-compatible yet), oxlint, Vitest + Testing Library. Tests mock `ui/src/api/core.ts`, never a live core.
- Shell: `cargo fmt`, `cargo clippy -D warnings`, no `unwrap()`. Core stderr is logged at DEBUG only.
- Dev loop: `pnpm dev` (runs the core via `uv run`); full local check: `pnpm check`.
