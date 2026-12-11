# Proposal

## Why

The screens built in `add-foundation` use plain HTML elements, inline styles and a React Context for the update state. `CLAUDE.md` fixes the UI stack as Chakra UI v3, zustand and zod, and says screens that predate it must be converted. Chakra's preflight stays off only because of these screens, so the design system cannot yet apply its reset, and the old and new styles sit side by side. Now is the time, before more screens are built on top of the old patterns.

## What Changes

- Rebuild every `add-foundation` screen from Chakra components and style props: app shell and navigation, core gate, data page and its controls and dialogs, diagnostics, providers and vendor settings, onboarding flow and steps, start at login, update panel, install controls and auto-check. No raw `<button>`, `<input>`, `<select>` or inline `style={{}}`.
- Add the Chakra snippets these screens need (dialog, toaster, tooltip and the like) with the Chakra CLI under `ui/src/components/ui/`, and move colours, spacing and repeated component styles into `ui/src/theme/system.ts` as tokens, semantic tokens and recipes.
- Replace `UpdatesContext` and `UpdatesProvider` with a zustand store at `ui/src/updates/store.ts` (`useUpdatesStore`, read with selectors). The check, install and polling logic that now lives in `useUpdates` moves with it unchanged.
- Remove `ui/src/index.css`, then turn Chakra preflight on (delete `preflight: false`) as the last step, once nothing depends on it being off.
- Move the layout rules in `index.css` onto Chakra (`Container`, `Stack`, `Heading`).
- No behaviour change. Every existing test keeps passing; where a test relies on markup that must change, only the query changes, not what it asserts.

**Out of scope**
- Any change to what the app does, its text, flows, API calls, the core, the Rust shell or `schema.d.ts`.
- `CoreContext` (wires the client to its subtree, which `CLAUDE.md` allows) stays.
- `DataActionsContext` keeps its Context for now; its screens are restyled but its state is not moved. A separate change can move it to zustand.
- Moving existing `useEffect`/`useState` data loading to TanStack Query; screens keep their current fetching. A separate change can migrate it.
- Adding zod validation: nothing in these screens parses untrusted input that is not already covered by generated types, so none is introduced just for the sake of it.
- New screens, new features, and visual redesign beyond what the stack's defaults give.

Nothing leaves the machine and no audio, meeting content or secrets are touched; the change is client rendering and state only.

## Capabilities

### New Capabilities
None.

### Modified Capabilities
None. This is a pure refactor with no spec-level behaviour change, so `.openspec.yaml` sets `skip_specs: true`.

## Impact

- `ui/src/**`: all screens and their tests (`renderWithProviders`; queries by role and label).
- `ui/src/updates/`: `UpdatesContext.tsx` removed, `store.ts` added; `useUpdates.ts`, `useAvailable.ts`, `App.tsx`, `CoreGate.tsx` and the update tests adapt.
- `ui/src/theme/system.ts`: tokens and recipes added; preflight enabled.
- `ui/src/components/ui/`: Chakra snippets added. `ui/src/index.css` and its import in `main.tsx` removed.
- No new dependencies beyond what Chakra snippets need (`react-icons` is already installed).
