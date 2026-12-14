import { QueryClientProvider } from '@tanstack/react-query'
import { useState, type ReactNode } from 'react'
import { CoreEventsListener } from '../events/useCoreEvents'
import { createQueryClient } from './query-client'

/**
 * Gives everything below it a query cache for the current run of the core. Mounted inside
 * CoreGate's per-run `key`, so a restarted core starts with an empty cache and the UI never
 * shows data from a previous run.
 */
export function CoreQueryProvider({ children }: { children: ReactNode }) {
  const [client] = useState(createQueryClient)
  return <QueryClientProvider client={client}>
      <CoreEventsListener />
      {children}
    </QueryClientProvider>
}
