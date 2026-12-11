# refactor-ui-to-chakra Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Convert every screen built in `add-foundation` to Chakra UI v3, move the update state from React Context to zustand, and turn Chakra preflight on, with no behaviour change.

**Architecture:** UI-only refactor under `ui/src`. Foundation first (snippets, tokens), then the updates store (state move, same props and behaviour), then one task per screen so each is reviewable alone, and finally deletion of `index.css` and enabling preflight. Rust shell, Python core and `schema.d.ts` are untouched.

**Tech Stack:** React 19, Vite, Chakra UI v3 (`@chakra-ui/react` ^3.38, snippets via `@chakra-ui/cli`), zustand ^5, Vitest + Testing Library, TypeScript ~5.9, oxlint.

**Spec:** `openspec/changes/refactor-ui-to-chakra/` (`proposal.md`, `design.md`, `tasks.md`). `skip_specs: true`: no spec deltas.

**Change id:** `refactor-ui-to-chakra`. Requirements the tasks satisfy (from `proposal.md` "What Changes"):

| Id | Requirement |
|----|-------------|
| R1 | Every `add-foundation` screen is built from Chakra components and style props: no raw `<button>`, `<input>`, `<select>`, no inline `style={{}}` |
| R2 | Snippets added with the Chakra CLI into `ui/src/components/ui/`; colours, spacing and repeated styles live in `ui/src/theme/system.ts` as tokens, semantic tokens, recipes |
| R3 | `UpdatesContext`/`UpdatesProvider` replaced by a zustand store, `ui/src/updates/store.ts`, read with selectors; logic unchanged |
| R4 | `ui/src/index.css` removed; its layout moves onto Chakra |
| R5 | Chakra preflight turned on (delete `preflight: false`) as the last step |
| R6 | No behaviour change; existing tests keep passing |

## Global Constraints

- Tests: every task ends with `pnpm test`, `pnpm typecheck` and `pnpm lint` green (run in `ui/`), with **no assertion changed, no test deleted or skipped**. The only test edits allowed: swap `render` for `renderWithProviders` (from `ui/src/test-utils.tsx`), swap `UpdatesProvider` for `UpdatesRunner` (Task 2 only), and add the store reset in `beforeEach`. If a query stops matching, fix the component so its role and accessible name are unchanged; do not edit the query.
- Accessible names, roles (`alert`, `status`), `aria-current`, button and label text, disabled conditions and focus behaviour stay identical.
- No new `.css` files, CSS modules, inline `style={{}}`, or raw `<button>`/`<input>`/`<select>`. No hard-coded colours or pixel values: tokens, semantic tokens and `colorPalette` only. Light and dark must both look right.
- Snippets only via `pnpm dlx @chakra-ui/cli snippet add <name> --outdir src/components/ui` (run in `ui/`), imported as `@/components/ui/<name>`. Never hand-write a snippet the CLI provides.
- zustand: one store per feature, `ui/src/<feature>/store.ts`, hook `useXStore`, read with selectors only, never `persist`, no secrets/tokens/transcript text in it. No new React Context.
- Do not add any library (no TanStack Query, no other component or state library). Screens keep their current `useEffect`/`useState` fetching.
- Do not touch `CoreContext` (`api/client.ts`) or `DataActionsContext` (`data-actions.ts`); `DataActions.tsx` is restyled only.
- Do not change `src/api/schema.d.ts`, the core, or `src-tauri/`.
- Commits: conventional style, ending with `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`. One commit per task.
- Work on a branch `refactor/ui-to-chakra` off `main`.

## Review Focus

1. StrictMode double mount of the updates runner: must not start two pollers or two focus listeners (test in Task 2).
2. Update store leaking state between tests or core restarts: last `view` must stay while there is no core (existing behaviour), and nothing else may (test in Task 2).
3. Release notes are untrusted text: must render as text, never HTML, and keep line breaks (test in Task 5).
4. Confirmation dialog: focus starts on Cancel, Escape and Cancel dismiss without acting, Confirm stays disabled while `disabled` (tests in Task 6).
5. Both colour modes: no component may rely on a fixed colour; checked by eye in Task 12 after preflight.

