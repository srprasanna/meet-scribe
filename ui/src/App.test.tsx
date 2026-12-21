import { act, fireEvent, screen } from '@testing-library/react'
import createClient from 'openapi-fetch'
import { StrictMode } from 'react'
import { vi } from 'vitest'
import App from './App'
import type { CoreClient } from './api/client'
import { createCoreClient, getCoreEndpoint } from './api/core'
import type { components, paths } from './api/schema'
import { checkForUpdate, downloadUpdate, installAndRelaunch } from './api/updates'
import { pickOpen, pickSave, quitApp, reloadApp } from './api/shell'
import { renderWithProviders, resetUpdatesStore } from './test-utils'
import { fakeShell } from './test-shell'

type DataInfo = components['schemas']['DataInfo']
type ApiError = components['schemas']['ApiError']

vi.mock('./api/shell')
vi.mock('./api/updates')
vi.mock('./api/core', () => ({ getCoreEndpoint: vi.fn(), createCoreClient: vi.fn() }))

const folder = 'C:\\Users\\u\\AppData\\Local\\meet-scribe'
const usable: DataInfo = { state: 'ok', problem: null, folder }
const damaged: DataInfo = { state: 'damaged', problem: 'The database is damaged.', folder }

beforeEach(() => {
  vi.resetAllMocks()
  resetUpdatesStore()
  vi.mocked(getCoreEndpoint).mockResolvedValue({ baseUrl: 'http://127.0.0.1:1', token: 't' })
})

/** A real client over a fake core, whose answers the test can change. */
function fakeCore(data: DataInfo | undefined) {
  const core = {
    data,
    /** When set, `/health` answers 409 with this. */
    conflict: undefined as ApiError | undefined,
    client: undefined as unknown as CoreClient,
    /** The paths posted to, and how to answer the latest. */
    posted: [] as string[],
    answer: (() => {}) as (body: unknown) => void,
    drop: () => {},
    /** What `/updates` says. */
    updates: { available: null } as object,
  }
  const answer = async (request: Request) => {
    const path = new URL(request.url).pathname
    if (path === '/updates/result') return new Response(null, { status: 204 })
    if (path === '/updates') return Response.json(core.updates)
    if (request.method === 'POST') {
      core.posted.push(path)
      return new Promise<Response>((resolve, reject) => {
        core.answer = (body) => resolve(Response.json(body))
        core.drop = () => reject(new TypeError('connection lost'))
      })
    }
    if (path === '/data') return core.data ? Response.json(core.data) : Response.json({}, { status: 503 })
    if (core.conflict) return Response.json(core.conflict, { status: 409 })
    if (path === '/providers') return Response.json({ kinds: [] })
    if (path === '/credential-store') return Response.json({ usable: true, problem: null })
    if (path === '/notices') return Response.json([])
    if (path === '/calendar/agenda') return Response.json({ items: [] })
    if (path === '/calendar/accounts') return Response.json({ accounts: [] })
    if (path === '/notifications/settings') return Response.json({ categories: [] })
    if (path === '/onboarding') return Response.json({ open: false, current: null, new_steps: [], steps: [] })
    return Response.json({ status: 'ok', version: '0.1.0' })
  }
  vi.mocked(createCoreClient).mockImplementation(
    () => (core.client = createClient<paths>({ baseUrl: 'http://127.0.0.1:1', fetch: answer })),
  )
  return core
}

const connected = () => screen.findByText('Core 0.1.0 connected')

test('shows core version and the data folder once connected', async () => {
  fakeShell()
  fakeCore(usable)
  renderWithProviders(<App />)
  expect(await connected()).toBeInTheDocument()
  expect(await screen.findByText(folder)).toBeInTheDocument()
})

test('shows only the data alert, and a way out, when the data cannot be used', async () => {
  fakeShell()
  fakeCore(damaged)
  renderWithProviders(<App />)
  expect(await screen.findByRole('alert')).toHaveTextContent('The database is damaged.')
  expect(screen.queryByText('Core 0.1.0 connected')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Settings' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Quit' }))
  expect(quitApp).toHaveBeenCalled()
})

test('offers Quit while the data is being checked', async () => {
  fakeShell()
  vi.mocked(createCoreClient).mockReturnValue(
    createClient<paths>({ baseUrl: 'http://127.0.0.1:1', fetch: () => new Promise<Response>(() => {}) }),
  )
  await act(async () => renderWithProviders(<App />))
  expect(screen.getByRole('button', { name: 'Quit' })).toBeInTheDocument()
})

