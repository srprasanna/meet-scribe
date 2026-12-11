import { QueryClient } from '@tanstack/react-query'
import { coreError } from './client'

/** Defaults for data loaded from the local core. One query client exists per run of the core. */
export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      // The core is local: a failure is rarely transient, and CoreGate already handles restarts.
      queries: { retry: 1, staleTime: 5_000 },
      mutations: { retry: false },
    },
  })
}

/** A core error turned into an exception, so TanStack Query treats the request as failed. */
export class CoreApiError extends Error {
  readonly code: string
  readonly detail: string
  readonly missing: string[]

  constructor(code: string, detail: string, missing: string[] = []) {
    super(detail)
    this.name = 'CoreApiError'
    this.code = code
    this.detail = detail
    this.missing = missing
  }
}

/**
 * Unwraps an openapi-fetch result for use in a `queryFn` or `mutationFn`: returns `data`,
 * or throws a `CoreApiError` (core's own error) or a plain `Error`.
 */
export function orThrow<T>(result: { data?: T; error?: unknown; response: Response }): T {
  if (result.error === undefined && result.response.ok) return result.data as T
  const core = coreError(result.error)
  if (core) throw new CoreApiError(core.code, core.detail, core.missing)
  throw new Error(`core request failed with status ${result.response.status}`)
}