---

## Task 1: Foundation: baseline, snippets, tokens (R2, R6)

**Files:**
- Modify: `ui/src/theme/system.ts`, `ui/package.json` only if the CLI adds a dependency
- Create: `ui/src/components/ui/{dialog,field,checkbox,alert}.tsx` (added by the CLI)
- Test: none new

**Interfaces:**
- Produces: `@/components/ui/dialog` (Dialog snippet wrappers), `field`, `checkbox`, `alert`; semantic tokens `bg.banner`, `border.banner` and a `banner` recipe in `system.ts` for the status/alert banner used across screens. Later tasks add further snippets with the same command when they need one.

- [ ] **Step 1: Record the baseline.** On the new branch, in `ui/`: `pnpm test && pnpm typecheck && pnpm lint`. Expected: all pass. If not, stop and report; do not start.
- [ ] **Step 2: Confirm the `@/` alias resolves** (`vite.config.ts` and `tsconfig.app.json` paths). If missing, add it to both; verify with `pnpm typecheck`.
- [ ] **Step 3: Add the snippets.** From `ui/`: `pnpm dlx @chakra-ui/cli snippet add dialog field checkbox alert --outdir src/components/ui`. Expected: four files created.
- [ ] **Step 4: Add the banner tokens and recipe to `system.ts`** under `theme.semanticTokens.colors` (`bg.banner`, `border.banner`, each with `_light`/`_dark` values from Chakra's palette tokens, not literals) and `theme.recipes.banner` (padding, border, radius from spacing tokens). Leave `preflight: false` for now.
- [ ] **Step 5: Verify** `pnpm test && pnpm typecheck && pnpm lint` pass unchanged.
- [ ] **Step 6: Commit** `chore(ui): add Chakra snippets and banner tokens (refactor-ui-to-chakra)`.

## Task 2: Updates store replaces UpdatesContext (R3, R6)

**Files:**
- Create: `ui/src/updates/store.ts`, `ui/src/updates/UpdatesRunner.tsx`, `ui/src/updates/store.test.ts`
- Modify: `ui/src/updates/useAvailable.ts`, `ui/src/updates/InstallControls.tsx`, `ui/src/updates/UpdatePanel.tsx`, `ui/src/App.tsx`, `ui/src/CoreGate.tsx`, `ui/src/test-utils.tsx`, `ui/src/updates/updates.test.tsx`, `ui/src/updates/AutoCheck.test.tsx`
- Delete: `ui/src/updates/UpdatesContext.tsx`, `ui/src/updates/useUpdates.ts` (its exports `POLL_MS`, `RECHECK_MS`, `notesOf`, `InstallState`, `CheckStatus`, `UpdatesView` move to `store.ts`)

**Interfaces:**
- Produces in `store.ts`:
  - `useUpdatesStore: UseBoundStore<StoreApi<UpdatesState>>`
  - `UpdatesState = { view?: UpdatesView; status: CheckStatus; update: Update | null; install: InstallState; postponed: string | null; checkNow(): Promise<void>; startInstall(): Promise<void>; postpone(): void; attach(core: CoreClient | null, coreState?: CoreStatus['state']): void; poll(): Promise<void> }`
  - `resetUpdatesStore(): void` (also exported from `test-utils.tsx`)
  - re-exports `POLL_MS`, `RECHECK_MS`, `notesOf`, and the types above
- Produces `UpdatesRunner({ core, coreState, children })`: same props as the old `UpdatesProvider`; effects: on `core` change call `attach`, `poll()` now and every `POLL_MS`, add/remove a window `focus` listener that refreshes the view; cleanup clears both.
- `useAvailable()` keeps its return type, now built from two selectors.

- [ ] **Step 1: Write `store.test.ts`** with these tests (mock `../api/updates` and a fake `CoreClient` as `updates.test.tsx` already does): `checkNow sets 'upToDate' when no update`, `checkNow sets 'available' and posts /updates/result`, `a failed automatic check leaves status unchanged; a manual one sets 'failed'`, `startInstall downloads, rechecks install_allowed, then installs`, `startInstall waits with blocked_reason when install_allowed is false`, `postpone records the version and is ignored while installing`, `view survives attach(null)`, `resetUpdatesStore clears everything`. Run: `pnpm vitest run src/updates/store.test.ts`. Expected: FAIL (module missing).
- [ ] **Step 2: Implement `store.ts`.** Move the bodies of `check`, `refresh`, `checkNow`, `startInstall`, `postpone` from `useUpdates.ts` verbatim into `create<UpdatesState>()`. The refs `current`, `state`, `checking`, `downloaded`, `installing` become module-level `let`s reset by `resetUpdatesStore`. `refresh(client, signal?)` stays internal. `attach` sets `current`/`state`; `poll` is the old `tick` body (refresh, then `check(false)` if `check_due`).
- [ ] **Step 3: Run `store.test.ts`.** Expected: PASS.
- [ ] **Step 4: Write the failing runner test** in `updates.test.tsx`: `remounting under StrictMode starts one poll interval` (spy on `setInterval`/fake timers: after advancing `POLL_MS` the core `GET /updates` call count increases by one, not two) and `unmounting stops polling and removes the focus listener`. Run it; expected FAIL.
- [ ] **Step 5: Implement `UpdatesRunner.tsx`** per Interfaces; keep the "not cancelled" guard from the old effect.
- [ ] **Step 6: Convert consumers.** `CoreGate.tsx`: `<UpdatesProvider …>` becomes `<UpdatesRunner …>`; `Window` reads `useUpdatesStore((s) => s.install)` and `(s) => s.update`. `App.tsx`: `postponed` and `postpone` via selectors. `InstallControls.tsx`/`UpdatePanel.tsx`: one selector per field, never the whole store. Delete the two old files.
- [ ] **Step 7: Update the existing tests** `updates.test.tsx` and `AutoCheck.test.tsx`: import `UpdatesRunner` instead of `UpdatesProvider`, call `resetUpdatesStore()` in `beforeEach`. Assertions unchanged. `App.test.tsx`/`CoreGate.test.tsx`: add `resetUpdatesStore()` in `beforeEach` if they fail on leaked state.
- [ ] **Step 8: Verify** `pnpm test && pnpm typecheck && pnpm lint`. Expected: all green, and `git grep -n "UpdatesContext\|useUpdatesContext\|UpdatesProvider\|useUpdates\b" ui/src` returns nothing.
- [ ] **Step 9: Commit** `refactor(ui): move update state from Context to zustand store (refactor-ui-to-chakra)`.

## Task 3: CoreGate screen (R1, R6)

**Files:**
- Modify: `ui/src/CoreGate.tsx`, `ui/src/CoreGate.test.tsx` (render wrapper only), `ui/src/App.test.tsx` (render wrapper only, since App renders CoreGate)

**Interfaces:**
- Consumes: `useUpdatesStore` selectors (Task 2), `banner` recipe and `@/components/ui/alert` (Task 1).
- Produces: nothing new; `CoreGate` default export and `Unavailable` keep their props.

- [ ] **Step 1: Run `pnpm vitest run src/CoreGate.test.tsx src/App.test.tsx`.** Expected: PASS (baseline).
- [ ] **Step 2: Convert `CoreGate.tsx`:** quit and retry controls to Chakra `Button` (same labels "Quit", "Try again"); the failure section to an `Alert` with `role="alert"` and `Heading` "Meet Scribe's core has failed"; `<code>` to Chakra `Code`; status lines to `Text role="status"`; wrapping `<p>`s to `Stack`/`Text`. Same text, same conditions.
- [ ] **Step 3: Swap `render` for `renderWithProviders`** in the two test files.
- [ ] **Step 4: Verify** `pnpm test && pnpm typecheck && pnpm lint` green; `git grep -n "<button\|style={{" ui/src/CoreGate.tsx` empty.
- [ ] **Step 5: Commit** `refactor(ui): CoreGate on Chakra (refactor-ui-to-chakra)`.

## Task 4: App shell: nav, banners, page chrome (R1, R4, R6)

**Files:**
- Modify: `ui/src/App.tsx`, `ui/src/main.tsx` (no change to the `index.css` import yet)

**Interfaces:**
- Consumes: `ResumeSetup` props unchanged; `banner` recipe; `Alert`.
- Produces: `App` layout using `Container` so Task 12 can drop the body padding from `index.css`.

- [ ] **Step 1: Run `pnpm vitest run src/App.test.tsx`.** Expected: PASS.
- [ ] **Step 2: Convert `App.tsx`:** `<main>` to `Container as="main"`, `h1` to `Heading as="h1"` "Meet Scribe"; nav to `HStack as="nav" aria-label="Main"` with Chakra `Button` ×2 keeping `aria-current` exactly as now (`'page'` or `undefined`); the new-step and update banners to `Alert` with `role="status"` and `Button`s labelled "Open setup" (via `ResumeSetup`), "See what changed", "Later"; loading and error lines to `Text` (`role="alert"` kept on the error).
- [ ] **Step 3: Verify** full suite, typecheck, lint green; raw-control grep on `App.tsx` empty.
- [ ] **Step 4: Commit** `refactor(ui): app shell on Chakra (refactor-ui-to-chakra)`.

## Task 5: Updates screen (R1, R6)

**Files:**
- Modify: `ui/src/updates/UpdatePanel.tsx`, `ui/src/updates/InstallControls.tsx`, `ui/src/updates/AutoCheck.tsx`, `ui/src/pages/UpdatesPage.tsx`, `ui/src/updates/updates.test.tsx`, `ui/src/updates/AutoCheck.test.tsx` (render wrapper only)
- Create: `ui/src/components/ui/switch.tsx` or reuse `checkbox` per what `AutoCheck` is today (a checkbox stays a checkbox)

- [ ] **Step 1: Run `pnpm vitest run src/updates`.** Expected: PASS.
- [ ] **Step 2: Add a test** in `updates.test.tsx`: `release notes render as text with line breaks` : notes `"<b>x</b>\nline two"` appear as literal text `<b>x</b>` and no `<b>` element exists. Run; it should already PASS against current markup (characterization); keep it as the guard.
- [ ] **Step 3: Convert:** release-notes `<pre style>` to `Box as="pre" whiteSpace="pre-wrap"`; "Check for updates" and install/postpone buttons to `Button` keeping `disabled` logic; progress text stays text; `AutoCheck` input to the Chakra `Checkbox` snippet with the same label text; `UpdatesPage` fragments to `Stack`.
- [ ] **Step 4: Swap to `renderWithProviders`** in both test files.
- [ ] **Step 5: Verify** full suite green; no raw controls or `style={{` in `src/updates` and `UpdatesPage.tsx`.
- [ ] **Step 6: Commit** `refactor(ui): updates screen on Chakra (refactor-ui-to-chakra)`.

## Task 6: Data screen and its dialogs (R1, R6)

**Files:**
- Modify: `ui/src/Confirmation.tsx`, `ui/src/DataActions.tsx`, `ui/src/pages/DataPage.tsx`, `ui/src/pages/DataControls.tsx`, `ui/src/pages/DataPage.test.tsx` (render wrapper only)

**Interfaces:**
- Consumes: `@/components/ui/dialog`, `alert`.
- Produces: `Confirmation` keeps its props (`onCancel`, `onConfirm`, `disabled`, plus current text props, read from the file before editing).

- [ ] **Step 1: Run `pnpm vitest run src/pages/DataPage.test.tsx`.** Expected: PASS.
- [ ] **Step 2: Add characterization tests** in `DataPage.test.tsx`: `confirmation opens with focus on Cancel`, `Escape closes the confirmation without confirming`, `Confirm is disabled while disabled`. Run against current markup; expected PASS. They guard the Dialog swap.
- [ ] **Step 3: Convert `Confirmation.tsx`** to the Dialog snippet (`DialogRoot` open, `role="alertdialog"` only if it has that role today; check first), initial focus on Cancel via `initialFocusEl`. Same labels.
- [ ] **Step 4: Convert `DataActions.tsx`** `Result` to `Alert` (`role` alert/status as now, `List` for items, `Code` for names, `Button` "Dismiss" or its current label); `DataPage`/`DataControls` buttons to `Button`, headings to `Heading`.
- [ ] **Step 5: Swap to `renderWithProviders`; verify** full suite, typecheck, lint green; raw-control grep on the four files empty.
- [ ] **Step 6: Commit** `refactor(ui): data screen on Chakra (refactor-ui-to-chakra)`.

## Task 7: Diagnostics screen (R1, R6)

**Files:**
- Modify: `ui/src/pages/DiagnosticsPage.tsx`, `ui/src/pages/DiagnosticsPage.test.tsx` (render wrapper only)

- [ ] **Step 1: Run `pnpm vitest run src/pages/DiagnosticsPage.test.tsx`.** Expected: PASS.
- [ ] **Step 2: Convert** the two buttons to `Button` (same labels, `disabled={busy}`), result messages to `Alert`/`Text` with their current roles, paths to `Code`, layout to `Stack`.
- [ ] **Step 3: Swap to `renderWithProviders`; verify** suite, typecheck, lint green; raw-control grep empty.
- [ ] **Step 4: Commit** `refactor(ui): diagnostics screen on Chakra (refactor-ui-to-chakra)`.

## Task 8: Settings screen (R1, R6)

**Files:**
- Modify: `ui/src/pages/SettingsPage.tsx`; test coverage comes from `App.test.tsx` (render wrapper already swapped in Task 3)

- [ ] **Step 1: Run `pnpm vitest run src/App.test.tsx`.** Expected: PASS.
- [ ] **Step 2: Convert** the settings sub-navigation buttons (currently a `<button>` with `aria-current`) to `Button`/`HStack as="nav"` keeping each `aria-current` and label; section headings to `Heading`.
- [ ] **Step 3: Verify** suite, typecheck, lint green; raw-control grep empty.
- [ ] **Step 4: Commit** `refactor(ui): settings screen on Chakra (refactor-ui-to-chakra)`.

## Task 9: Providers screen and vendor settings (R1, R6)

**Files:**
- Modify: `ui/src/pages/ProvidersPage.tsx`, `ui/src/pages/VendorSettings.tsx`, `ui/src/pages/ProvidersPage.test.tsx` (render wrapper only)

**Interfaces:**
- Consumes: `@/components/ui/field` for labelled inputs.

- [ ] **Step 1: Run `pnpm vitest run src/pages/ProvidersPage.test.tsx`.** Expected: PASS.
- [ ] **Step 2: Convert `VendorSettings.tsx`:** API-key `<input>` to `Field` + `Input` (label text unchanged; `type="password"` kept; the value stays in component state, never a store); submit and remove buttons to `Button` (`type="submit"` kept, same `disabled` conditions); the "asking" confirmation stays inline `Button`s with the same labels. `ProvidersPage` list to `Stack`/`List`, headings to `Heading`.
- [ ] **Step 3: Swap to `renderWithProviders`; verify** suite, typecheck, lint green; raw-control grep empty.
- [ ] **Step 4: Commit** `refactor(ui): providers screen on Chakra (refactor-ui-to-chakra)`.

## Task 10: Onboarding flow (R1, R6)

**Files:**
- Modify: `ui/src/onboarding/OnboardingFlow.tsx`, `ui/src/onboarding/steps.tsx`, `ui/src/onboarding/ResumeSetup.tsx`, `ui/src/onboarding/OnboardingFlow.test.tsx`, `ui/src/onboarding/steps.test.tsx` (render wrapper only)

- [ ] **Step 1: Run `pnpm vitest run src/onboarding`.** Expected: PASS.
- [ ] **Step 2: Convert:** all step buttons to `Button` (labels and `disabled` conditions identical, including `done`/`skip` switching in the credentials step); the step's `<input>` (line ~118 of `steps.tsx`) to `Field` + `Input` or `Checkbox`, matching its current `type`; step headings to `Heading`; `ResumeSetup` button to `Button`. Keep `CoreContext` usage untouched.
- [ ] **Step 3: Swap to `renderWithProviders`; verify** suite, typecheck, lint green; raw-control grep over `src/onboarding` empty.
- [ ] **Step 4: Commit** `refactor(ui): onboarding on Chakra (refactor-ui-to-chakra)`.

## Task 11: Start at login (R1, R6)

**Files:**
- Modify: `ui/src/StartAtLogin.tsx`, `ui/src/StartAtLogin.test.tsx` (render wrapper only)

- [ ] **Step 1: Run `pnpm vitest run src/StartAtLogin.test.tsx`.** Expected: PASS.
- [ ] **Step 2: Convert** the checkbox `<input>` to the Chakra `Checkbox` snippet with the identical label text and `checked`/`disabled` logic; messages to `Text`/`Alert` with current roles.
- [ ] **Step 3: Swap to `renderWithProviders`; verify** suite, typecheck, lint green.
- [ ] **Step 4: Commit** `refactor(ui): start at login on Chakra (refactor-ui-to-chakra)`.

## Task 12: Remove index.css, enable preflight, finish (R4, R5, R6)

**Files:**
- Delete: `ui/src/index.css`
- Modify: `ui/src/main.tsx` (remove the import), `ui/src/theme/system.ts` (delete `preflight: false` and its comment)
- Create: `docs/plans/` is this file; no other new files

- [ ] **Step 1: Prove nothing raw remains.** `git grep -nE "<button|<input|<select|style=\{\{" -- ui/src ':!ui/src/components/ui' ':!*.test.tsx'` returns nothing. If it does, fix the file in its own commit before continuing.
- [ ] **Step 2: Delete `index.css`** and its import; confirm page padding and font come from `Container` and the Chakra theme.
- [ ] **Step 3: Delete `preflight: false`** and its comment from `system.ts`.
- [ ] **Step 4: Verify** `pnpm test && pnpm typecheck && pnpm lint && pnpm build` in `ui/` all pass with zero tests deleted or skipped (`git diff main --stat -- '*.test.*'` shows only wrapper, reset and added-test changes).
- [ ] **Step 5: Visual pass.** Run `pnpm dev` from the repo root; check every screen (core states, home, each settings page, data dialogs, onboarding, updates) in light and dark and by keyboard; fix any regression with tokens, never by turning preflight off.
- [ ] **Step 6: Whole-change gate.** From repo root: `pnpm check`; `git diff main -- ui/src/api/schema.d.ts` empty; `openspec validate refactor-ui-to-chakra --strict` passes. Paste the outputs into the PR (`superpowers:verification-before-completion`).
- [ ] **Step 7: Commit** `refactor(ui): drop index.css and enable Chakra preflight (refactor-ui-to-chakra)`; open the PR; after merge run `openspec archive refactor-ui-to-chakra`.

## Self-review

- Coverage: R1 Tasks 3–11; R2 Task 1 (more snippets added in-task if needed); R3 Task 2; R4 Tasks 4 and 12; R5 Task 12; R6 every task's verify step. `tasks.md` 3.7 (keep fetching) is a Global Constraint; 3.8 is Task 12 Step 1.
- Names: `useUpdatesStore`, `UpdatesRunner`, `resetUpdatesStore`, `attach`, `poll` used identically in Tasks 2–5 and 12.
- Ordering risk: Tasks 3 onward need `renderWithProviders` in any test that renders a converted component; each task lists its test files.
