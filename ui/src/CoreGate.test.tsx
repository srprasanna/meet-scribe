import { act, fireEvent, screen } from '@testing-library/react'
import { StrictMode } from 'react'
import { vi } from 'vitest'
import CoreGate from './CoreGate'
import { useCore, type CoreClient } from './api/client'
import { createCoreClient, getCoreEndpoint } from './api/core'
import { getCoreStatus, onCoreStatus, quitApp, retryCore, type CoreStatus } from './api/shell'
import { checkForUpdate, downloadUpdate, installAndRelaunch } from './api/updates'
import { useUpdatesStore } from './updates/store'
import { renderWithProviders, resetUpdatesStore } from './test-utils'
import { fakeShell } from './test-shell'

vi.mock('./api/shell')
vi.mock('./api/updates')
vi.mock('./api/core', () => ({ getCoreEndpoint: vi.fn(), createCoreClient: vi.fn() }))

beforeEach(() => {
  vi.resetAllMocks()
  resetUpdatesStore()
  vi.mocked(getCoreEndpoint).mockResolvedValue({ baseUrl: 'http://127.0.0.1:1', token: 't' })
  vi.mocked(createCoreClient).mockReturnValue({} as CoreClient)
})

function Child() {
  useCore()
  return <p>child</p>
}

const gate = (
  <CoreGate>
    <Child />
  </CoreGate>
)

/** Renders and lets the subscription and the status query finish. */
async function show(ui = gate) {
  return await act(async () => renderWithProviders(ui))
}

/** Quit is the one thing always on offer: closing the window only hides it. */
function expectOnlyQuit() {
  expect(screen.getAllByRole('button')).toHaveLength(1)
  fireEvent.click(screen.getByRole('button', { name: 'Quit' }))
  expect(quitApp).toHaveBeenCalledTimes(1)
}

test.each([
  [{ state: 'starting' }, 'Starting Meet Scribe'],
  [{ state: 'restarting', attempt: 3 }, 'Restarting the core (attempt 3)'],
] as [CoreStatus, string][])('says so and offers only Quit while %o', async (status, text) => {
  fakeShell(status)
  await show()
  expect(screen.getByText(text, { exact: false })).toBeInTheDocument()
  expect(screen.queryByText('child')).not.toBeInTheDocument()
  expectOnlyQuit()
  expect(getCoreEndpoint).not.toHaveBeenCalled()
})

test('shows the children once the core is ready', async () => {
  const shell = fakeShell({ state: 'starting' })
  await show()
  await act(async () => shell.status({ state: 'ready' }))
  expect(screen.getByText('child')).toBeInTheDocument()
  expectOnlyQuit()
})

test('offers Quit while connecting', async () => {
  fakeShell()
  vi.mocked(getCoreEndpoint).mockReturnValue(new Promise(() => {}))
  await show()
  expect(screen.getByText('Connecting to core', { exact: false })).toBeInTheDocument()
  expectOnlyQuit()
})

test('shows where the logs are and offers to try again or quit when the core has failed', async () => {
  fakeShell({ state: 'failed', reason: 'the core stopped', logDir: '/home/u/logs' })
  await show()
  const alert = screen.getByRole('alert')
  expect(alert).toHaveTextContent('the core stopped')
  expect(alert).toHaveTextContent('/home/u/logs')
  expect(screen.queryByText('child')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
  expect(retryCore).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByRole('button', { name: 'Quit' }))
  expect(quitApp).toHaveBeenCalledTimes(1)
})

test('still offers Check for updates when the core has failed, so an update can repair it', async () => {
  fakeShell({ state: 'failed', reason: 'the core stopped', logDir: '' })
  vi.mocked(checkForUpdate).mockResolvedValue({ version: '0.9.0', body: 'Repairs the core' } as never)
  await show()
  await act(async () => void fireEvent.click(screen.getByRole('button', { name: 'Check for updates' })))
  expect(checkForUpdate).toHaveBeenCalledTimes(1)
  expect(screen.getByText('Version 0.9.0 is available.')).toBeInTheDocument()
  expect(screen.getByText('Repairs the core')).toBeInTheDocument()
})

