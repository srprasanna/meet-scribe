import { keepPreviousData, useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { useEffect, useRef } from 'react'
import { useCore } from '../api/client'
import { orThrow } from '../api/query-client'
import type { components } from '../api/schema'

export type SignInStart = components['schemas']['SignInStart']
export type RuleCreate = components['schemas']['RuleCreate']
export type MeetingRuleCreate = components['schemas']['MeetingRuleCreate']
export type ReminderSettingsChange = components['schemas']['ReminderSettingsChange']
/** The agenda window: ISO times with offsets; both omitted means today and the 14 days after. */
export type AgendaRange = { from?: string; to?: string }

const VENDORS = ['calendar', 'vendors'] as const
const ACCOUNTS = ['calendar', 'accounts'] as const
const AGENDA = ['calendar', 'agenda'] as const
const RULES = ['calendar', 'rules'] as const
const REMINDERS = ['settings', 'reminders'] as const

const invalidateAll = (queryClient: QueryClient, keys: readonly (readonly string[])[]) =>
  Promise.all(keys.map((queryKey) => queryClient.invalidateQueries({ queryKey })))

export function useVendors() {
  const core = useCore()
  return useQuery({
    queryKey: VENDORS,
    queryFn: async () => orThrow(await core.GET('/calendar/vendors')),
  })
}

export function useAccounts() {
  const core = useCore()
  return useQuery({
    queryKey: ACCOUNTS,
    queryFn: async () => orThrow(await core.GET('/calendar/accounts')),
  })
}

export function useAccountCalendars(accountId: string) {
  const core = useCore()
  return useQuery({
    queryKey: [...ACCOUNTS, accountId, 'calendars'],
    // Each fetch asks the vendor, so a window gaining focus must not.
    refetchOnWindowFocus: false,
    queryFn: async () =>
      orThrow(
        await core.GET('/calendar/accounts/{account_id}/calendars', {
          params: { path: { account_id: accountId } },
        }),
      ),
  })
}

export function useAgenda(range: AgendaRange) {
  const core = useCore()
  return useQuery({
    queryKey: [...AGENDA, range],
    // Another day keeps the list on screen until its own answer arrives.
    placeholderData: keepPreviousData,
    queryFn: async () => orThrow(await core.GET('/calendar/agenda', { params: { query: range } })),
  })
}

export function useRules() {
  const core = useCore()
  return useQuery({
    queryKey: RULES,
    queryFn: async () => orThrow(await core.GET('/calendar/rules')),
  })
}

export function useReminderSettings() {
  const core = useCore()
  return useQuery({
    queryKey: REMINDERS,
    queryFn: async () => orThrow(await core.GET('/settings/reminders')),
  })
}

/**
 * A sign-in's progress, polled every second while it is `waiting`. Polling stops at any other
 * state, and does not run without a session. When it ends `done` the new account and its
 * meetings are fetched, once.
 */
export function useSignInStatus(sessionId: string | null) {
  const core = useCore()
  const queryClient = useQueryClient()
  const query = useQuery({
    queryKey: ['calendar', 'sign-ins', sessionId],
    enabled: sessionId !== null,
    queryFn: async () =>
      orThrow(
        await core.GET('/calendar/sign-ins/{sign_in_id}', {
          params: { path: { sign_in_id: sessionId ?? '' } },
        }),
      ),
    // Poll while waiting (or before the first answer); stop at any other state and at an error,
    // which the dialog shows. (The client retries a failed request once before it is an error.)
    refetchInterval: (q) =>
      q.state.status === 'error' ? false : q.state.data === undefined || q.state.data.state === 'waiting' ? 1000 : false,
  })
  const done = query.data?.state === 'done'
  const announced = useRef<string | null>(null)
  useEffect(() => {
    if (!done || sessionId === null || announced.current === sessionId) return
    announced.current = sessionId
    void invalidateAll(queryClient, [ACCOUNTS, AGENDA])
  }, [done, sessionId, queryClient])
  return query
}

/** Starts a sign-in. Nothing is refetched until it is done (see `useSignInStatus`). The result holds a URL: do not store it. */
export function useStartSignIn() {
  const core = useCore()
  return useMutation({
    // The variables hold the client secret and the result the address: dropped as soon as nothing watches.
    gcTime: 0,
    mutationFn: async (body: SignInStart) => orThrow(await core.POST('/calendar/sign-ins', { body })),
  })
}

export function useCancelSignIn() {
  const core = useCore()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (signInId: string) =>
      orThrow(
        await core.DELETE('/calendar/sign-ins/{sign_in_id}', {
          params: { path: { sign_in_id: signInId } },
        }),
      ),
    // A dialog that stays open reads `cancelled` at once. Not awaited: one that closes must not wait for it.
    onSuccess: (_data, signInId) => {
      void queryClient.invalidateQueries({ queryKey: ['calendar', 'sign-ins', signInId] })
    },
  })
}

