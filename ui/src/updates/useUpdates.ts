import { useCallback, useEffect, useRef, useState } from 'react'
import type { Update } from '@tauri-apps/plugin-updater'
import type { CoreClient } from '../api/client'
import type { components } from '../api/schema'
import { checkForUpdate } from '../api/updates'

export type UpdatesView = components['schemas']['UpdatesInfo']
export type CheckStatus = 'idle' | 'checking' | 'upToDate' | 'available' | 'failed'

/** How often the core is asked whether a check is due. The core decides; this only has to be often enough. */
export const POLL_MS = 15 * 60 * 1000

/** The notes as sent, or null if there are none worth showing. They are untrusted: only ever render them as text. */
export const notesOf = (update: Update): string | null => (update.body?.trim() ? update.body : null)

/**
 * Checks for updates when the core says one is due, and on request. Mounted once, above the core gate,
 * so checks go on while the window is hidden. `core` is null while there is no running core: a check
 * can still be asked for then, and its result is not reported.
 */
export function useUpdates(core: CoreClient | null) {
  const [view, setView] = useState<UpdatesView>()
  const [status, setStatus] = useState<CheckStatus>('idle')
  const [update, setUpdate] = useState<Update | null>(null)
  const current = useRef(core)
  const checking = useRef(false)

  useEffect(() => {
    current.current = core
  }, [core])

  const refresh = useCallback(async (client: CoreClient): Promise<UpdatesView | undefined> => {
    const answer = await Promise.resolve()
      .then(() => client.GET('/updates'))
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

  const checkNow = useCallback(async () => {
    setStatus('checking')
    await check(true)
  }, [check])

  return { view, status, update, checkNow }
}

export type Updates = ReturnType<typeof useUpdates>
