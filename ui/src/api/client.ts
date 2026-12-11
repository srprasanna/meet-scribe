import { createContext, useContext } from 'react'
import type { createCoreClient } from './core'
import type { components } from './schema'

export type CoreClient = ReturnType<typeof createCoreClient>

export const CoreContext = createContext<CoreClient | null>(null)

/** The client for the running core, from the nearest `CoreContext`. */
export function useCore(): CoreClient {
  const client = useContext(CoreContext)
  if (!client) throw new Error('useCore needs a CoreContext')
  return client
}

/** The core's own words, from an error that is in its form. */
export function coreError(error: unknown): { code: string; detail: string; missing: string[] } | undefined {
  if (typeof error !== 'object' || !error || !('code' in error) || !('detail' in error)) return undefined
  const { code, detail } = error
  const missing = 'missing' in error && Array.isArray(error.missing) ? error.missing.map(String) : []
  return typeof code === 'string' && typeof detail === 'string' ? { code, detail, missing } : undefined
}

/**
 * Calls `onUnavailable` whenever a request is refused because the data cannot be used.
 * Returns a function that stops watching.
 */
export function watchDataUnavailable(client: CoreClient, onUnavailable: () => void): () => void {
  const middleware = {
    async onResponse({ response, schemaPath }: { response: Response; schemaPath: string }) {
      // `/data` is what gets asked in answer, so it must not set this off again.
      if (response.status !== 409 || schemaPath === '/data') return
      const error: Partial<components['schemas']['ApiError']> | null = await response
        .clone()
        .json()
        .catch(() => null)
      if (error?.code === 'data-unavailable') onUnavailable()
    },
  }
  client.use(middleware)
  return () => client.eject(middleware)
}
