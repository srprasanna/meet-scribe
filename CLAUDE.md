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
- `ui/` — React 19 + Vite + TypeScript, Chakra UI v3, TanStack Query, zustand, zod (rules below). Talks to the core over HTTP on 127.0.0.1 using the endpoint + token from the `core_endpoint` Tauri command. Never calls vendor APIs directly.
- `src/scribe/` — Python core: all domain logic, OS integration, providers, storage. `scribe.server` is a thin HTTP layer over `scribe.core`.
- Core protocol: the shell sets `SCRIBE_CORE_TOKEN`, `SCRIBE_DATA_DIR` (per-user data folder) and `SCRIBE_INSTALL_TYPE` (`nsis`, `msi`, `appimage`, `deb` or `unknown`) and `SCRIBE_UPDATE_FEED` (the updater plugin's first endpoint in `tauri.conf.json`; unset means update checks are not set up); the core binds 127.0.0.1:0, prints `READY {"port": N}` on stdout, then `TRAY {"items": [...]}` (the whole tray menu, again on every change; item: `id`, `label`, `action` of `open`/`navigate`/`quit`/`retry`, optional `page`; the shell ignores malformed lines), then `SHOW {"page": "/x"}` whenever it wants the window forward (`page` optional: an app path starting with `/`; the shell ignores malformed lines and any other page), requires `Authorization: Bearer <token>` on every request, and exits when stdin closes. Do not change this without changing both sides and their tests.
- API types: pydantic models in `scribe.server` are the source of truth. After changing them run `pnpm gen:api` and commit `ui/src/api/schema.d.ts`; CI fails if it is stale. Never hand-write request/response types in the UI.
- Long-running or crash-prone work (such as audio capture) runs in a supervised child process of the core, not in the HTTP process.

## Extensibility: providers and adapters (fixed)
Adding a vendor (an LLM, a transcription service, a calendar, later a meeting bot) must mean extending what exists and implementing a few methods, nothing else.

- **One base class per provider kind** in `src/scribe/providers/<kind>/base.py` (`abc.ABC`). It owns everything shared by all vendors of that kind: the public methods callers use, timeouts, retries with backoff, mapping errors to `CredentialsRejected` / `VendorUnreachable` / `VendorFailed`, redaction, usage and cost reporting, capability checks, and converting results into the core's own types. Vendor-specific work is declared as `@abstractmethod` hooks that the public methods call (template method). Public methods are not overridden by vendors.
- **A new vendor is one module** `src/scribe/providers/<kind>/<vendor>.py`: a subclass of the kind's base implementing the abstract hooks, plus its `VendorDeclaration` (id, name, kind, capabilities, credential fields, connection tester), appended to `BUILTIN_VENDORS`. Its SDK is imported only there. Nothing in `scribe.core`, `scribe.server` or the UI changes to add a vendor. If adding one seems to need such a change, the base class is missing an extension point: add it to the base in the same change, never special-case the vendor in a caller.
- **Callers depend on the base class and on declared capabilities only**, never on a vendor module or `isinstance` of a vendor class. Optional features are capabilities: a caller checks the declaration first, and the base raises `NotSupported` for anything undeclared.
- **Every kind has a contract test suite** in `tests/providers/<kind>/test_contract.py`, parametrised over every registered vendor of that kind plus a fake. A new vendor passes it using recorded HTTP responses, with no network; tests against the real service are separate and marked `live`.
- Vendor modules never import each other. Code two vendors share goes into the base class or `src/scribe/providers/_common/`.
- A new provider kind is added to `ProviderKind`, with its `base.py` and contract suite, in the change that first needs it.
- OS adapters with one implementation per platform (audio capture, notifications) keep their `Protocol` in `scribe/core/ports.py`; where the platform implementations share behaviour, it goes in a base class next to them, following the same rules.

## Database (fixed)
SQLite, one file in the data folder, accessed only through `scribe.storage`. SQLAlchemy 2.1 for access, Alembic for migrations, pydantic for API and domain types. No SQLModel, no other ORM or query builder.

- **Models:** typed SQLAlchemy ORM models (`DeclarativeBase`, `Mapped[...]`, `mapped_column`) in `src/scribe/storage/models/`, one module per area. Use SQLAlchemy Core for bulk writes (e.g. transcript words in batches) and for anything the ORM does not model; raw SQL only for SQLite-specific objects such as FTS5 tables, and only inside migrations or `scribe.storage`.
- **Layering:** ORM models and sessions never leave `scribe.storage`. Storage functions take and return domain or pydantic types; `scribe.core` and `scribe.server` never import a model or a session. Convert rows with `Model.model_validate(row, from_attributes=True)` before the session ends. The API's pydantic models are not table definitions: renaming a column must not change the API.
- **Sessions:** one short session per request or job, opened through the storage layer's session context and closed before returning. Never keep a session or an ORM object across calls, threads or awaits. Writes happen in a transaction; a failure rolls the whole unit back.
- **Migrations:** every schema change is a new Alembic revision in `src/scribe/storage/migrations/`, drafted with `--autogenerate` and then reviewed by hand (autogenerate misses renames and some constraints). A released revision is never edited. SQLite table changes use Alembic batch mode. Each revision also sets `PRAGMA user_version` to its schema generation number (previous + 1): released app versions rely on it to refuse newer data and newer backups. CI runs `alembic check`, so models and migrations cannot drift.
- **Upgrade safety:** a test upgrades a database from every released schema generation, with data in it, to the latest, and restores a backup made by every released version. Before migrating, the app backs up the database (existing behaviour); a migration that fails leaves the old data untouched.
- Times are stored as UTC (ISO 8601 text or aware datetimes), never local time. Secrets never go in the database. Large files stay beside it, with only their details and relative path in a row.

## Engineering rules
- Python 3.15, `uv` for env/lock, `ruff` (lint+format), `pyright` strict on `src/scribe/core` and `src/scribe/providers`, `pytest`.
- Every OS-specific module sits behind a `Protocol` in `scribe/core/ports.py`; tests use fakes. No test may require real audio hardware, a real calendar, or a network call. Integration tests that do are marked `@pytest.mark.hardware` / `@pytest.mark.live` and skipped by default.
- Never log secrets, tokens, transcript text, or audio paths at INFO or above.
- A new native dependency must support Windows x64, Windows ARM64, Linux x64 and Linux ARM64, and the design that adds it says how this was checked.
- Secrets only via `scribe.secrets` (OS keyring). No plaintext keys in config, env files, or SQLite.
- Provider SDKs are imported only inside `scribe/providers/<kind>/<vendor>.py`.
- UI tooling: TypeScript strict (`~5.9`; tooling is not TS 7-compatible yet), oxlint, Vitest + Testing Library. Tests mock `ui/src/api/core.ts`, never a live core.
- Shell: `cargo fmt`, `cargo clippy -D warnings`, no `unwrap()`. Core stderr is logged at DEBUG only.
- Dev loop: `pnpm dev` (runs the core via `uv run`); full local check: `pnpm check`.

## UI stack (fixed)
React 19 + Vite, **Chakra UI v3**, **TanStack Query v5** for data owned by the core, **zustand** for shared client state, **zod** for runtime validation. Do not add another component library, CSS framework, data-fetching, state or validation library.

**Components and styling (Chakra UI v3)**
- Build all UI from Chakra components and style props. No new `.css` files, CSS modules, inline `style={{}}` or raw HTML controls (`<button>`, `<input>`, `<select>`) where a Chakra component exists.
- The design system lives in `ui/src/theme/system.ts` (`createSystem` + `defineConfig`). Colours, spacing, typography and reusable component styles (recipes) go there as tokens, semantic tokens and recipes. Components never hard-code colours or pixel values; use tokens and `colorPalette`.
- Light/dark mode comes from `next-themes` in `ui/src/theme/AppProvider.tsx`; components must look right in both. Use semantic tokens (e.g. `bg`, `fg`, `border`), not fixed colours.
- Chakra snippet components (toaster, tooltip, dialog wrappers, etc.) go in `ui/src/components/ui/`, added with `pnpm dlx @chakra-ui/cli snippet add <name> --outdir src/components/ui` (run from `ui/`). Import them via `@/components/ui/<name>`. Do not hand-write a snippet that the CLI provides.
- Accessibility: every control has a visible label or `aria-label`; dialogs and menus use Chakra's components so focus and keyboard handling are correct.
- Preflight (Chakra's CSS reset) is on; do not turn it off in `system.ts`. Fix any styling it affects with tokens and recipes.

**Data from the core (TanStack Query)**
- Everything the core owns (settings, providers, onboarding, data state, and later calendars and meetings) is read with `useQuery` and changed with `useMutation`. New code never fetches with `useEffect` + `useState`.
- Query and mutation hooks live in `ui/src/<feature>/queries.ts`. They get the client from `useCore()` and unwrap every openapi-fetch result with `orThrow` from `ui/src/api/query-client.ts`, so core errors arrive as `CoreApiError` (`code`, `detail`, `missing`). Show the user `detail`; branch on `code`.
- Query keys are arrays starting with the resource, matching the API path: `['providers']`, `['providers', vendorId]`. Every mutation invalidates the keys it affects on success.
- There is one query cache per run of the core: `CoreQueryProvider`, inside `CoreGate`'s per-run key. Never create another `QueryClient` in app code, and never run queries outside `CoreGate`. A restarted core starts with an empty cache by design.
- When the core gains an event stream, events invalidate queries; they do not write into stores.

**State (zustand)**
- Component-local state stays in `useState`/`useReducer`. Use zustand only for UI state shared across components that are not parent and child (for example a selected item, a panel being open, an in-progress wizard).
- One store per feature: `ui/src/<feature>/store.ts`, exporting a hook (`useXStore`). Components read with selectors (`useXStore(s => s.field)`), never the whole store.
- Do not use React Context for new shared state; use zustand. Context is only for wiring providers.
- Never copy data owned by the core into a store; read it through its query.
- Never put secrets, tokens or transcript text in a store, and never persist them (no zustand `persist` for any of these).

**Validation (zod)**
- Validate with zod at every untrusted boundary the generated API types do not cover: form input, Tauri event payloads, values read from `localStorage`/URL, and anything parsed from text. Use zod 4 (`import { z } from 'zod'`), and derive TypeScript types with `z.infer` rather than declaring them twice.
- Do not hand-write zod schemas for core API requests or responses; those types are generated from the core (`pnpm gen:api`). If runtime validation of API responses is ever needed, generate the zod schemas from the same OpenAPI document.

**Tests**
- Render components with `renderWithProviders` from `ui/src/test-utils.tsx`, not bare `render`; it supplies Chakra and a fresh query cache with retries off. Query by role and label (Testing Library), not by class or test id. Mock the core at the `queries.ts`/`useCore` boundary, never with a live core.

**Existing UI**
- Screens built in `add-foundation` pre-date this stack (plain HTML elements, React Context, `useEffect` fetching, no Chakra). Do not copy their patterns. When a change touches one of them, convert the parts it touches to this stack.
