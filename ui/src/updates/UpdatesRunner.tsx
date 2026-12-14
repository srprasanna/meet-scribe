import { useEffect, type ReactNode } from 'react'
import type { CoreClient } from '../api/client'
import type { CoreStatus } from '../api/shell'
import { POLL_MS, refresh, useUpdatesStore } from './store'

/**
 * Runs the update checks for as long as it is mounted. Mounted once, above the core gate, so checks go
 * on while the window is hidden. `core` is null while there is no running core.
 */
export function UpdatesRunner({
  core,
  coreState,
  children,
}: {
  core: CoreClient | null
  coreState: CoreStatus['state']
  children: ReactNode
}) {
  const attach = useUpdatesStore((s) => s.attach)
  const poll = useUpdatesStore((s) => s.poll)

  useEffect(() => {
    attach(core, coreState)
  }, [attach, core, coreState])

  useEffect(() => {
    if (!core) return
    const cancelled = new AbortController()
    void poll(cancelled.signal)
    const timer = setInterval(() => void poll(cancelled.signal), POLL_MS)
    return () => {
      cancelled.abort()
      clearInterval(timer)
    }
  }, [core, poll])

  // A recording that ended while the window was away should not keep Install disabled until the next poll.
  useEffect(() => {
    if (!core) return
    const onFocus = () => void refresh(core)
    window.addEventListener('focus', onFocus)
    return () => window.removeEventListener('focus', onFocus)
  }, [core])

  return children
}
