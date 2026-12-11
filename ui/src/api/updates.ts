import { relaunch } from '@tauri-apps/plugin-process'
import { check, type DownloadEvent, type Update } from '@tauri-apps/plugin-updater'
import { retryCore, stopCore } from './shell'

/**
 * Thin wrapper over the Tauri updater. *When* to check and how to prompt the user is
 * product behaviour and belongs in an OpenSpec change, not here.
 */

/** Where to get a version the app cannot install by itself. */
export const RELEASES_URL = 'https://github.com/srprasanna/meet-scribe/releases/latest'

/** Sends the app version and platform, as the updater does, and nothing else. */
export async function checkForUpdate(): Promise<Update | null> {
  return check()
}

/** Fetches and verifies the package, and installs nothing. */
export async function downloadUpdate(update: Update, onEvent?: (event: DownloadEvent) => void): Promise<void> {
  await update.download(onEvent)
}

/**
 * Installs what `downloadUpdate` fetched, then restarts. The core is stopped first, so that the
 * installer can replace its file; if anything fails it is started again and the error is passed on.
 */
export async function installAndRelaunch(update: Update): Promise<void> {
  try {
    await stopCore()
    await update.install()
    await relaunch()
  } catch (e) {
    await retryCore().catch(() => {})
    throw e
  }
}
