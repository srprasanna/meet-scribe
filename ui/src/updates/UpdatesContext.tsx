import { createContext, useContext, type ReactNode } from 'react'
import type { CoreClient } from '../api/client'
import type { CoreStatus } from '../api/shell'
import { useUpdates, type Updates } from './useUpdates'

export const UpdatesContext = createContext<Updates | null>(null)

export function useUpdatesContext(): Updates {
  const updates = useContext(UpdatesContext)
  if (!updates) throw new Error('useUpdatesContext needs an UpdatesProvider')
  return updates
}

/** Runs the update checks for as long as it is mounted. `core` is null while there is no running core. */
export function UpdatesProvider({
  core,
  coreState,
  children,
}: {
  core: CoreClient | null
  coreState: CoreStatus['state']
  children: ReactNode
}) {
  return <UpdatesContext value={useUpdates(core, coreState)}>{children}</UpdatesContext>
}
