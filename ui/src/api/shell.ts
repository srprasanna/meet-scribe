/** What the UI asks of the Tauri shell: the core's state, page requests and quitting. */
import { invoke } from '@tauri-apps/api/core'
import { listen, type UnlistenFn } from '@tauri-apps/api/event'

/** Mirrors `CoreStatus` in `src-tauri/src/core_process.rs`. */
export type CoreStatus =
  | { state: 'starting' }
  | { state: 'ready' }
  | { state: 'restarting'; attempt: number }
  | { state: 'failed'; reason: string; logDir: string }

export const getCoreStatus = () => invoke<CoreStatus>('core_status')

export const onCoreStatus = (cb: (status: CoreStatus) => void): Promise<UnlistenFn> =>
  listen<CoreStatus>('core://status', (event) => cb(event.payload))

/** The shell asks for a page, for example from the tray menu. */
export const onNavigate = (cb: (page: string) => void): Promise<UnlistenFn> =>
  listen<string>('ui://navigate', (event) => cb(event.payload))

export const retryCore = () => invoke<void>('retry_core')

/** Only right before `retryCore` or quitting: the shell has no "stopped" status. */
export const stopCore = () => invoke<void>('stop_core')

export const quitApp = () => invoke<void>('quit_app')
