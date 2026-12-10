import { createContext, useContext } from 'react'
import type { createCoreClient } from './core'

export type CoreClient = ReturnType<typeof createCoreClient>

export const CoreContext = createContext<CoreClient | null>(null)

/** The client for the running core, from the nearest `CoreContext`. */
export function useCore(): CoreClient {
  const client = useContext(CoreContext)
  if (!client) throw new Error('useCore needs a CoreContext')
  return client
}
