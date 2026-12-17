import { act, fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from '../test-utils'
import createClient from 'openapi-fetch'
import { vi } from 'vitest'
import App from '../App'
import type { CoreClient } from '../api/client'
import { createCoreClient, getCoreEndpoint } from '../api/core'
import type { components, paths } from '../api/schema'
import { autostart, pickOpen, quitApp } from '../api/shell'
import { fakeShell } from '../test-shell'

type View = components['schemas']['OnboardingView']
type Status = components['schemas']['StepView']['status']

vi.mock('../api/shell')
vi.mock('../api/core', () => ({ getCoreEndpoint: vi.fn(), createCoreClient: vi.fn() }))
// Real steps are tried in steps.test.tsx.
vi.mock('./steps', () => ({
  STEP_NAMES: { first: 'First', second: 'Second', third: 'Third' },
  STEP_COMPONENTS: {
    first: ({ done }: { done: () => void }) => <button onClick={done}>Finish first</button>,
    second: ({ done }: { done: () => void }) => <button onClick={done}>Finish second</button>,
    third: ({ done }: { done: () => void }) => <button onClick={done}>Finish third</button>,
  },
}))

const folder = '/home/u/.local/share/meet-scribe'
const ids = ['first', 'second', 'third']

/** The view the core would give for these statuses, by the rules of `scribe.core.onboarding`. */
function viewOf(statuses: Status[], closed: boolean, newSteps: string[] = []): View {
  const steps = ids.map((id, i) => ({ id, status: statuses[i] ?? ('pending' as const) }))
  const pending = steps.filter((s) => s.status === 'pending')
  const open = !closed && pending.length > 0
  const list = open ? pending : steps.filter((s) => s.status !== 'done')
  return { open, current: list[0]?.id ?? null, new_steps: newSteps, steps }
}

/** A fake core over a real client, with onboarding that behaves like the real one. */
function fakeCore(initial: View) {
  const core = {
    view: initial,
    closed: !initial.open,
    onboardingFails: false,
    damaged: false,
    /** What `/data/restore` leaves behind, when it is asked to. */
    restored: undefined as View | undefined,
    recordFails: false,
    leaveFails: false,
    posts: [] as { path: string; body: unknown }[],
    client: undefined as unknown as CoreClient,
  }
  const fetch = async (request: Request) => {
    const path = new URL(request.url).pathname
    if (path === '/data') {
      return Response.json({ state: core.damaged ? 'damaged' : 'ok', problem: core.damaged ? 'Damaged.' : null, folder })
    }
    if (path === '/notices') return Response.json([])
    if (path === '/notifications/settings') return Response.json({ categories: [] })
    if (path === '/onboarding' && request.method === 'GET') {
      return core.onboardingFails ? Response.json({}, { status: 503 }) : Response.json(core.view)
    }
    if (request.method === 'POST') {
      const text = await request.text()
      core.posts.push({ path, body: text ? JSON.parse(text) : undefined })
      if (path === '/data/restore' || path === '/data/delete') {
        core.damaged = false
        core.view = core.restored ?? viewOf([], false)
        core.closed = !core.view.open
        return Response.json(path === '/data/delete' ? { ok: true, remaining: [], credentials_remain: false, credentials_problem: null } : { ok: true, error: null })
      }
      if (path === '/onboarding/leave') {
        if (core.leaveFails) throw new TypeError('connection lost')
        core.closed = true
        core.view = { ...core.view, open: false, new_steps: [] }
        return Response.json(core.view)
      }
      if (core.recordFails) return Response.json({ code: 'data-busy', detail: 'Busy', missing: [] }, { status: 409 })
      const id = path.split('/').pop()
      const next = core.view.steps.map((s) => (s.id === id ? { ...s, status: JSON.parse(text).status } : s))
      core.view = viewOf(
        next.map((s) => s.status),
        core.closed,
      )
      return Response.json(core.view)
    }
    return Response.json({ status: 'ok', version: '0.1.0', kinds: [], usable: true, problem: null })
  }
  vi.mocked(createCoreClient).mockImplementation(
    () => (core.client = createClient<paths>({ baseUrl: 'http://127.0.0.1:1', fetch })),
  )
  return core
}

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(getCoreEndpoint).mockResolvedValue({ baseUrl: 'http://127.0.0.1:1', token: 't' })
})

const click = (name: string) => act(async () => void fireEvent.click(screen.getByRole('button', { name })))
const connected = () => screen.findByText('Core 0.1.0 connected')

