import { act, fireEvent, screen } from '@testing-library/react'
import { vi } from 'vitest'
import { CoreContext, type CoreClient } from '../api/client'
import { createCoreClient } from '../api/core'
import type { components } from '../api/schema'
import { getCoreStatus, pickSave } from '../api/shell'
import { fakeShell } from '../test-shell'
import { renderWithProviders } from '../test-utils'
import DiagnosticsPage from './DiagnosticsPage'

vi.mock('../api/core', () => ({ createCoreClient: vi.fn() }))
vi.mock('../api/shell')

const chosen = '/home/u/Documents/diagnostics.zip'
const logs = '/home/u/.local/share/meet-scribe/logs'

beforeEach(() => {
  vi.resetAllMocks()
  fakeShell()
  vi.mocked(pickSave).mockResolvedValue(chosen)
})

type System = components['schemas']['SystemInfo']
const native: System = { app_architecture: 'ARM64', computer_architecture: 'ARM64' }
const systemIs = (data: System) => async () => ({ data, error: undefined, response: new Response() })

function show(reply: (path: string) => Promise<unknown>, system: () => Promise<unknown> = systemIs(native)) {
  const POST = vi.fn(reply)
  const GET = vi.fn(system)
  vi.mocked(createCoreClient).mockReturnValue({ GET, POST } as unknown as CoreClient)
  const client = createCoreClient({ baseUrl: 'http://127.0.0.1:1', token: 't' })
  renderWithProviders(
    <CoreContext value={client}>
      <DiagnosticsPage />
    </CoreContext>,
  )
  return POST
}

const answer = (data: unknown) => async () => ({ data, error: undefined })
const click = (name: string) => act(async () => void fireEvent.click(screen.getByRole('button', { name })))

test('says that nothing is sent anywhere', () => {
  show(answer({}))
  expect(screen.getByText(/collects no telemetry/)).toBeInTheDocument()
})

test('opens the log folder without a message', async () => {
  const post = show(answer({ opened: true, path: logs }))
  await click('Open log folder')
  expect(post).toHaveBeenCalledWith('/diagnostics/open-logs')
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})

test('shows the path when the folder cannot be opened', async () => {
  show(answer({ opened: false, path: logs }))
  await click('Open log folder')
  expect(await screen.findByRole('alert')).toHaveTextContent(logs)
})

test('says so when there is no answer from the core', async () => {
  show(() => Promise.reject(new Error('lost')))
  await click('Open log folder')
  expect(await screen.findByRole('alert')).toHaveTextContent('no answer')
})

test('exports where the user chooses, with the core status', async () => {
  fakeShell({ state: 'restarting', attempt: 2 })
  const post = show(answer({ ok: true, error: null }))
  await click('Export diagnostics…')
  expect(pickSave).toHaveBeenCalledWith(expect.stringMatching(/^meet-scribe-diagnostics-\d{4}-\d\d-\d\d\.zip$/))
  expect(getCoreStatus).toHaveBeenCalled()
  expect(post).toHaveBeenCalledWith('/diagnostics/export', {
    body: { destination: chosen, core_status: 'restarting' },
  })
  expect(await screen.findByRole('status')).toHaveTextContent('Your diagnostics bundle was saved.')
})

test('does nothing when choosing a file is cancelled', async () => {
  vi.mocked(pickSave).mockResolvedValue(null)
  const post = show(answer({ ok: true, error: null }))
  await click('Export diagnostics…')
  expect(post).not.toHaveBeenCalled()
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})

test('reports a failed export in the core’s words', async () => {
  show(answer({ ok: false, error: 'The bundle could not be saved there.' }))
  await click('Export diagnostics…')
  expect(await screen.findByRole('alert')).toHaveTextContent('could not be saved there')
})

test('reports a file chooser that fails', async () => {
  vi.mocked(pickSave).mockRejectedValue(new Error('no'))
  const post = show(answer({ ok: true, error: null }))
  await click('Export diagnostics…')
  expect(post).not.toHaveBeenCalled()
  expect(await screen.findByRole('alert')).toHaveTextContent('file chooser')
})

/** The value next to a term in the list of facts. */
async function fact(term: string) {
  const label = await screen.findByText(term)
  return label.nextElementSibling
}

test.each([
  ['a native build', native, 'ARM64', 'ARM64'],
  ['an x64 build on an ARM64 computer', { app_architecture: 'x64', computer_architecture: 'ARM64' }, 'x64', 'ARM64'],
  ['a computer that does not say', { app_architecture: 'x64', computer_architecture: null }, 'x64', 'Unknown'],
])('shows the architectures of %s', async (_, system, app, computer) => {
  show(answer({ opened: true, path: logs }), systemIs(system))
  expect(await fact('App architecture')).toHaveTextContent(app)
  expect(await fact('Computer architecture')).toHaveTextContent(computer)
  await click('Open log folder')
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})

test('says why the architectures could not be read, and the rest still works', async () => {
  show(answer({ ok: true, error: null }), async () => ({
    data: undefined,
    error: { code: 'services_unavailable', detail: 'The core is stopping.' },
    response: new Response(null, { status: 503 }),
  }))
  expect(await screen.findByRole('alert')).toHaveTextContent('The core is stopping.')
  expect(screen.queryByText('App architecture')).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Open log folder' })).toBeEnabled()
  await click('Export diagnostics…')
  expect(await screen.findByRole('status')).toHaveTextContent('Your diagnostics bundle was saved.')
})
