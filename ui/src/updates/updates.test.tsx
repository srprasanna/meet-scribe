import { act, fireEvent, render, screen } from '@testing-library/react'
import createClient from 'openapi-fetch'
import { vi } from 'vitest'
import type { CoreClient } from '../api/client'
import type { components, paths } from '../api/schema'
import { checkForUpdate } from '../api/updates'
import UpdatesPage from '../pages/UpdatesPage'
import { UpdatesProvider } from './UpdatesContext'
import { POLL_MS } from './useUpdates'

vi.mock('../api/updates')

type View = components['schemas']['UpdatesInfo']

const base: View = {
  auto_check: true,
  check_due: false,
  last_success: null,
  install_type: 'nsis',
  self_updating: true,
  install_allowed: true,
  blocked_reason: null,
  available: null,
}

/** A real client over a fake core that keeps what is posted to `/updates/result`. */
function fakeCore(initial: Partial<View> = {}) {
  const core = {
    view: { ...base, ...initial } as View,
    posted: [] as unknown[],
    gets: 0,
    failPost: false,
    client: undefined as unknown as CoreClient,
  }
  const answer = async (request: Request) => {
    const path = new URL(request.url).pathname
    if (path === '/updates/result') {
      if (core.failPost) throw new TypeError('connection lost')
      core.posted.push(await request.json())
      return new Response(null, { status: 204 })
    }
    core.gets += 1
    return Response.json(core.view)
  }
  core.client = createClient<paths>({ baseUrl: 'http://127.0.0.1:1', fetch: answer })
  return core
}

const found = (version: string, body?: string) => ({ version, body }) as never

async function show(core: CoreClient | null) {
  return await act(async () =>
    render(
      <UpdatesProvider core={core}>
        <UpdatesPage />
      </UpdatesProvider>,
    ),
  )
}

const click = (name: string) => act(async () => void fireEvent.click(screen.getByRole('button', { name })))

beforeEach(() => {
  vi.resetAllMocks()
})

test('an automatic check that is due runs once and its failure raises no alert but is posted', async () => {
  const core = fakeCore({ check_due: true })
  vi.mocked(checkForUpdate).mockRejectedValue(new Error('offline'))
  await show(core.client)
  expect(checkForUpdate).toHaveBeenCalledTimes(1)
  expect(core.posted).toEqual([{ ok: false }])
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  expect(screen.queryByText(/up to date/)).not.toBeInTheDocument()
})

test('no check is made when none is due, such as when automatic checks are off', async () => {
  const core = fakeCore({ check_due: false, auto_check: false })
  await show(core.client)
  expect(checkForUpdate).not.toHaveBeenCalled()
  expect(core.posted).toEqual([])
})

test('an automatic check that finds an update posts it with its notes, and shows it', async () => {
  const core = fakeCore({ check_due: true })
  vi.mocked(checkForUpdate).mockResolvedValue(found('0.2.0', 'Fixes things'))
  await show(core.client)
  expect(core.posted).toEqual([{ ok: true, available: { version: '0.2.0', notes: 'Fixes things' } }])
  expect(screen.getByText('Version 0.2.0 is available.')).toBeInTheDocument()
  expect(screen.getByText('Fixes things')).toBeInTheDocument()
})

test('a failed post is not retried at once, whatever the core says is due', async () => {
  const core = fakeCore({ check_due: true })
  core.failPost = true
  vi.mocked(checkForUpdate).mockResolvedValue(null)
  await show(core.client)
  expect(checkForUpdate).toHaveBeenCalledTimes(1)
})

test('asks the core again every 15 minutes', async () => {
  vi.useFakeTimers()
  try {
    const core = fakeCore()
    await show(core.client)
    const before = core.gets
    await act(async () => void (await vi.advanceTimersByTimeAsync(POLL_MS)))
    expect(core.gets).toBe(before + 1)
  } finally {
    vi.useRealTimers()
  }
})

test('a manual check says the app is up to date', async () => {
  const core = fakeCore()
  vi.mocked(checkForUpdate).mockResolvedValue(null)
  await show(core.client)
  await click('Check for updates')
  expect(screen.getByRole('status')).toHaveTextContent('Meet Scribe is up to date.')
  expect(core.posted).toEqual([{ ok: true, available: null }])
})

test('a manual check says the check failed, and does not claim to be up to date', async () => {
  const core = fakeCore()
  vi.mocked(checkForUpdate).mockRejectedValue(new Error('bad signature'))
  await show(core.client)
  await click('Check for updates')
  expect(screen.getByRole('alert')).toHaveTextContent('The update check failed')
  expect(screen.queryByText(/is up to date/)).not.toBeInTheDocument()
  expect(core.posted).toEqual([{ ok: false }])
})

test('a manual check shows the version, and says so when there are no notes', async () => {
  fakeCore()
  vi.mocked(checkForUpdate).mockResolvedValue(found('0.3.0', ''))
  await show(fakeCore().client)
  await click('Check for updates')
  expect(screen.getByText('Version 0.3.0 is available.')).toBeInTheDocument()
  expect(screen.getByText('No release notes were provided.')).toBeInTheDocument()
})

test('a missing body is posted as no notes', async () => {
  const core = fakeCore()
  vi.mocked(checkForUpdate).mockResolvedValue(found('0.3.0'))
  await show(core.client)
  await click('Check for updates')
  expect(core.posted).toEqual([{ ok: true, available: { version: '0.3.0', notes: null } }])
})

test('notes are plain text, never markup', async () => {
  const core = fakeCore()
  vi.mocked(checkForUpdate).mockResolvedValue(found('0.3.0', '<img src=x onerror=alert(1)><b>bold</b>'))
  const { container } = await show(core.client)
  await click('Check for updates')
  expect(screen.getByText('<img src=x onerror=alert(1)><b>bold</b>')).toBeInTheDocument()
  expect(container.querySelector('img, b')).toBeNull()
})

test('the page shows when a check last succeeded, or that none has', async () => {
  const when = '2026-03-04T10:00:00Z'
  const core = fakeCore({ last_success: when })
  await show(core.client)
  expect(screen.getByText(`Last successful check: ${new Date(when).toLocaleString()}`)).toBeInTheDocument()
  expect(screen.queryByText('No check has succeeded yet.')).not.toBeInTheDocument()
})

test('says that no check has succeeded yet', async () => {
  await show(fakeCore().client)
  expect(screen.getByText('No check has succeeded yet.')).toBeInTheDocument()
})

test('shows what the core remembers of an update this window has not checked for', async () => {
  const core = fakeCore({ available: { version: '0.4.0', notes: 'Remembered' } })
  await show(core.client)
  expect(screen.getByText('Version 0.4.0 is available.')).toBeInTheDocument()
  expect(screen.getByText('Remembered')).toBeInTheDocument()
})

test('checks by hand without a core, and reports it', async () => {
  vi.mocked(checkForUpdate).mockResolvedValue(found('0.5.0', 'notes'))
  await show(null)
  await click('Check for updates')
  expect(screen.getByText('Version 0.5.0 is available.')).toBeInTheDocument()
})