export function useReconnect() {
  const core = useCore()
  const queryClient = useQueryClient()
  return useMutation({
    // The result holds the sign-in address: dropped as soon as nothing watches.
    gcTime: 0,
    mutationFn: async (accountId: string) =>
      orThrow(
        await core.POST('/calendar/accounts/{account_id}/reconnect', {
          params: { path: { account_id: accountId } },
        }),
      ),
    onSuccess: () => invalidateAll(queryClient, [ACCOUNTS, AGENDA]),
  })
}

export function useRemoveAccount() {
  const core = useCore()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (accountId: string) =>
      orThrow(
        await core.DELETE('/calendar/accounts/{account_id}', {
          params: { path: { account_id: accountId } },
        }),
      ),
    onSuccess: () => invalidateAll(queryClient, [ACCOUNTS, AGENDA]),
  })
}

export function useWatchCalendars() {
  const core = useCore()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({ accountId, watched }: { accountId: string; watched: string[] }) =>
      orThrow(
        await core.PUT('/calendar/accounts/{account_id}/calendars', {
          params: { path: { account_id: accountId } },
          body: { watched },
        }),
      ),
    onSuccess: () => invalidateAll(queryClient, [ACCOUNTS, AGENDA]),
  })
}

type MeetingChange = { meetingId: string; value: boolean }

export function useMarkMeeting() {
  const core = useCore()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({ meetingId, value }: MeetingChange) =>
      orThrow(
        await core.PUT('/calendar/meetings/{meeting_id}/mark', {
          params: { path: { meeting_id: meetingId } },
          body: { value },
        }),
      ),
    onSuccess: () => invalidateAll(queryClient, [AGENDA]),
  })
}

export function useSkipMeeting() {
  const core = useCore()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({ meetingId, value }: MeetingChange) =>
      orThrow(
        await core.PUT('/calendar/meetings/{meeting_id}/skip', {
          params: { path: { meeting_id: meetingId } },
          body: { value },
        }),
      ),
    onSuccess: () => invalidateAll(queryClient, [AGENDA]),
  })
}

/** Opens the meeting's link in the system browser. Nothing changes in the core's data, so nothing is refetched. */
export function useJoinMeeting() {
  const core = useCore()
  return useMutation({
    mutationFn: async (meetingId: string) =>
      orThrow(
        await core.POST('/calendar/meetings/{meeting_id}/join', {
          params: { path: { meeting_id: meetingId } },
        }),
      ),
  })
}

export function useCreateRule() {
  const core = useCore()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (body: RuleCreate) => orThrow(await core.POST('/calendar/rules', { body })),
    onSuccess: () => invalidateAll(queryClient, [RULES, AGENDA]),
  })
}

/**
 * Makes a rule from a meeting: the core works out the series or organiser it stands for, so no
 * key is sent or known here. Refused with `no_rule_key` when the meeting has none.
 */
export function useCreateMeetingRule(meetingId: string) {
  const core = useCore()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (body: MeetingRuleCreate) =>
      orThrow(
        await core.POST('/calendar/meetings/{meeting_id}/rules', {
          params: { path: { meeting_id: meetingId } },
          body,
        }),
      ),
    onSuccess: () => invalidateAll(queryClient, [RULES, AGENDA]),
  })
}

export function useDeleteRule() {
  const core = useCore()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (ruleId: string) =>
      orThrow(
        await core.DELETE('/calendar/rules/{rule_id}', {
          params: { path: { rule_id: ruleId } },
        }),
      ),
    onSuccess: () => invalidateAll(queryClient, [RULES, AGENDA]),
  })
}

export function useSaveReminderSettings() {
  const core = useCore()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (body: ReminderSettingsChange) => orThrow(await core.PUT('/settings/reminders', { body })),
    onSuccess: () => invalidateAll(queryClient, [REMINDERS]),
  })
}

/** Asks the core to open the setup guide (and only it) in the system browser. */
export function useOpenSetupGuide() {
  const core = useCore()
  return useMutation({
    mutationFn: async () => orThrow(await core.POST('/calendar/setup-guide/open')),
  })
}