test('opens on the first step when the core says setup is open, and not the app', async () => {
  fakeShell()
  fakeCore(viewOf([], false))
  renderWithProviders(<App />)
  expect(await screen.findByRole('button', { name: 'Finish first' })).toBeInTheDocument()
  expect(screen.queryByText('Core 0.1.0 connected')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Settings' })).not.toBeInTheDocument()
})

test('starts at the step the core names after an interrupted setup', async () => {
  fakeShell()
  fakeCore(viewOf(['done', 'skipped'], false))
  renderWithProviders(<App />)
  expect(await screen.findByRole('button', { name: 'Finish third' })).toBeInTheDocument()
})

test('Skip records skipped and moves on, and the step is listed as not done', async () => {
  fakeShell()
  const core = fakeCore(viewOf([], false))
  renderWithProviders(<App />)
  await screen.findByRole('button', { name: 'Finish first' })
  await click('Skip')
  expect(await screen.findByRole('button', { name: 'Finish second' })).toBeInTheDocument()
  expect(core.posts).toEqual([{ path: '/onboarding/steps/first', body: { status: 'skipped' } }])
  expect(screen.getByText('First: Not done (skipped)')).toBeInTheDocument()
})

test('finishing a step records done and moves on; the last one shows the app', async () => {
  fakeShell()
  const core = fakeCore(viewOf([], false))
  renderWithProviders(<App />)
  for (const name of ['first', 'second']) {
    await screen.findByRole('button', { name: `Finish ${name}` })
    await click(`Finish ${name}`)
  }
  await screen.findByRole('button', { name: 'Finish third' })
  expect(screen.getByText('First: Done')).toBeInTheDocument()
  await click('Finish third')
  expect(await connected()).toBeInTheDocument()
  expect(core.posts.map((p) => p.path)).toEqual([
    '/onboarding/steps/first',
    '/onboarding/steps/second',
    '/onboarding/steps/third',
    '/onboarding/leave',
  ])
})

test('Leave setup posts leave and shows the app', async () => {
  fakeShell()
  const core = fakeCore(viewOf([], false))
  renderWithProviders(<App />)
  await screen.findByRole('button', { name: 'Finish first' })
  await click('Leave setup')
  expect(await connected()).toBeInTheDocument()
  expect(core.posts).toEqual([{ path: '/onboarding/leave', body: undefined }])
  expect(screen.queryByRole('region', { name: 'Setup' })).not.toBeInTheDocument()
})

test('Leave setup shows the app even when the core does not answer', async () => {
  fakeShell()
  const core = fakeCore(viewOf([], false))
  core.leaveFails = true
  renderWithProviders(<App />)
  await screen.findByRole('button', { name: 'Finish first' })
  await click('Leave setup')
  expect(await connected()).toBeInTheDocument()
})

test('a closed view does not show the flow', async () => {
  fakeShell()
  fakeCore(viewOf(['skipped'], true))
  renderWithProviders(<App />)
  expect(await connected()).toBeInTheDocument()
  expect(screen.queryByRole('region', { name: 'Setup' })).not.toBeInTheDocument()
  expect(screen.queryByRole('status')).not.toBeInTheDocument()
})

test('a failed onboarding request does not keep the user out of the app', async () => {
  fakeShell()
  const core = fakeCore(viewOf([], false))
  core.onboardingFails = true
  renderWithProviders(<App />)
  expect(await connected()).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Settings' })).toBeInTheDocument()
})

test('a step that could not be recorded stays, says so, and can still be left', async () => {
  fakeShell()
  const core = fakeCore(viewOf([], false))
  core.recordFails = true
  renderWithProviders(<App />)
  await screen.findByRole('button', { name: 'Finish first' })
  await click('Skip')
  expect(await screen.findByRole('alert')).toHaveTextContent('could not be saved')
  expect(screen.getByRole('button', { name: 'Finish first' })).toBeInTheDocument()
  core.recordFails = false
  await click('Skip')
  expect(await screen.findByRole('button', { name: 'Finish second' })).toBeInTheDocument()
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})

test('Settings resumes setup at the first step not done, keeping the answers', async () => {
  const shell = fakeShell()
  const core = fakeCore(viewOf(['done', 'skipped'], true))
  renderWithProviders(<App />)
  await connected()
  await act(async () => shell.navigate('/settings'))
  await click('Resume setup')
  expect(await screen.findByRole('button', { name: 'Finish second' })).toBeInTheDocument()
  expect(screen.getByText('First: Done')).toBeInTheDocument()
  await click('Skip')
  expect(await screen.findByRole('button', { name: 'Finish third' })).toBeInTheDocument()
  await click('Leave setup')
  expect(await screen.findByRole('heading', { name: 'Settings' })).toBeInTheDocument()
  expect(core.posts.at(-1)?.path).toBe('/onboarding/leave')
})

test('a resumed flow does not offer a step the user has just skipped again', async () => {
  const shell = fakeShell()
  fakeCore(viewOf(['skipped', 'skipped', 'skipped'], true))
  renderWithProviders(<App />)
  await connected()
  await act(async () => shell.navigate('/settings'))
  await click('Resume setup')
  await click('Skip')
  expect(await screen.findByRole('button', { name: 'Finish second' })).toBeInTheDocument()
  await click('Skip')
  await click('Skip')
  expect(await screen.findByRole('heading', { name: 'Settings' })).toBeInTheDocument()
})

test('setup that cannot be opened from Settings says so', async () => {
  const shell = fakeShell()
  const core = fakeCore(viewOf([], true))
  renderWithProviders(<App />)
  await connected()
  await act(async () => shell.navigate('/settings'))
  core.onboardingFails = true
  await click('Resume setup')
  expect(await screen.findByRole('alert')).toHaveTextContent('could not be opened')
  expect(screen.getByRole('heading', { name: 'Settings' })).toBeInTheDocument()
})

test('a new step is announced while the app stays usable', async () => {
  const shell = fakeShell()
  fakeCore(viewOf(['done', 'done', 'done'], true, ['third']))
  renderWithProviders(<App />)
  expect(await connected()).toBeInTheDocument()
  expect(screen.getByRole('status')).toHaveTextContent('A new setup step is available.')
  await act(async () => shell.navigate('/settings'))
  expect(screen.getByRole('button', { name: 'Providers' })).toBeEnabled()
  await click('Open setup')
  expect(await screen.findByRole('region', { name: 'Setup' })).toBeInTheDocument()
})

test('a new step the UI has no component for is not announced', async () => {
  fakeShell()
  fakeCore(viewOf([], true, ['unknown-step']))
  renderWithProviders(<App />)
  expect(await connected()).toBeInTheDocument()
  expect(screen.queryByRole('status')).not.toBeInTheDocument()
})

test('a step with no component is passed over', async () => {
  fakeShell()
  const core = fakeCore(viewOf([], false))
  core.view = {
    ...core.view,
    current: 'nobody',
    steps: [{ id: 'nobody', status: 'pending' }, ...core.view.steps],
  }
  renderWithProviders(<App />)
  expect(await screen.findByRole('button', { name: 'Finish first' })).toBeInTheDocument()
})

test('with nothing left to offer the flow says so and can be left', async () => {
  const shell = fakeShell()
  fakeCore(viewOf(['done', 'done', 'done'], true))
  renderWithProviders(<App />)
  await connected()
  await act(async () => shell.navigate('/settings'))
  await click('Resume setup')
  expect(await screen.findByText('There is nothing left to set up.')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Skip' })).not.toBeInTheDocument()
  await click('Leave setup')
  expect(await screen.findByRole('heading', { name: 'Settings' })).toBeInTheDocument()
})

test('Quit stays reachable in setup', async () => {
  fakeShell()
  fakeCore(viewOf([], false))
  renderWithProviders(<App />)
  await screen.findByRole('button', { name: 'Finish first' })
  await click('Quit')
  expect(quitApp).toHaveBeenCalled()
})

test('a page the shell asks for comes before setup, which is not closed for good', async () => {
  const shell = fakeShell()
  const core = fakeCore(viewOf([], false))
  renderWithProviders(<App />)
  await screen.findByRole('button', { name: 'Finish first' })
  await act(async () => shell.navigate('/settings/updates'))
  expect(await screen.findByRole('heading', { name: 'Updates' })).toBeInTheDocument()
  expect(core.posts).toEqual([])
})

test('a page asked for while the core was starting comes before setup too', async () => {
  const shell = fakeShell({ state: 'starting' })
  fakeCore(viewOf([], false))
  renderWithProviders(<App />)
  await act(async () => shell.navigate('/settings'))
  await act(async () => shell.status({ state: 'ready' }))
  expect(await screen.findByRole('heading', { name: 'Settings' })).toBeInTheDocument()
})

test('setup does not open, and the data alert shows, while the data cannot be used', async () => {
  fakeShell()
  const core = fakeCore(viewOf([], false))
  core.damaged = true
  renderWithProviders(<App />)
  expect(await screen.findByRole('alert')).toHaveTextContent('Damaged.')
  expect(screen.queryByRole('region', { name: 'Setup' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Finish first' })).not.toBeInTheDocument()
})

test('setup follows restored data, which the user may already have been through', async () => {
  fakeShell()
  const core = fakeCore(viewOf([], false))
  core.damaged = true
  core.restored = viewOf(['done', 'done', 'done'], true)
  vi.mocked(pickOpen).mockResolvedValue('/backups/b.zip')
  renderWithProviders(<App />)
  await screen.findByRole('button', { name: 'Restore a backup…' })
  await click('Restore a backup…')
  await click('Replace my data')
  expect(await connected()).toBeInTheDocument()
  expect(screen.queryByRole('region', { name: 'Setup' })).not.toBeInTheDocument()
})

test('setup opens again after delete all, as on a first run', async () => {
  const shell = fakeShell()
  const core = fakeCore(viewOf(['skipped', 'skipped', 'skipped'], true))
  vi.mocked(autostart.disable).mockResolvedValue()
  renderWithProviders(<App />)
  await connected()
  await act(async () => shell.navigate('/settings/data'))
  await click('Delete all data…')
  await click('Delete everything')
  expect(await screen.findByRole('button', { name: 'Finish first' })).toBeInTheDocument()
  expect(core.posts.map((p) => p.path)).toContain('/data/delete')
})
