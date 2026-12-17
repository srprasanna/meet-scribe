import type { Update } from '@tauri-apps/plugin-updater'
import { create } from 'zustand'
import type { CoreClient } from '../api/client'
import type { CoreStatus } from '../api/shell'
import type { components } from '../api/schema'
import { RelaunchFailed, checkForUpdate, downloadUpdate, installAndRelaunch } from '../api/updates'

export type UpdatesView = components['schemas']['UpdatesInfo']
export type CheckStatus = 'idle' | 'checking' | 'upToDate' | 'available' | 'failed'

/** Where an install has got to. Only `installing` has the app stopped: the window is then not the app's pages. */
export type InstallState =
  | { phase: 'idle' }
  | { phase: 'downloading'; percent?: number }
  | { phase: 'waiting'; reason: string }
  | { phase: 'installing' }
  | { phase: 'failed'; step: 'download' | 'install' | 'restart'; message: string }

const reason = (e: unknown) => (e instanceof Error ? e.message : String(e))
/** How long the second answer may take: an install must not wait on a core that does not answer. */
export const RECHECK_MS = 10_000
const NOT_CONFIRMED = 'The core could not say whether a recording is in progress.'

/** The notes as sent, or null if there are none worth showing. They are untrusted: only ever render them as text. */
export const notesOf = (update: Update): string | null => (update.body?.trim() ? update.body : null)

export type UpdatesState = {
  status: CheckStatus
  update: Update | null
  install: InstallState
  postponed: string | null
  /** Asks the updater, and posts what it found to the core if there is one. */
  checkNow(): Promise<void>
  /**
   * The Install action of a notification: gets the update if this window has none yet, then starts
   * the install, which still asks for the core's answer before anything is installed.
   */
  requestInstall(): Promise<void>
  /** The user's consent: nothing is downloaded before this. */
  startInstall(): Promise<void>
  /** Not now: nothing is installed and the update stays listed in the update settings. */
  postpone(version: string | null): void
  /** Records the running core, null while there is none, and what the shell says of it. */
  attach(core: CoreClient | null, coreState?: CoreStatus['state']): void
}

const initial = {
  status: 'idle',
  update: null,
  install: { phase: 'idle' },
  postponed: null,
} satisfies Partial<UpdatesState>

// Kept out of rendered state. A check can still be asked for while there is no core (`current` null):
// its result is then not reported.
let current: CoreClient | null = null
let state: CoreStatus['state'] | undefined
let checking = false
let downloaded: Update | null = null
let installing = false

/** The core's fresh answer, never the query cache; undefined if it does not come. */
async function ask(client: CoreClient, signal?: AbortSignal): Promise<UpdatesView | undefined> {
  const answer = await Promise.resolve()
    .then(() => client.GET('/updates', { signal }))
    .catch(() => undefined)
  return answer?.data
}

async function check(manual: boolean) {
  if (checking) return
  checking = true
  const client = current
  let found: Update | null | undefined
  try {
    found = await checkForUpdate()
  } catch {
    found = undefined // The feed was unreachable or invalid.
  } finally {
    checking = false
  }
  if (found === undefined) {
    // An automatic failure never alerts; it only ends a manual check that was waiting for it.
    useUpdatesStore.setState((s) => ({ status: manual || s.status === 'checking' ? 'failed' : s.status }))
  } else {
    useUpdatesStore.setState({ update: found, status: found ? 'available' : 'upToDate' })
  }
  if (client) {
    const body =
      found === undefined
        ? { ok: false }
        : { ok: true, available: found ? { version: found.version, notes: notesOf(found) } : null }
    // The tray follows what is posted. Not being able to post must not look like a failed check.
    await client.POST('/updates/result', { body }).catch(() => undefined)
  }
}

/** Update checks and installs. Driven by `UpdatesRunner`, mounted once above the core gate. */
export const useUpdatesStore = create<UpdatesState>()((set, get) => ({
  ...initial,

  attach(core, coreState) {
    current = core
    state = coreState
  },

  async checkNow() {
    if (installing) return
    set({ status: 'checking' })
    await check(true)
  },

  async requestInstall() {
    if (installing) return
    if (!get().update) {
      let found: Update | null | undefined
      try {
        found = await checkForUpdate()
      } catch {
        found = undefined
      }
      if (found === undefined) return void set({ status: 'failed' })
      if (found === null) return void set({ status: 'upToDate' })
      set({ update: found, status: 'available' })
    }
    await get().startInstall()
  },

  async startInstall() {
    const update = get().update
    if (!update || installing) return
    installing = true
    try {
      if (downloaded !== update) {
        let received = 0
        let total: number | undefined
        set({ install: { phase: 'downloading' } })
        try {
          await downloadUpdate(update, (event) => {
            if (event.event === 'Started') total = event.data.contentLength
            if (event.event === 'Progress') received += event.data.chunkLength
            if (total)
              set({ install: { phase: 'downloading', percent: Math.min(100, Math.round((received / total) * 100)) } })
          })
          downloaded = update
        } catch (e) {
          set({ install: { phase: 'failed', step: 'download', message: reason(e) } })
          return
        }
      }
      // Asked again, and the answer now is the one that counts: a recording may have started meanwhile.
      // With the core failed nothing can be recording, so an update may repair it.
      // Only a failed core is known to record nothing. Any other time without a client (starting,
      // restarting, no endpoint yet) is not a confirmation.
      const client = current
      if (client || state !== 'failed') {
        const answer = client ? await ask(client, AbortSignal.timeout(RECHECK_MS)) : undefined
        if (!answer?.install_allowed) {
          set({
            install: { phase: 'waiting', reason: answer ? (answer.blocked_reason ?? NOT_CONFIRMED) : NOT_CONFIRMED },
          })
          return
        }
      }
      set({ install: { phase: 'installing' } })
      try {
        await installAndRelaunch(update)
      } catch (e) {
        set({
          install: { phase: 'failed', step: e instanceof RelaunchFailed ? 'restart' : 'install', message: reason(e) },
        })
      }
    } finally {
      installing = false
    }
  },

  postpone(version) {
    if (installing) return
    set((s) => ({
      postponed: version,
      install: s.install.phase === 'installing' || s.install.phase === 'downloading' ? s.install : { phase: 'idle' },
    }))
  },
}))

/** Back to a fresh start: no state, no core, nothing downloaded. For tests, since the store outlives a render. */
export function resetUpdatesStore(): void {
  current = null
  state = undefined
  checking = false
  downloaded = null
  installing = false
  useUpdatesStore.setState(initial)
}
