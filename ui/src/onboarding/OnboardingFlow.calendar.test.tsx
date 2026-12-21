import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import createClient from 'openapi-fetch'
import { vi } from 'vitest'
import App from '../App'
import { createCoreClient, getCoreEndpoint } from '../api/core'
import type { components, paths } from '../api/schema'
import { fakeCalendarCore } from '../calendar/test-core'
import { GUID } from '../calendar/test-helpers'
import { fakeShell } from '../test-shell'
import { renderWithProviders } from '../test-utils'

type View = components['schemas']['OnboardingView']
type Status = components['schemas']['StepView']['status']

vi.mock('../api/shell')
vi.mock('../api/core', () => ({ getCoreEndpoint: vi.fn(), createCoreClient: vi.fn() }))

const IDS = ['calendar-accounts', 'calendar-choose', 'reminder-lead-time']

/** The real calendar steps over the calendar fake, with onboarding that behaves like the core's. */
function fakeCore(over: { open?: boolean; newSteps?: string[] } = {}) {
  const cal = fakeCalendarCore()
  const state = { statuses: {} as Record<string, Status>, open: over.open ?? true, posts: [] as { path: string; body: unknown }[] }
  const view = (): View => {
    const steps = IDS.map((id) => ({ id, status: state.statuses[id] ?? ('pending' as const) }))
    const pending = steps.filter((s) => s.status === 'pending')
    const open = state.open && pending.length > 0
    const list = open ? pending : steps.filter((s) => s.status !== 'done')
    return { open, current: list[0]?.id ?? null, new_steps: state.open ? [] : (over.newSteps ?? []), steps }
  }
  const fetch = async (request: Request) => {
    const path = new URL(request.url).pathname
    if (path === '/data') return Response.json({ state: 'ok', problem: null, folder: '/data' })
    if (path === '/notices') return Response.json([])
    if (path === '/notifications/settings') return Response.json({ categories: [] })
    if (path === '/onboarding') return Response.json(view())
    if (path.startsWith('/onboarding/')) {
      const text = await request.text()
      state.posts.push({ path, body: text ? JSON.parse(text) : undefined })
      if (path === '/onboarding/leave') state.open = false
      else state.statuses[path.split('/').pop()!] = JSON.parse(text).status
      return Response.json(view())
    }
    if (path === '/health') return Response.json({ status: 'ok', version: '0.1.0', kinds: [], usable: true, problem: null })
    return cal.fetch(request)
  }
  vi.mocked(createCoreClient).mockImplementation(() => createClient<paths>({ baseUrl: 'http://127.0.0.1:1', fetch }))
  return { cal, state }
}

beforeEach(() => {
  vi.resetAllMocks()
  fakeShell()
  vi.mocked(getCoreEndpoint).mockResolvedValue({ baseUrl: 'http://127.0.0.1:1', token: 't' })
})

const click = (name: string | RegExp) => act(async () => void fireEvent.click(screen.getByRole('button', { name })))
const posted = (state: ReturnType<typeof fakeCore>['state']) => state.posts.map((p) => [p.path.split('/').pop(), (p.body as { status?: string } | undefined)?.status])

test('skipping the connect step makes the choice not applicable, and neither is marked done', async () => {
  const { state } = fakeCore()
  renderWithProviders(<App />)
  expect(await screen.findByRole('heading', { name: 'Calendar accounts' })).toBeInTheDocument()
  await click('Skip')
  expect(await screen.findByText(/Not applicable/)).toBeInTheDocument()
  expect(screen.getByText('Calendar accounts: Not done (skipped)')).toBeInTheDocument()
  await click('Skip')
  expect(await screen.findByRole('heading', { name: 'Meeting reminders' })).toBeInTheDocument()
  expect(screen.getByText('Calendars to watch: Not done (skipped)')).toBeInTheDocument()
  expect(posted(state)).toEqual([
    ['calendar-accounts', 'skipped'],
    ['calendar-choose', 'skipped'],
  ])
})

test('connect, then choose: the primary calendar is selected when the core watches it', async () => {
  const { cal, state } = fakeCore()
  cal.signIn = { state: 'done', code: null, detail: null, account_id: 'a1' }
  cal.calendars = cal.calendars.map((c) => ({ ...c, watched: c.primary }))
  renderWithProviders(<App />)
  await screen.findByLabelText('Calendar service')
  fireEvent.change(screen.getByLabelText(/Application \(client\) ID/), { target: { value: GUID } })
  await click('Sign in with Microsoft 365')
  const dialog = await screen.findByRole('dialog')
  await within(dialog).findByText(/Account connected/)
  await click('Close')
  await waitFor(() => expect(screen.getByRole('button', { name: 'Continue' })).toBeEnabled())
  await click('Continue')
  expect(await screen.findByRole('checkbox', { name: 'Calendar' })).toBeChecked()
  expect(screen.getByRole('checkbox', { name: 'Team' })).not.toBeChecked()
  expect(screen.getByText('Calendar accounts: Done')).toBeInTheDocument()
  expect(posted(state)).toEqual([['calendar-accounts', 'done']])
})

test('a sign-in that fails leaves the step not done, and it can be skipped', async () => {
  const { cal, state } = fakeCore()
  cal.signIn = { state: 'failed', code: 'blocked_by_policy', detail: null, account_id: null }
  renderWithProviders(<App />)
  await screen.findByLabelText('Calendar service')
  fireEvent.change(screen.getByLabelText(/Application \(client\) ID/), { target: { value: GUID } })
  await click('Sign in with Microsoft 365')
  expect(await screen.findByRole('alert')).toHaveTextContent('Blocked by Conditional Access')
  await click('Close')
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(screen.getByText('Calendar accounts: Not done')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled()
  expect(posted(state)).toEqual([])
  await click('Skip')
  expect(await screen.findByText(/Not applicable/)).toBeInTheDocument()
  expect(posted(state)).toEqual([['calendar-accounts', 'skipped']])
})

test('the lead time step saves a time and then completes', async () => {
  const { cal, state } = fakeCore()
  state.statuses = { 'calendar-accounts': 'skipped', 'calendar-choose': 'skipped' }
  renderWithProviders(<App />)
  fireEvent.change(await screen.findByLabelText(/Remind me/), { target: { value: '10' } })
  await click('Save')
  await waitFor(() => expect(cal.leadMinutes).toBe(10))
  await waitFor(() => expect(screen.getByRole('button', { name: 'Continue' })).toBeEnabled())
  await click('Continue')
  expect(await screen.findByText('Core 0.1.0 connected')).toBeInTheDocument()
  expect(posted(state)).toEqual([['reminder-lead-time', 'done'], ['leave', undefined]])
})

test('a user who finished setup is told of the new steps, and the app stays usable', async () => {
  fakeCore({ open: false, newSteps: IDS })
  renderWithProviders(<App />)
  expect(await screen.findByText('Core 0.1.0 connected')).toBeInTheDocument()
  expect(screen.getByText('New setup steps are available.')).toBeInTheDocument()
  expect(screen.queryByRole('region', { name: 'Setup' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Settings' })).toBeEnabled()
  await click('Open setup')
  expect(await screen.findByRole('heading', { name: 'Calendar accounts' })).toBeInTheDocument()
})
