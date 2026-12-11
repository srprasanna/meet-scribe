import { vi } from 'vitest'
import * as shell from './api/shell'

/** Drives a mocked `./api/shell`. The test file must `vi.mock` that module itself. */
export function fakeShell(initial: shell.CoreStatus = { state: 'ready' }) {
  const statusListeners = new Set<(status: shell.CoreStatus) => void>()
  const navigateListeners = new Set<(page: string) => void>()
  const listen = <T,>(listeners: Set<(value: T) => void>, cb: (value: T) => void) => {
    // Each subscription is its own, as in Tauri, even for the same callback.
    const own = (value: T) => cb(value)
    listeners.add(own)
    return Promise.resolve(() => void listeners.delete(own))
  }
  vi.mocked(shell.onCoreStatus).mockImplementation((cb) => listen(statusListeners, cb))
  vi.mocked(shell.onNavigate).mockImplementation((cb) => listen(navigateListeners, cb))
  vi.mocked(shell.getCoreStatus).mockResolvedValue(initial)
  vi.mocked(shell.retryCore).mockResolvedValue()
  vi.mocked(shell.quitApp).mockResolvedValue()
  vi.mocked(shell.autostart.isEnabled).mockResolvedValue(false)
  return {
    statusListeners,
    navigateListeners,
    status: (status: shell.CoreStatus) => statusListeners.forEach((cb) => cb(status)),
    navigate: (page: string) => navigateListeners.forEach((cb) => cb(page)),
  }
}
