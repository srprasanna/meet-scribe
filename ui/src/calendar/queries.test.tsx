import { QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { vi } from 'vitest'
import { CoreApiError } from '../api/query-client'
import { renderWithProviders } from '../test-utils'
import * as q from './queries'
import { useSignInStore } from './store'

const core = { GET: vi.fn(), POST: vi.fn(), PUT: vi.fn(), DELETE: vi.fn() }
vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  useCore: () => core,
}))

const ok = (data?: unknown) => ({ data, response: { ok: true, status: 200 } })
const fail = (code: string, detail: string, status = 409) => ({
  error: { code, detail },
  response: { ok: false, status },
})

beforeEach(() => {
  vi.resetAllMocks()
  for (const m of [core.GET, core.POST, core.PUT, core.DELETE]) m.mockResolvedValue(ok())
  useSignInStore.setState({ sessionId: null })
})

function setup<T>(useHook: () => T) {
  const { queryClient: client, unmount } = renderWithProviders(<></>)
  unmount()
  const spy = vi.spyOn(client, 'invalidateQueries')
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
  const hook = renderHook(useHook, { wrapper })
  return {
    ...hook,
    client,
    invalidated: () => spy.mock.calls.map((c) => c[0]?.queryKey),
  }
}

const ACCOUNTS = ['calendar', 'accounts']
const AGENDA = ['calendar', 'agenda']
const RULES = ['calendar', 'rules']

type Case = {
  name: string
  hook: () => { mutateAsync: (v: never) => Promise<unknown> }
  arg: unknown
  keys: unknown[]
}
const cases: Case[] = [
  {
    name: 'useStartSignIn',
    hook: q.useStartSignIn,
    arg: { vendor_id: 'google', values: {}, use_own_registration: true },
    keys: [],
  },
  {
    name: 'useCancelSignIn',
    hook: q.useCancelSignIn,
    arg: 's1',
    keys: [['calendar', 'sign-ins', 's1']],
  },
  {
    name: 'useReconnect',
    hook: q.useReconnect,
    arg: 'a1',
    keys: [ACCOUNTS, AGENDA],
  },
  {
    name: 'useRemoveAccount',
    hook: q.useRemoveAccount,
    arg: 'a1',
    keys: [ACCOUNTS, AGENDA],
  },
  {
    name: 'useWatchCalendars',
    hook: q.useWatchCalendars,
    arg: { accountId: 'a1', watched: ['c'] },
    keys: [ACCOUNTS, AGENDA],
  },
  {
    name: 'useMarkMeeting',
    hook: q.useMarkMeeting,
    arg: { meetingId: 'm', value: true },
    keys: [AGENDA],
  },
  {
    name: 'useSkipMeeting',
    hook: q.useSkipMeeting,
    arg: { meetingId: 'm', value: true },
    keys: [AGENDA],
  },
  { name: 'useJoinMeeting', hook: q.useJoinMeeting, arg: 'm', keys: [] },
  {
    name: 'useCreateRule',
    hook: q.useCreateRule,
    arg: { scope: 'series', key: 'k', action: 'never' },
    keys: [RULES, AGENDA],
  },
  {
    name: 'useCreateMeetingRule',
    hook: () => q.useCreateMeetingRule('m1'),
    arg: { scope: 'series', action: 'never' },
    keys: [RULES, AGENDA],
  },
  {
    name: 'useDeleteRule',
    hook: q.useDeleteRule,
    arg: 'r1',
    keys: [RULES, AGENDA],
  },
  {
    name: 'useSaveReminderSettings',
    hook: q.useSaveReminderSettings,
    arg: { lead_minutes: 3 },
    keys: [['settings', 'reminders']],
  },
  {
    name: 'useOpenSetupGuide',
    hook: q.useOpenSetupGuide,
    arg: undefined,
    keys: [],
  },
]

test.each(cases)('$name invalidates exactly its keys', async ({ hook, arg, keys }) => {
  const { result, invalidated } = setup(hook)
  await act(async () => {
    await result.current.mutateAsync(arg as never)
  })
  expect(invalidated()).toEqual(keys)
})