test('does not carry on when the data state cannot be read', async () => {
  fakeShell()
  fakeCore(undefined)
  renderWithProviders(<App />)
  expect(await screen.findByRole('alert')).toHaveTextContent('Core unavailable')
  expect(screen.queryByText('Core 0.1.0 connected')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Quit' }))
  expect(quitApp).toHaveBeenCalled()
})

test('shows Settings, with Quit, when the shell asks for it', async () => {
  const shell = fakeShell()
  fakeCore(usable)
  renderWithProviders(<App />)
  await connected()
  await act(async () => shell.navigate('/settings'))
  expect(screen.getByRole('heading', { name: 'Settings' })).toBeInTheDocument()
  expect(await screen.findByRole('checkbox', { name: /when you sign in/ })).not.toBeChecked()
  fireEvent.click(screen.getByRole('button', { name: 'Quit' }))
  expect(quitApp).toHaveBeenCalledTimes(1)
})

test('shows the agenda from the navigation and when the shell asks for it', async () => {
  const shell = fakeShell()
  fakeCore(usable)
  renderWithProviders(<App />)
  await connected()
  fireEvent.click(screen.getByRole('button', { name: 'Agenda' }))
  expect(await screen.findByRole('heading', { name: 'Agenda' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Agenda' })).toHaveAttribute('aria-current', 'page')
  expect(screen.queryByText('Core 0.1.0 connected')).not.toBeInTheDocument()
  // With no account, the agenda offers to connect one, which leads to the calendar settings.
  fireEvent.click(await screen.findByRole('button', { name: 'Connect a calendar' }))
  expect(await screen.findByRole('heading', { name: 'Calendar accounts' })).toBeInTheDocument()
  await act(async () => shell.navigate('/agenda'))
  expect(await screen.findByRole('heading', { name: 'Agenda' })).toBeInTheDocument()
})

test('remembers a page asked for while the core was starting', async () => {
  const shell = fakeShell({ state: 'starting' })
  fakeCore(usable)
  renderWithProviders(<App />)
  await act(async () => shell.navigate('/settings/updates'))
  expect(screen.queryByRole('heading', { name: 'Updates' })).not.toBeInTheDocument()
  await act(async () => shell.status({ state: 'ready' }))
  expect(await screen.findByRole('heading', { name: 'Updates' })).toBeInTheDocument()
})

test('reaches every page from inside the window', async () => {
  fakeShell()
  fakeCore(usable)
  renderWithProviders(<App />)
  await connected()
  fireEvent.click(screen.getByRole('button', { name: 'Settings' }))
  for (const name of ['Providers', 'Updates', 'Diagnostics', 'Data']) {
    fireEvent.click(screen.getByRole('button', { name }))
    expect(screen.getByRole('heading', { name })).toBeInTheDocument()
  }
  expect(await screen.findByText(folder)).toBeInTheDocument()
  expect(screen.getByRole('heading', { name: 'Your data', level: 4 })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Home' }))
  expect(await connected()).toBeInTheDocument()
})

test('stops listening for pages when it goes away, also in strict mode', async () => {
  const shell = fakeShell()
  fakeCore(usable)
  const view = await act(async () =>
    renderWithProviders(
      <StrictMode>
        <App />
      </StrictMode>,
    ),
  )
  expect(shell.navigateListeners.size).toBe(1)
  await act(async () => view.unmount())
  expect(shell.navigateListeners.size).toBe(0)
})

test('switches to the data alert when a request finds the data unusable', async () => {
  const shell = fakeShell()
  const core = fakeCore(usable)
  renderWithProviders(<App />)
  await connected()
  await act(async () => shell.navigate('/settings'))
  core.data = damaged
  core.conflict = { code: 'data-unavailable', detail: 'Damaged.', missing: [] }
  const result = await act(() => core.client.GET('/health'))
  expect(await screen.findByRole('alert')).toHaveTextContent('The database is damaged.')
  expect(screen.queryByRole('heading', { name: 'Settings' })).not.toBeInTheDocument()
  // The caller can still read the error itself.
  expect(result.error).toEqual(core.conflict)
})

test('does not re-read the data for another kind of conflict', async () => {
  fakeShell()
  const core = fakeCore(usable)
  renderWithProviders(<App />)
  await connected()
  // The page reads the data too: let it, before the answer changes.
  await screen.findByText(folder)
  core.data = damaged
  core.conflict = { code: 'recording', detail: 'Busy.', missing: [] }
  await act(() => core.client.GET('/health'))
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})

test('checks the data again after the core restarts', async () => {
  const shell = fakeShell()
  const core = fakeCore(usable)
  renderWithProviders(<App />)
  await connected()
  core.data = damaged
  await act(async () => shell.status({ state: 'restarting', attempt: 1 }))
  await act(async () => shell.status({ state: 'ready' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('The database is damaged.')
})

const click = (name: string) => act(async () => void fireEvent.click(screen.getByRole('button', { name })))

/** In Settings, with a backup under way. */
async function backingUp() {
  const shell = fakeShell()
  const core = fakeCore(usable)
  vi.mocked(pickSave).mockResolvedValue('C:\\backups\\b.zip')
  renderWithProviders(<App />)
  await connected()
  await act(async () => shell.navigate('/settings/data'))
  await screen.findByRole('button', { name: 'Back up…' })
  await click('Back up…')
  await vi.waitFor(() => expect(core.posted).toEqual(['/data/backup']))
  return { shell, core }
}

const saved = { ok: true, error: null, missing: [] }

test('keeps an operation and its result while the user is on other pages', async () => {
  const { shell, core } = await backingUp()
  await act(async () => shell.navigate('/'))
  expect(screen.getByRole('status')).toHaveTextContent('Saving a backup')
  await act(async () => shell.navigate('/settings/data'))
  expect(await screen.findByRole('button', { name: 'Back up…' })).toBeDisabled()
  expect(screen.getByRole('button', { name: 'Delete all data…' })).toBeDisabled()
  await act(async () => shell.navigate('/settings/updates'))
  await act(async () => core.answer(saved))
  expect(await screen.findByText('Your backup was saved.')).toBeInTheDocument()
  expect(core.posted).toHaveLength(1)
})

test('keeps an operation when the view changes to the data alert', async () => {
  const { core } = await backingUp()
  core.data = damaged
  core.conflict = { code: 'data-unavailable', detail: 'Damaged.', missing: [] }
  await act(() => core.client.GET('/health'))
  expect(await screen.findByRole('button', { name: 'Restore a backup…' })).toBeDisabled()
  expect(screen.getByRole('status')).toHaveTextContent('Saving a backup')
  await act(async () => core.answer({ ok: false, error: 'The data is damaged.', missing: [] }))
  expect(await screen.findByText('The data is damaged.')).toBeInTheDocument()
})

test('keeps what happened when the core restarts during an operation', async () => {
  const { shell, core } = await backingUp()
  await act(async () => shell.status({ state: 'restarting', attempt: 1 }))
  await act(async () => core.drop())
  await act(async () => shell.status({ state: 'ready' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('whether the backup was saved')
})

test('reads the data again after restoring over damaged data', async () => {
  fakeShell()
  const core = fakeCore(damaged)
  vi.mocked(pickOpen).mockResolvedValue('C:\\backups\\b.zip')
  renderWithProviders(<App />)
  await screen.findByRole('button', { name: 'Restore a backup…' })
  await click('Restore a backup…')
  await click('Replace my data')
  await vi.waitFor(() => expect(core.posted).toEqual(['/data/restore']))
  core.data = usable
  await act(async () => core.answer({ ok: true, error: null }))
  expect(await connected()).toBeInTheDocument()
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  expect(screen.getByText('Your backup was restored.')).toBeInTheDocument()
  expect(reloadApp).not.toHaveBeenCalled()
})

test('tells the user of an update the core has found, and shows its notes on the updates page', async () => {
  fakeShell()
  const core = fakeCore(usable)
  core.updates = { available: { version: '0.2.0', notes: 'What changed' } }
  renderWithProviders(<App />)
  expect(await screen.findByText('Version 0.2.0 of Meet Scribe is available.')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'See what changed' }))
  expect(await screen.findByText('What changed')).toBeInTheDocument()
})

test('Later hides the notice in the main window but the update stays on the updates page', async () => {
  fakeShell()
  const core = fakeCore(usable)
  core.updates = { available: { version: '0.2.0', notes: 'What changed' } }
  renderWithProviders(<App />)
  await screen.findByText('Version 0.2.0 of Meet Scribe is available.')
  fireEvent.click(screen.getByRole('button', { name: 'Later' }))
  expect(screen.queryByText('Version 0.2.0 of Meet Scribe is available.')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Settings' }))
  fireEvent.click(await screen.findByRole('button', { name: 'Updates' }))
  expect(await screen.findByText('Version 0.2.0 is available.')).toBeInTheDocument()
})

test('test_install_param_valid_starts_install_flow', async () => {
  const shell = fakeShell()
  const core = fakeCore(usable)
  core.updates = { install_allowed: true, self_updating: true, available: null }
  vi.mocked(checkForUpdate).mockResolvedValue({ version: '0.2.0', body: 'What changed' } as never)
  vi.mocked(downloadUpdate).mockResolvedValue()
  vi.mocked(installAndRelaunch).mockResolvedValue()
  renderWithProviders(<App />)
  await connected()
  await act(async () => shell.navigate('/settings/updates?install=1'))
  await vi.waitFor(() => expect(installAndRelaunch).toHaveBeenCalledTimes(1))
  expect(await screen.findByText(/Installing Meet Scribe 0\.2\.0/)).toBeInTheDocument()
  expect(downloadUpdate).toHaveBeenCalledTimes(1)
})

test('a navigate target that is not ours is ignored', async () => {
  const shell = fakeShell()
  const core = fakeCore(usable)
  core.updates = { install_allowed: true, self_updating: true, available: null }
  renderWithProviders(<App />)
  await connected()
  await act(async () => shell.navigate('/settings/updates?install=2'))
  await act(async () => shell.navigate('https://example.com'))
  expect(screen.queryByRole('heading', { name: 'Updates' })).not.toBeInTheDocument()
  expect(checkForUpdate).not.toHaveBeenCalled()
})
