import { relaunch } from '@tauri-apps/plugin-process'
import { check, type DownloadEvent, type Update } from '@tauri-apps/plugin-updater'

/**
 * Thin wrapper over the Tauri updater. *When* to check and how to prompt the user is
 * product behaviour and belongs in an OpenSpec change, not here.
 */
export async function checkForUpdate(): Promise<Update | null> {
  return check()
}

export async function installAndRelaunch(
  update: Update,
  onEvent?: (event: DownloadEvent) => void,
): Promise<void> {
  await update.downloadAndInstall(onEvent)
  await relaunch()
}
