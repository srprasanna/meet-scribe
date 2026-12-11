import { useCallback, useEffect, useRef, useState } from 'react'
import type { Update } from '@tauri-apps/plugin-updater'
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

/** How often the core is asked whether a check is due. The core decides; this only has to be often enough. */
export const POLL_MS = 15 * 60 * 1000

/** The notes as sent, or null if there are none worth showing. They are untrusted: only ever render them as text. */
export const notesOf = (update: Update): string | null => (update.body?.trim() ? update.body : null)

/**
 * Checks for updates when the core says one is due, and on request. Mounted once, above the core gate,
 * so checks go on while the window is hidden. `core` is null while there is no running core: a check
 * can still be asked for then, and its result is not reported.
 */
export function useUpdates(core: CoreClient | null, coreState?: CoreStatus['state']) {
  const [view, setView] = useState<UpdatesView>()
  const [status, setStatus] = useState<CheckStatus>('idle')
  const [update, setUpdate] = useState<Update | null>(null)
  const current = useRef(core)
  const state = useRef(coreState)
  const checking = useRef(false)
  const [install, setInstall] = useState<InstallState>({ phase: 'idle' })
  const [postponed, setPostponed] = useState<string | null>(null)
  const downloaded = useRef<Update | null>(null)
  const installing = useRef(false)

  useEffect(() => {
    current.current = core
    state.current = coreState
  }, [core, coreState])

  const refresh = useCallback(async (client: CoreClient, signal?: AbortSignal): Promise<UpdatesView | undefined> => {
    const answer = await Promise.resolve()
      .then(() => client.GET('/updates', { signal }))
      .catch(() => undefined)
    // The last view stays while there is no core: it still says what kind of install this is.
    if (answer?.data && current.current === client) setView(answer.data)
    return answer?.data
  }, [])

  const check = useCallback(
    async (manual: boolean) => {
      if (checking.current) return
      checking.current = true
      const client = current.current
      let found: Update | null | undefined
      try {
        found = await checkForUpdate()
      } catch {
        found = undefined // The feed was unreachable or invalid.
      } finally {
        checking.current = false
      }
      if (found === undefined) {
        // An automatic failure never alerts; it only ends a manual check that was waiting for it.
        setStatus((s) => (manual || s === 'checking' ? 'failed' : s))
      } else {
        setUpdate(found)
        setStatus(found ? 'available' : 'upToDate')
      }
      if (client) {
        const body =
          found === undefined
            ? { ok: false }
            : { ok: true, available: found ? { version: found.version, notes: notesOf(found) } : null }
        // The tray follows what is posted. Not being able to post must not look like a failed check.
        await client.POST('/updates/result', { body }).catch(() => undefined)
        await refresh(client)
      }
    },
    [refresh],
  )

  useEffect(() => {
    if (!core) return
    let cancelled = false
    const tick = async () => {
      const answer = await refresh(core)
      // Only here is a check started by itself: one that cannot be posted must not repeat at once.
      if (!cancelled && answer?.check_due) void check(false)
    }
    void tick()
    const timer = setInterval(() => void tick(), POLL_MS)
    return () => {
      cancelled = true
      clearInterval(timer)
    }
  }, [core, refresh, check])

  // A recording that ended while the window was away should not keep Install disabled until the next poll.
  useEffect(() => {
    if (!core) return
    const onFocus = () => void refresh(core)
    window.addEventListener('focus', onFocus)
    return () => window.removeEventListener('focus', onFocus)
  }, [core, refresh])

  const checkNow = useCallback(async () => {
    if (installing.current) return
    setStatus('checking')
    await check(true)
  }, [check])

  /** The user's consent: nothing is downloaded before this. */
  const startInstall = useCallback(async () => {
    if (!update || installing.current) return
    installing.current = true
    try {
      if (downloaded.current !== update) {
        let received = 0
        let total: number | undefined
        setInstall({ phase: 'downloading' })
        try {
          await downloadUpdate(update, (event) => {
            if (event.event === 'Started') total = event.data.contentLength
            if (event.event === 'Progress') received += event.data.chunkLength
            if (total)
              setInstall({ phase: 'downloading', percent: Math.min(100, Math.round((received / total) * 100)) })
          })
          downloaded.current = update
        } catch (e) {
          setInstall({ phase: 'failed', step: 'download', message: reason(e) })
          return
        }
      }
      // Asked again, and the answer now is the one that counts: a recording may have started meanwhile.
      // With the core failed nothing can be recording, so an update may repair it.
      // Only a failed core is known to record nothing. Any other time without a client (starting,
      // restarting, no endpoint yet) is not a confirmation.
      const client = current.current
      if (client || state.current !== 'failed') {
        const answer = client ? await refresh(client, AbortSignal.timeout(RECHECK_MS)) : undefined
        if (!answer?.install_allowed) {
          setInstall({ phase: 'waiting', reason: answer ? (answer.blocked_reason ?? NOT_CONFIRMED) : NOT_CONFIRMED })
          return
        }
      }
      setInstall({ phase: 'installing' })
      try {
        await installAndRelaunch(update)
      } catch (e) {
        setInstall({ phase: 'failed', step: e instanceof RelaunchFailed ? 'restart' : 'install', message: reason(e) })
      }
    } finally {
      installing.current = false
    }
  }, [update, refresh])

  /** Not now: nothing is installed and the update stays listed in the update settings. */
  const postpone = useCallback(() => {
    if (installing.current) return
    setPostponed(update?.version ?? view?.available?.version ?? null)
    setInstall((s) => (s.phase === 'installing' || s.phase === 'downloading' ? s : { phase: 'idle' }))
  }, [update, view])

  return { view, status, update, checkNow, install, startInstall, postponed, postpone }
}

export type Updates = ReturnType<typeof useUpdates>
