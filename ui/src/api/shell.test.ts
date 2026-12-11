import { invoke } from '@tauri-apps/api/core'
import { isEnabled } from '@tauri-apps/plugin-autostart'
import { open, save } from '@tauri-apps/plugin-dialog'
import { vi } from 'vitest'
import { autostart, pickOpen, pickSave } from './shell'

vi.mock('@tauri-apps/plugin-dialog', () => ({ open: vi.fn(), save: vi.fn() }))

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

const backups = [{ name: 'Meet Scribe backup', extensions: ['zip'] }]

test('asks where to save a backup, suggesting a name', async () => {
  vi.mocked(save).mockResolvedValue('/home/u/b.zip')
  await expect(pickSave('b.zip')).resolves.toBe('/home/u/b.zip')
  expect(save).toHaveBeenCalledWith({ defaultPath: 'b.zip', filters: backups })
})

test.each(['/home/u/b.zip', null])('asks which backup to open: %s', async (answer) => {
  vi.mocked(open).mockResolvedValue(answer)
  await expect(pickOpen()).resolves.toBe(answer)
  expect(open).toHaveBeenCalledWith({ multiple: false, directory: false, filters: backups })
})
