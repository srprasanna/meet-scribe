import createClient from 'openapi-fetch'
import { vi } from 'vitest'
import type { CoreClient } from '../api/client'
import type { components, paths } from '../api/schema'
import { checkForUpdate, downloadUpdate, installAndRelaunch } from '../api/updates'
import { resetUpdatesStore, useUpdatesStore } from './store'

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

const order: string[] = []

/** A real client over a fake core that keeps what is posted to `/updates/result`. */
function fakeCore(initial: Partial<View> = {}) {
  const core = {
    view: { ...base, ...initial } as View,
    posted: [] as unknown[],
    client: undefined as unknown as CoreClient,
  }
  const answer = async (request: Request) => {
    const path = new URL(request.url).pathname
    if (path === '/updates/result') {
      core.posted.push(await request.json())
      return new Response(null, { status: 204 })
    }
    order.push('GET /updates')
    return Response.json(core.view)
  }
  core.client = createClient<paths>({ baseUrl: 'http://127.0.0.1:1', fetch: answer })
  return core
}

const found = (version: string, body?: string) => ({ version, body }) as never
const store = () => useUpdatesStore.getState()

beforeEach(() => {
  vi.resetAllMocks()
  order.length = 0
  resetUpdatesStore()
})

test("checkNow sets 'upToDate' when no update", async () => {
  vi.mocked(checkForUpdate).mockResolvedValue(null)
  await store().checkNow()
  expect(store().status).toBe('upToDate')
  expect(store().update).toBeNull()
})

test("checkNow sets 'available' and posts /updates/result", async () => {
  const core = fakeCore()
  store().attach(core.client, 'ready')
  vi.mocked(checkForUpdate).mockResolvedValue(found('0.2.0', 'Fixes things'))
  await store().checkNow()
  expect(store().status).toBe('available')
  expect(store().update?.version).toBe('0.2.0')
  expect(core.posted).toEqual([{ ok: true, available: { version: '0.2.0', notes: 'Fixes things' } }])
})

test("a failed automatic check leaves status unchanged; a manual one sets 'failed'", async () => {
  const core = fakeCore({ check_due: true })
  store().attach(core.client, 'ready')
  vi.mocked(checkForUpdate).mockRejectedValue(new Error('offline'))
  await store().poll()
  await vi.waitFor(() => expect(core.posted).toEqual([{ ok: false }]))
  expect(store().status).toBe('idle')
  await store().checkNow()
  expect(store().status).toBe('failed')
})

test('startInstall downloads, rechecks install_allowed, then installs', async () => {
  const core = fakeCore()
  store().attach(core.client, 'ready')
  vi.mocked(checkForUpdate).mockResolvedValue(found('0.2.0', 'Notes'))
  vi.mocked(downloadUpdate).mockImplementation(async () => void order.push('download'))
  vi.mocked(installAndRelaunch).mockImplementation(async () => void order.push('install'))
  await store().checkNow()
  order.length = 0
  await store().startInstall()
  expect(order).toEqual(['download', 'GET /updates', 'install'])
  expect(store().install).toEqual({ phase: 'installing' })
})

test('startInstall waits with blocked_reason when install_allowed is false', async () => {
  const core = fakeCore()
  store().attach(core.client, 'ready')
  vi.mocked(checkForUpdate).mockResolvedValue(found('0.2.0', 'Notes'))
  vi.mocked(downloadUpdate).mockResolvedValue()
  await store().checkNow()
  core.view = { ...core.view, install_allowed: false, blocked_reason: 'A recording is in progress.' }
  await store().startInstall()
  expect(installAndRelaunch).not.toHaveBeenCalled()
  expect(store().install).toEqual({ phase: 'waiting', reason: 'A recording is in progress.' })
})

test('postpone records the version and is ignored while installing', async () => {
  const core = fakeCore()
  store().attach(core.client, 'ready')
  vi.mocked(checkForUpdate).mockResolvedValue(found('0.2.0', 'Notes'))
  vi.mocked(downloadUpdate).mockResolvedValue()
  await store().checkNow()
  store().postpone()
  expect(store().postponed).toBe('0.2.0')

  resetUpdatesStore()
  store().attach(core.client, 'ready')
  vi.mocked(checkForUpdate).mockResolvedValue(found('0.3.0', 'Notes'))
  vi.mocked(installAndRelaunch).mockReturnValue(new Promise(() => {}))
  await store().checkNow()
  void store().startInstall()
  await vi.waitFor(() => expect(store().install).toEqual({ phase: 'installing' }))
  store().postpone()
  expect(store().postponed).toBeNull()
  expect(store().install).toEqual({ phase: 'installing' })
})

test('view survives attach(null)', async () => {
  const core = fakeCore({ install_type: 'appimage' })
  store().attach(core.client, 'ready')
  await store().poll()
  expect(store().view?.install_type).toBe('appimage')
  store().attach(null, 'restarting')
  expect(store().view?.install_type).toBe('appimage')
})

test('resetUpdatesStore clears everything', async () => {
  const core = fakeCore()
  store().attach(core.client, 'ready')
  vi.mocked(checkForUpdate).mockResolvedValue(found('0.2.0', 'Notes'))
  vi.mocked(downloadUpdate).mockResolvedValue()
  vi.mocked(installAndRelaunch).mockRejectedValue(new Error('nope'))
  await store().checkNow()
  await store().startInstall()
  store().postpone()
  resetUpdatesStore()
  expect(store()).toMatchObject({ view: undefined, status: 'idle', update: null, install: { phase: 'idle' }, postponed: null })
  // The client and the downloaded update are forgotten too: nothing is posted, and a new install downloads again.
  vi.mocked(checkForUpdate).mockResolvedValue(found('0.2.0', 'Notes'))
  core.posted.length = 0
  await store().checkNow()
  expect(core.posted).toEqual([])
  await store().startInstall()
  expect(downloadUpdate).toHaveBeenCalledTimes(2)
})
