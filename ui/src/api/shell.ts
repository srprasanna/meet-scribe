/** What the UI asks of the Tauri shell and its window: core state, pages, start at login, file choosers and quitting. */
import { invoke } from '@tauri-apps/api/core'
import { listen, type UnlistenFn } from '@tauri-apps/api/event'
import { disable, enable, isEnabled } from '@tauri-apps/plugin-autostart'
import { open, save } from '@tauri-apps/plugin-dialog'
import { parseNavigateTarget, type NavigateTarget } from '../updates/navigate'

/** Mirrors `CoreStatus` in `src-tauri/src/core_process.rs`. */
export type CoreStatus =
  | { state: 'starting' }
  | { state: 'ready' }
  | { state: 'restarting'; attempt: number }
  | { state: 'failed'; reason: string; logDir: string }

export const getCoreStatus = () => invoke<CoreStatus>('core_status')

export const onCoreStatus = (cb: (status: CoreStatus) => void): Promise<UnlistenFn> =>
  listen<CoreStatus>('core://status', (event) => cb(event.payload))

/** The shell asks for a page, for example from the tray menu. Anything that is not a target we follow is ignored. */
export const onNavigate = (cb: (target: NavigateTarget) => void): Promise<UnlistenFn> =>
  listen<unknown>('ui://navigate', (event) => {
    const target = parseNavigateTarget(event.payload)
    if (target) cb(target)
  })

export const retryCore = () => invoke<void>('retry_core')

/** Only right before `retryCore` or quitting: the shell has no "stopped" status. */
export const stopCore = () => invoke<void>('stop_core')

/** Starts the app again without the start-at-login flag, so that the window shows. */
export const relaunchApp = () => invoke<void>('relaunch_app')

export const quitApp = () => invoke<void>('quit_app')

/** Starts the UI afresh; the shell and the core carry on. */
export const reloadApp = () => window.location.reload()

const backups = [{ name: 'Meet Scribe backup', extensions: ['zip'] }]

/** The full path chosen to save a backup to, or null if the user cancels. */
export const pickSave = (defaultName: string): Promise<string | null> =>
  save({ defaultPath: defaultName, filters: backups })

/** The full path of the backup chosen to restore, or null if the user cancels. */
export const pickOpen = (): Promise<string | null> => open({ multiple: false, directory: false, filters: backups })

/** Start at login. The OS registration is the only record of it. */
export const autostart = {
  /** The plugin sees only that an entry exists, so the shell is asked whether the desktop has turned it off. */
  isEnabled: async (): Promise<boolean> => (await isEnabled()) && !(await invoke<boolean>('autostart_blocked')),
  enable,
  disable,
}