test.each(cases)('$name surfaces the core code and detail, and invalidates nothing', async ({ hook, arg }) => {
  for (const m of [core.GET, core.POST, core.PUT, core.DELETE])
    m.mockResolvedValue(fail('admin_approval_needed', 'Ask your admin'))
  const { result, invalidated } = setup(hook)
  const error = await act(async () => result.current.mutateAsync(arg as never).catch((e: unknown) => e))
  expect(error).toBeInstanceOf(CoreApiError)
  expect(error).toMatchObject({
    code: 'admin_approval_needed',
    detail: 'Ask your admin',
  })
  expect(invalidated()).toEqual([])
})

test('an unknown error code is a generic CoreApiError with its detail', async () => {
  core.POST.mockResolvedValue(fail('brand_new_code', 'Something new', 500))
  const { result } = setup(() => q.useReconnect())
  const error = await act(async () => result.current.mutateAsync('a1').catch((e: unknown) => e))
  expect(error).toBeInstanceOf(CoreApiError)
  expect((error as CoreApiError).detail).toBe('Something new')
  expect((error as CoreApiError).code).toBe('brand_new_code')
})

test('a failing query surfaces code and detail', async () => {
  core.GET.mockResolvedValue(fail('no_such_account', 'Gone', 404))
  const { result } = setup(() => q.useAccounts())
  await waitFor(() => expect(result.current.isError).toBe(true))
  expect(result.current.error).toMatchObject({
    code: 'no_such_account',
    detail: 'Gone',
  })
})

test('queries use the D9 keys and the generated paths', async () => {
  core.GET.mockResolvedValue(ok({ items: [] }))
  const range = {
    from: '2026-12-18T00:00:00+00:00',
    to: '2026-12-19T00:00:00+00:00',
  }
  const { client } = setup(() => {
    q.useVendors()
    q.useAccounts()
    q.useAccountCalendars('a1')
    q.useAgenda(range)
    q.useRules()
    q.useReminderSettings()
  })
  await waitFor(() => expect(core.GET).toHaveBeenCalledTimes(6))
  const keys = client
    .getQueryCache()
    .getAll()
    .map((x) => x.queryKey)
  expect(keys).toEqual(
    expect.arrayContaining([
      ['calendar', 'vendors'],
      ['calendar', 'accounts'],
      ['calendar', 'accounts', 'a1', 'calendars'],
      ['calendar', 'agenda', range],
      ['calendar', 'rules'],
      ['settings', 'reminders'],
    ]),
  )
  const paths = core.GET.mock.calls.map((c) => c[0])
  expect(paths).toEqual(
    expect.arrayContaining([
      '/calendar/vendors',
      '/calendar/accounts',
      '/calendar/accounts/{account_id}/calendars',
      '/calendar/agenda',
      '/calendar/rules',
      '/settings/reminders',
    ]),
  )
  expect(core.GET.mock.calls.find((c) => c[0] === '/calendar/agenda')?.[1]).toEqual({ params: { query: range } })
})

const status = (state: string, extra: object = {}) =>
  ok({ state, code: null, detail: null, account_id: null, ...extra })

describe('sign-in polling', () => {
  beforeEach(() => vi.useFakeTimers({ shouldAdvanceTime: true }))
  afterEach(() => vi.useRealTimers())

  test('is off while there is no session', async () => {
    setup(() => q.useSignInStatus(null))
    await act(async () => vi.advanceTimersByTimeAsync(5000))
    expect(core.GET).not.toHaveBeenCalled()
  })

  test('polls every second while waiting, stops after done, and invalidates accounts and agenda once', async () => {
    core.GET.mockResolvedValueOnce(status('waiting'))
      .mockResolvedValueOnce(status('waiting'))
      .mockResolvedValue(status('done', { account_id: 'a1' }))
    const { result, invalidated } = setup(() => q.useSignInStatus('s1'))
    await waitFor(() => expect(result.current.data?.state).toBe('waiting'))
    await act(async () => vi.advanceTimersByTimeAsync(1000))
    await act(async () => vi.advanceTimersByTimeAsync(1000))
    await waitFor(() => expect(result.current.data?.state).toBe('done'))
    const calls = core.GET.mock.calls.length
    expect(calls).toBe(3)
    await act(async () => vi.advanceTimersByTimeAsync(5000))
    expect(core.GET).toHaveBeenCalledTimes(calls)
    expect(invalidated()).toEqual([ACCOUNTS, AGENDA])
    expect(core.GET.mock.calls[0]).toEqual([
      '/calendar/sign-ins/{sign_in_id}',
      { params: { path: { sign_in_id: 's1' } } },
    ])
  })

  test('stops polling when the status cannot be read, and says so', async () => {
    core.GET.mockResolvedValue(fail('data_unavailable', 'Not now.', 503))
    const { result } = setup(() => q.useSignInStatus('s1'))
    await waitFor(() => expect(result.current.error).toBeInstanceOf(CoreApiError))
    await act(async () => vi.advanceTimersByTimeAsync(5000))
    expect(core.GET).toHaveBeenCalledTimes(1)
  })

  test.each(['failed', 'cancelled'])('stops after %s without invalidating', async (state) => {
    core.GET.mockResolvedValue(status(state, { code: 'x', detail: 'y' }))
    const { result, invalidated } = setup(() => q.useSignInStatus('s1'))
    await waitFor(() => expect(result.current.data?.state).toBe(state))
    await act(async () => vi.advanceTimersByTimeAsync(5000))
    expect(core.GET).toHaveBeenCalledTimes(1)
    expect(invalidated()).toEqual([])
  })
})

