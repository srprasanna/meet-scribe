# Tasks

No spec deltas (`skip_specs: true`); requirements are unchanged. Run `pnpm check` after each numbered group.

## 1. Foundation

- [x] 1.1 Add Chakra snippets with the CLI (from `ui/`): `dialog`, `toaster`, `tooltip`, `field`, `checkbox`, `switch` (only those used), into `src/components/ui/`
- [x] 1.2 Add semantic tokens and the repeated banner recipe to `src/theme/system.ts`; add a `resetUpdatesStore` helper to `src/test-utils.tsx` once task 2.1 exists
- [x] 1.3 Record the baseline: `pnpm test`, `pnpm typecheck`, `pnpm lint` all green before any change

## 2. Updates store

- [x] 2.1 Create `src/updates/store.ts` (`useUpdatesStore`) holding `view`, `status`, `update`, `install`, `postponed` and actions `checkNow`, `startInstall`, `postpone`, with the check/install logic of `useUpdates` unchanged
- [x] 2.2 Add `UpdatesRunner` (poll every `POLL_MS`, window-focus refresh, `attach` on `core`/`coreState`), idempotent under StrictMode, mounted in `CoreGate` where `UpdatesProvider` is
- [x] 2.3 Convert `useAvailable`, `App.tsx`, `CoreGate.tsx`, `InstallControls`, `UpdatePanel` to selectors; delete `UpdatesContext.tsx` and `useUpdates.ts`
- [x] 2.4 Update `updates.test.tsx` and `AutoCheck.test.tsx` to the runner and store reset; add a remount-does-not-double-poll test

## 3. Screens (one commit each, in this order)

- [x] 3.1 `App.tsx` shell, nav, banners; `CoreGate.tsx` (starting, restarting, failed, quit)
- [x] 3.2 `updates/*` and `pages/UpdatesPage.tsx` (replace the inline `style` with a Chakra `pre` box)
- [x] 3.3 `Confirmation.tsx`, `DataActions.tsx`, `pages/DataPage.tsx`, `pages/DataControls.tsx` (Dialog snippet; focus still lands on Cancel)
- [x] 3.4 `pages/DiagnosticsPage.tsx`, `pages/SettingsPage.tsx`, `pages/ProvidersPage.tsx`, `pages/VendorSettings.tsx`
- [x] 3.5 `onboarding/*` and `StartAtLogin.tsx`
- [x] 3.6 Switch remaining tests to `renderWithProviders`; change queries only where Chakra changed role or name
- [x] 3.7 Keep each screen's current `useEffect`/`useState` fetching as is; add no data-fetching library
- [x] 3.8 Confirm no raw `<button>`, `<input>`, `<select>` or `style={{` remains (`grep` in `src`, excluding `components/ui/`)

## 4. Preflight

- [x] 4.1 Delete `src/index.css` and its import in `main.tsx`
- [x] 4.2 Delete `preflight: false` and its comment from `system.ts`
- [ ] 4.3 Check every screen by eye in light and dark and by keyboard; fix with tokens

## 5. Finish

- [x] 5.1 `pnpm check` passes with no test deleted or skipped; `schema.d.ts` unchanged
- [x] 5.2 `openspec validate refactor-ui-to-chakra --strict` passes
- [ ] 5.3 `docs/plans/YYYY-MM-DD-refactor-ui-to-chakra.md` written via `superpowers:writing-plans`; `superpowers:verification-before-completion` evidence in the PR; then `openspec archive refactor-ui-to-chakra`
