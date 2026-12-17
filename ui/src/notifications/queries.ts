import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useCore } from '../api/client'
import { orThrow } from '../api/query-client'

const NOTICES = ['notices'] as const
const SETTINGS = ['notifications', 'settings'] as const

/** The in-app notices the core holds, newest state from the core. */
export function useNotices() {
  const core = useCore()
  return useQuery({ queryKey: NOTICES, queryFn: async () => orThrow(await core.GET('/notices')) })
}

export function useDismissNotice() {
  const core = useCore()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (noticeId: string) =>
      orThrow(await core.DELETE('/notices/{notice_id}', { params: { path: { notice_id: noticeId } } })),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: NOTICES }),
  })
}

export function useRunNoticeAction() {
  const core = useCore()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({ noticeId, actionId }: { noticeId: string; actionId: string }) =>
      orThrow(
        await core.POST('/notices/{notice_id}/actions/{action_id}', {
          params: { path: { notice_id: noticeId, action_id: actionId } },
        }),
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: NOTICES }),
  })
}

export function useNotificationSettings() {
  const core = useCore()
  return useQuery({
    queryKey: SETTINGS,
    queryFn: async () => orThrow(await core.GET('/notifications/settings')),
  })
}

export function useSetNotificationCategory() {
  const core = useCore()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({ category, enabled }: { category: string; enabled: boolean }) =>
      orThrow(
        await core.PUT('/notifications/settings/{category}', {
          params: { path: { category } },
          body: { enabled },
        }),
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: SETTINGS }),
  })
}
