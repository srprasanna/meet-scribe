# Design

## Context

See proposal.md for why. Current state, read from `ui/src`:

- Screens use `<button>`, `<input>`, `<nav>`, `<section role=…>` and one inline `style` (release notes `<pre>` in `updates/UpdatePanel.tsx`). `index.css` sets a font, `color-scheme` and body padding.
- `system.ts` has empty tokens and `preflight: false`. `AppProvider` and `renderWithProviders` already wrap Chakra.
- Update state: `useUpdates(core, coreState)` holds `view`, `status`, `update`, `install`, `postponed` plus refs (`current`, `state`, `checking`, `downloaded`, `installing`) and two effects (poll, window focus). `UpdatesProvider` runs it once above the core gate; `useUpdatesContext` and `useAvailable` read it. Consumers: `App.tsx`, `CoreGate.tsx`, `InstallControls`, `UpdatePanel`, `useAvailable`.
- Existing tests query by role and label, and mock `api/core.ts`, `api/shell.ts` and `api/updates.ts`.

Layer ownership: everything here is UI. The Rust shell and Python core are untouched.

## Goals / Non-Goals

**Goals:**
- Every `add-foundation` screen uses Chakra components, tokens and recipes; update state lives in a zustand store; preflight is on; the suite passes.
- Behaviour is identical, including focus order, roles, accessible names, disabled states and text.

**Non-Goals:**
- Moving `CoreContext` or `DataActionsContext` (see proposal). Adding zod schemas. Moving existing `useEffect`/`useState` data loading to TanStack Query: screens keep their current fetching, and no data-fetching library is added. Visual redesign.

## Decisions

**1. Chakra components per screen.** `Container`/`Stack`/`Heading`/`Text` for layout and text; `Button` for every button; `Field` + `Input`/`Checkbox`/`Switch` (snippets in `components/ui/`) for forms (`StartAtLogin`, `AutoCheck`, vendor keys, onboarding); `Alert` for `role="alert"`/`status` sections (CoreGate failure, data results, new-step and update banners); `Dialog` snippet for `Confirmation`; `List` for item lists; `Code` for paths; `Box as="pre"` with `whiteSpace="pre-wrap"` for release notes; `Progress` only if the current text percentage is kept as text too. Nav stays a `<nav aria-label="Main">` (`Box as="nav"`) with `aria-current` kept on its buttons. Snippets come from `pnpm dlx @chakra-ui/cli snippet add <name> --outdir src/components/ui` and are not hand-written. Rejected: wrapping raw elements with style props (breaks the "no raw controls" rule).

**2. Tokens and recipes in `system.ts`.** Add semantic tokens for the banner surfaces and page padding that `index.css` provided, and a recipe or slot recipe only where a style repeats across screens (the status/alert banner). Components use `colorPalette` and semantic tokens, never colours or pixels. Checked in light and dark.

**3. Updates store (zustand).** `ui/src/updates/store.ts` exports `useUpdatesStore`. State: `view`, `status`, `update`, `install`, `postponed`; actions: `checkNow`, `startInstall`, `postpone`, plus an internal `attach(core, coreState)` that records the current client and core state. The refs become module-level or store-closure variables (`checking`, `downloaded`, `installing`, current core/state) so they stay out of rendered state. Components read with selectors; `useAvailable` becomes a selector hook. The polling interval and focus listener move to a small `UpdatesRunner` component (or a hook it calls) mounted where `UpdatesProvider` is now (inside `CoreGate`, above the status gate) and calls `attach` on `core`/`coreState` change; it replaces `UpdatesProvider` so the lifetime is unchanged. The store holds no secrets and is not persisted. It does hold the core's `UpdatesInfo`, which the rules allow only if refreshed when the core changes it; that is what poll, focus and post-check refresh already do, and the last view is deliberately kept while there is no core (existing behaviour). The store's `Update` object is the updater plugin's handle, not core data.
  Alternatives: keep `useUpdates` as a hook and only swap Context for a store that mirrors it (two sources of truth, rejected); move all logic into the `Runner` component (hard to test, rejected).
  Tests: a `resetUpdatesStore()` helper in test utils so each test starts clean, since a store outlives a render, unlike Context. Existing update tests keep their assertions and swap `UpdatesProvider` for the runner.

**4. Order and preflight.** Convert in slices, each leaving `pnpm check` green: (a) tokens and snippets, (b) updates store, (c) screens, (d) delete `index.css`, (e) enable preflight. Preflight last because it strips default control styling that unmigrated screens rely on. After enabling it, review each screen by eye in both colour modes since reset changes margins, list styles and heading sizes that Chakra components then re-set.

**5. Tests.** Switch bare `render` to `renderWithProviders`. Queries stay by role and label. A query changes only where Chakra changes the role or name (for example, a `Dialog` replacing the current confirmation markup); assertions about behaviour do not change. No test is deleted or skipped.

**6. zod.** No new schema: none of these screens parse text, `localStorage`, URL or Tauri payloads beyond what `api/` already types. Form input that is validated by hand today keeps its logic.

## Risks / Trade-offs

- [Chakra changes roles, names or focus (dialog, checkbox, switch)] → keep accessible names identical, run the full suite per slice, and check keyboard flow manually for Confirmation and onboarding.
- [Store moves timers and refs out of React lifecycle; StrictMode double-mount could start two pollers] → `attach` is idempotent and the runner clears its interval and listener on cleanup; add a test that remount does not double-poll.
- [Store state leaking between tests] → reset helper, used in `beforeEach`.
- [Preflight alters unconverted corners] → it is the last step and covered by a visual pass; if a regression shows, fix it with tokens, not by turning preflight off.
- [Large diff] → one PR per slice if review needs it; slices are independent after (a).

## Migration Plan

Pure client refactor; ships with the next UI build. No data, config or API migration. Rollback is a revert of the commits.

## Open Questions

- Whether `DataActionsContext` should follow in a later change (it is shared state held in Context; left alone here).
