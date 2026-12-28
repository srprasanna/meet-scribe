import { useQuery } from '@tanstack/react-query'
import { useCore } from '../api/client'
import { orThrow } from '../api/query-client'

const SYSTEM = ['diagnostics', 'system'] as const

/** What the app and the computer are built for. Neither changes while the core runs. */
export function useSystemInfo() {
  const core = useCore()
  return useQuery({ queryKey: SYSTEM, queryFn: async () => orThrow(await core.GET('/diagnostics/system')) })
}
