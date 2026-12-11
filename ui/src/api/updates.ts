import { open } from '@tauri-apps/plugin-shell'
import { check, type DownloadEvent, type Update } from '@tauri-apps/plugin-updater'
import { relaunchApp, retryCore, stopCore } from './shell'

/**
 * Thin wrapper over the Tauri updater. *When* to check and how to prompt the user is
 * product behaviour and belongs in an OpenSpec change, not here.
 */

/** Where to get a version the app cannot install by itself. */
export const RELEASES_URL = 'https://github.com/srprasanna/meet-scribe/releases/latest'

/** How long the core may take to stop before the install is given up. */
export const STOP_TIMEOUT_MS = 30_000

/** The update was installed, but the app could not start again by itself. */
export class RelaunchFailed extends Error {
  constructor(cause: unknown) {
    super(cause instanceof Error ? cause.message : String(cause))
    this.name = 'RelaunchFailed'
  }
}

/** Opens the releases page in the browser; the shell allows only that address. */
export const openReleases = () => open(RELEASES_URL)

/** Sends the app version and platform, as the updater does, and nothing else. */
export async function checkForUpdate(): Promise<Update | null> {
  return check()
}

/** Fetches and verifies the package, and installs nothing. */
export async function downloadUpdate(update: Update, onEvent?: (event: DownloadEvent) => void): Promise<void> {
  await update.download(onEvent)
}

async function stopInTime(): Promise<void> {
  let timer: ReturnType<typeof setTimeout> | undefined
  const late = new Promise<never>((_, reject) => {
    timer = setTimeout(() => reject(new Error('The core did not stop in time.')), STOP_TIMEOUT_MS)
  })
  try {
    await Promise.race([stopCore(), late])
  } finally {
    clearTimeout(timer)
  }
}

/**
 * Installs what `downloadUpdate` fetched, then restarts. The core is stopped first, so that the
 * installer can replace its file; if anything fails it is started again and the error is passed on.
 * A restart that fails after the install is a `RelaunchFailed`: the new version is in place.
 */
export async function installAndRelaunch(update: Update): Promise<void> {
  try {
    await stopInTime()
    await update.install()
    try {
      await relaunchApp()
    } catch (e) {
      throw new RelaunchFailed(e)
    }
  } catch (e) {
    await retryCore().catch(() => {})
    throw e
  }
}
