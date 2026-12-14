import { notesOf, useUpdatesStore } from './store'

/** The version found, from the updater if this window checked, otherwise from what the core remembers. */
export function useAvailable() {
  const update = useUpdatesStore((s) => s.update)
  const view = useUpdatesStore((s) => s.view)
  if (update) return { version: update.version, notes: notesOf(update) }
  return view?.available ? { version: view.available.version, notes: view.available.notes ?? null } : null
}
