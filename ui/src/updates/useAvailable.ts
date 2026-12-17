import { notesOf, useUpdatesStore, type UpdatesView } from './store'

/** The version found, from the updater if this window checked, otherwise from what the core remembers. */
export function useAvailable(view: UpdatesView | undefined) {
  const update = useUpdatesStore((s) => s.update)
  if (update) return { version: update.version, notes: notesOf(update) }
  return view?.available ? { version: view.available.version, notes: view.available.notes ?? null } : null
}
