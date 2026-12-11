import { relaunch } from '@tauri-apps/plugin-process'
import type { Update } from '@tauri-apps/plugin-updater'
import { vi } from 'vitest'
import { retryCore, stopCore } from './shell'
import { downloadUpdate, installAndRelaunch } from './updates'

vi.mock('./shell')
vi.mock('@tauri-apps/plugin-process')
vi.mock('@tauri-apps/plugin-updater', () => ({ check: vi.fn() }))

const order: string[] = []
const fakeUpdate = (install: () => Promise<void> = async () => void order.push('install')) =>
  ({ download: vi.fn(async () => void order.push('download')), install: vi.fn(install) }) as unknown as Update

beforeEach(() => {
  vi.resetAllMocks()
  order.length = 0
  vi.mocked(stopCore).mockImplementation(async () => void order.push('stop'))
  vi.mocked(retryCore).mockImplementation(async () => void order.push('retry'))
  vi.mocked(relaunch).mockImplementation(async () => void order.push('relaunch'))
})

test('download installs nothing', async () => {
  const update = fakeUpdate()
  await downloadUpdate(update)
  expect(order).toEqual(['download'])
})

test('stops the core, installs, then relaunches', async () => {
  await installAndRelaunch(fakeUpdate())
  expect(order).toEqual(['stop', 'install', 'relaunch'])
})

test.each(['stop', 'install', 'relaunch'])('starts the core again and rethrows when %s fails', async (step) => {
  const boom = new Error('boom')
  if (step === 'stop') vi.mocked(stopCore).mockRejectedValue(boom)
  if (step === 'relaunch') vi.mocked(relaunch).mockRejectedValue(boom)
  const update = fakeUpdate(step === 'install' ? () => Promise.reject(boom) : undefined)
  await expect(installAndRelaunch(update)).rejects.toBe(boom)
  expect(retryCore).toHaveBeenCalledTimes(1)
})