test('shows the install while the core is stopped for it, then the gate again if it fails', async () => {
  const shell = fakeShell({ state: 'failed', reason: 'the core stopped', logDir: '' })
  vi.mocked(checkForUpdate).mockResolvedValue({ version: '0.9.0', body: 'x' } as never)
  vi.mocked(downloadUpdate).mockResolvedValue()
  let fail: (e: Error) => void = () => {}
  vi.mocked(installAndRelaunch).mockImplementation(() => new Promise((_, reject) => (fail = reject)))
  await show()
  await act(async () => void fireEvent.click(screen.getByRole('button', { name: 'Check for updates' })))
  // The panel itself offers no install without a core; the install is already under way here.
  expect(screen.queryByRole('button', { name: 'Install' })).not.toBeInTheDocument()
  await act(async () => void useUpdatesStore.getState().startInstall())
  // Stopping the core shows as starting, which must not hide the install.
  await act(async () => shell.status({ state: 'starting' }))
  expect(screen.getByRole('status')).toHaveTextContent('Installing Meet Scribe 0.9.0')
  expect(screen.queryByText('Starting Meet Scribe', { exact: false })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Quit' })).toBeInTheDocument()
  await act(async () => fail(new Error('refused')))
  expect(screen.getByText('Starting Meet Scribe…')).toBeInTheDocument()
  await act(async () => shell.status({ state: 'ready' }))
  expect(screen.getByText('child')).toBeInTheDocument()
})

test('names no log folder when there is none', async () => {
  fakeShell({ state: 'failed', reason: 'boom', logDir: '' })
  await show()
  expect(screen.getByRole('alert')).not.toHaveTextContent('Logs')
})

test('asks for the endpoint again after a restart', async () => {
  const shell = fakeShell()
  await show()
  await act(async () => shell.status({ state: 'restarting', attempt: 1 }))
  expect(screen.queryByText('child')).not.toBeInTheDocument()
  await act(async () => shell.status({ state: 'ready' }))
  expect(screen.getByText('child')).toBeInTheDocument()
  expect(getCoreEndpoint).toHaveBeenCalledTimes(2)
})

test('asks again even when a restart is over before it was ever shown', async () => {
  const shell = fakeShell()
  await show()
  await act(async () => {
    shell.status({ state: 'restarting', attempt: 1 })
    shell.status({ state: 'ready' })
  })
  expect(getCoreEndpoint).toHaveBeenCalledTimes(2)
})

test('listens before asking for the status', async () => {
  fakeShell()
  let listening!: () => void
  vi.mocked(onCoreStatus).mockReturnValue(new Promise((resolve) => (listening = () => resolve(() => {}))))
  await show()
  expect(getCoreStatus).not.toHaveBeenCalled()
  await act(async () => listening())
  expect(getCoreStatus).toHaveBeenCalled()
})

test('does not let a late answer overwrite a newer event', async () => {
  const shell = fakeShell()
  let answer!: (status: CoreStatus) => void
  vi.mocked(getCoreStatus).mockReturnValue(new Promise((resolve) => (answer = resolve)))
  await show()
  await act(async () => shell.status({ state: 'ready' }))
  await act(async () => answer({ state: 'starting' }))
  expect(screen.getByText('child')).toBeInTheDocument()
})

test('stops listening when it goes away, also in strict mode', async () => {
  const shell = fakeShell()
  const view = await show(<StrictMode>{gate}</StrictMode>)
  expect(shell.statusListeners.size).toBe(1)
  await act(async () => view.unmount())
  expect(shell.statusListeners.size).toBe(0)
})

test('says the core is unavailable without a shell to ask', async () => {
  fakeShell()
  vi.mocked(onCoreStatus).mockRejectedValue(new Error('no shell'))
  await show()
  expect(screen.getByRole('alert')).toHaveTextContent('Core unavailable: no shell')
  expectOnlyQuit()
})

test('says the core is unavailable when its endpoint cannot be had', async () => {
  fakeShell()
  vi.mocked(getCoreEndpoint).mockRejectedValue('core did not become ready in time')
  await show()
  expect(screen.getByRole('alert')).toHaveTextContent('Core unavailable: core did not become ready in time')
  expectOnlyQuit()
  expect(screen.queryByText('child')).not.toBeInTheDocument()
})
