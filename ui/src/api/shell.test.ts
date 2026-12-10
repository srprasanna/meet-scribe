import { invoke } from '@tauri-apps/api/core'
import { isEnabled } from '@tauri-apps/plugin-autostart'
import { vi } from 'vitest'
import { autostart } from './shell'

vi.mock('@tauri-apps/api/core', () => ({ invoke: vi.fn() }))
vi.mock('@tauri-apps/plugin-autostart', () => ({ enable: vi.fn(), disable: vi.fn(), isEnabled: vi.fn() }))

test.each([
  [true, false, true],
  [true, true, false],
  [false, false, false],
])('start at login with an entry %s that the desktop blocks %s reads %s', async (entry, blocked, shown) => {
  vi.mocked(isEnabled).mockResolvedValue(entry)
  vi.mocked(invoke).mockResolvedValue(blocked)
  await expect(autostart.isEnabled()).resolves.toBe(shown)
})
