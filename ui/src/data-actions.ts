import { createContext, useContext } from 'react'
import type { CoreClient } from './api/client'

export type DataActions = {
  /** One of the actions is running, so no other may be started. */
  busy: boolean
  /** Changes when the data may have, for what shows it to read it again. */
  version: number
  backUp: (core: CoreClient, destination: string) => void
  restore: (core: CoreClient, source: string) => void
  deleteAll: (core: CoreClient) => void
  /** Shows a failure met on the way to one of these. */
  report: (message: string) => void
}

export const DataActionsContext = createContext<DataActions | null>(null)

/** From the nearest `DataActionsProvider`. */
export function useDataActions(): DataActions {
  const actions = useContext(DataActionsContext)
  if (!actions) throw new Error('useDataActions needs a DataActionsProvider')
  return actions
}
