import type { Update } from '@tauri-apps/plugin-updater'
import { vi } from 'vitest'
import { relaunchApp, retryCore, stopCore } from './shell'
import { RelaunchFailed, STOP_TIMEOUT_MS, downloadUpdate, installAndRelaunch } from './updates'

vi.mock('./shell')
vi.mock('@tauri-apps/plugin-shell', () => ({ open: vi.fn() }))
vi.mock('@tauri-apps/plugin-updater', () => ({ check: vi.fn() }))

const order: string[] = []
const fakeUpdate = (install: () => Promise<void> = async () => void order.push('install')) =>
  ({ download: vi.fn(async () => void order.push('download')), install: vi.fn(install) }) as unknown as Update

beforeEach(() => {
  vi.resetAllMocks()
  order.length = 0
  vi.mocked(stopCore).mockImplementation(async () => void order.push('stop'))
  vi.mocked(retryCore).mockImplementation(async () => void order.push('retry'))
  vi.mocked(relaunchApp).mockImplementation(async () => void order.push('relaunch'))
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

test.each(['stop', 'install'])('starts the core again and rethrows when %s fails', async (step) => {
  const boom = new Error('boom')
  if (step === 'stop') vi.mocked(stopCore).mockRejectedValue(boom)
  const update = fakeUpdate(step === 'install' ? () => Promise.reject(boom) : undefined)
  await expect(installAndRelaunch(update)).rejects.toBe(boom)
  expect(retryCore).toHaveBeenCalledTimes(1)
})

test('a failed relaunch after the install is told apart from a failed install', async () => {
  vi.mocked(relaunchApp).mockRejectedValue(new Error('no way'))
  const error = await installAndRelaunch(fakeUpdate()).catch((e) => e)
  expect(error).toBeInstanceOf(RelaunchFailed)
  expect(order).toContain('install')
  expect(retryCore).toHaveBeenCalledTimes(1)
})

test('a failed install is not a RelaunchFailed', async () => {
  const error = await installAndRelaunch(fakeUpdate(() => Promise.reject(new Error('x')))).catch((e) => e)
  expect(error).not.toBeInstanceOf(RelaunchFailed)
})

test('a core that does not stop in time ends the install, starts the core again and installs nothing', async () => {
  vi.useFakeTimers()
  try {
    vi.mocked(stopCore).mockReturnValue(new Promise(() => {}))
    const update = fakeUpdate()
    const result = installAndRelaunch(update).catch((e) => e)
    await vi.advanceTimersByTimeAsync(STOP_TIMEOUT_MS)
    expect(await result).toEqual(new Error('The core did not stop in time.'))
    expect(update.install).not.toHaveBeenCalled()
    expect(retryCore).toHaveBeenCalledTimes(1)
  } finally {
    vi.useRealTimers()
  }
})