test('the calendar list of an account is not refetched on window focus (each fetch asks the vendor)', async () => {
  core.GET.mockResolvedValue(ok({ calendars: [] }))
  const { client } = setup(() => q.useAccountCalendars('a1'))
  await waitFor(() => expect(core.GET).toHaveBeenCalled())
  const query = client.getQueryCache().find({ queryKey: ['calendar', 'accounts', 'a1', 'calendars'] })
  expect(query?.observers[0]?.options.refetchOnWindowFocus).toBe(false)
})

test('the sign-in store holds only the session id', () => {
  expect(Object.keys(useSignInStore.getState()).sort()).toEqual(['close', 'open', 'sessionId'])
  act(() => useSignInStore.getState().open('s9'))
  expect(useSignInStore.getState().sessionId).toBe('s9')
  act(() => useSignInStore.getState().close())
  expect(useSignInStore.getState().sessionId).toBeNull()
})

describe('useCreateMeetingRule', () => {
  it('posts the scope and action for the meeting, with no key', async () => {
    core.POST.mockResolvedValue(ok({ id: 'r1' }))
    const { result } = setup(() => q.useCreateMeetingRule('m1'))
    await act(async () => {
      await result.current.mutateAsync({ scope: 'organiser', action: 'always' })
    })
    expect(core.POST).toHaveBeenCalledWith('/calendar/meetings/{meeting_id}/rules', {
      params: { path: { meeting_id: 'm1' } },
      body: { scope: 'organiser', action: 'always' },
    })
  })

  it('throws the core error with its code and detail', async () => {
    core.POST.mockResolvedValue(fail('no_rule_key', 'No series.', 422))
    const { result } = setup(() => q.useCreateMeetingRule('m1'))
    await expect(
      act(async () => {
        await result.current.mutateAsync({ scope: 'series', action: 'always' })
      }),
    ).rejects.toMatchObject({ code: 'no_rule_key', detail: 'No series.' })
  })

  it('refetches the agenda and the rules of a real cache', async () => {
    core.GET.mockImplementation(async (path: string) =>
      path === '/calendar/rules' ? ok({ rules: [] }) : ok({ items: [] }),
    )
    core.POST.mockResolvedValue(ok({ id: 'r1' }))
    const { result, client } = setup(() => q.useCreateMeetingRule('m1'))
    await client.fetchQuery({ queryKey: ['calendar', 'rules'], queryFn: async () => (await core.GET('/calendar/rules')).data })
    await client.fetchQuery({ queryKey: ['calendar', 'agenda', {}], queryFn: async () => (await core.GET('/calendar/agenda')).data })
    const before = core.GET.mock.calls.length
    expect(client.getQueryState(['calendar', 'rules'])?.isInvalidated).toBe(false)
    await act(async () => {
      await result.current.mutateAsync({ scope: 'series', action: 'always' })
    })
    expect(client.getQueryState(['calendar', 'rules'])?.isInvalidated).toBe(true)
    expect(client.getQueryState(['calendar', 'agenda', {}])?.isInvalidated).toBe(true)
    expect(client.getQueryState(['calendar', 'accounts'])).toBeUndefined()
    expect(before).toBe(2)
  })
})
