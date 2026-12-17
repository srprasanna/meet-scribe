import { act, screen } from '@testing-library/react'
import { vi } from 'vitest'
import { CoreContext, type CoreClient } from '../api/client'
import { CoreEventsListener } from '../events/useCoreEvents'
import { startEventStream } from '../events/stream'
import UpdatesPage from '../pages/UpdatesPage'
import { renderWithProviders, resetUpdatesStore } from '../test-utils'

vi.mock('../api/updates')
vi.mock('../events/stream')
const view = (version: string | null) => ({
  auto_check: true,
  last_success: null,
  install_type: 'nsis',
  self_updating: true,
  install_allowed: true,
  blocked_reason: null,
  available: version ? { version, notes: null } : null,
})

/** A core whose `/updates` answer the test changes, and whose event stream it feeds. */
function setup() {
  const state = { version: null as string | null, gets: 0, emit: (() => {}) as () => void }
  const GET = vi.fn(async (path: string) => {
    if (path === '/updates/settings') return { data: { auto_check: true }, response: { ok: true } }
    state.gets += 1
    return { data: view(state.version), response: { ok: true } }
  })
  // The transport is the events module's own test; here only what an event does to the page.
  vi.mocked(startEventStream).mockImplementation(({ onEvent }) => {
    state.emit = () => onEvent({ type: 'update.changed' } as never)
    return () => {}
  })
  const client = { GET, POST: vi.fn(), PUT: vi.fn() } as unknown as CoreClient
  renderWithProviders(
    <CoreContext value={client}>
      <CoreEventsListener />
      <UpdatesPage />
    </CoreContext>,
  )
  return state
}

beforeEach(() => {
  vi.resetAllMocks()
  vi.useFakeTimers({ shouldAdvanceTime: true })
  resetUpdatesStore()
})
afterEach(() => vi.useRealTimers())

test('test_update_changed_event_refreshes_page', async () => {
  const core = setup()
  await act(async () => void (await vi.advanceTimersByTimeAsync(0)))
  expect(screen.queryByText('Version 0.9.0 is available.')).not.toBeInTheDocument()
  core.version = '0.9.0'
  await act(async () => {
    core.emit()
    await vi.advanceTimersByTimeAsync(0)
  })
  expect(await screen.findByText('Version 0.9.0 is available.')).toBeInTheDocument()
})

test('test_no_polling_timers', async () => {
  const core = setup()
  await act(async () => void (await vi.advanceTimersByTimeAsync(0)))
  const settled = core.gets
  expect(settled).toBeGreaterThan(0)
  await act(async () => void (await vi.advanceTimersByTimeAsync(24 * 60 * 60 * 1000)))
  expect(core.gets).toBe(settled)
})
