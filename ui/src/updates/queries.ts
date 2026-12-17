import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useCore } from '../api/client'
import { orThrow } from '../api/query-client'
import { useUpdatesStore } from './store'

const UPDATES = ['updates'] as const
const SETTINGS = ['updates', 'settings'] as const

/** What the core says of updates: the version found, the install type, and whether an install is allowed now. */
export function useUpdates() {
  const core = useCore()
  return useQuery({ queryKey: UPDATES, queryFn: async () => orThrow(await core.GET('/updates')) })
}

export function useUpdateSettings() {
  const core = useCore()
  return useQuery({ queryKey: SETTINGS, queryFn: async () => orThrow(await core.GET('/updates/settings')) })
}

export function useSaveUpdateSettings() {
  const core = useCore()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (autoCheck: boolean) =>
      orThrow(await core.PUT('/updates/settings', { body: { auto_check: autoCheck } })),
    onSuccess: () =>
      Promise.all([queryClient.invalidateQueries({ queryKey: SETTINGS }), queryClient.invalidateQueries({ queryKey: UPDATES })]),
  })
}

/** Asks the updater now and tells the core what it found; the store keeps the handle and the status. */
export function useCheckNow() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: () => useUpdatesStore.getState().checkNow(),
    onSettled: () => queryClient.invalidateQueries({ queryKey: UPDATES }),
  })
}
