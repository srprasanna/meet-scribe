import { useEffect, type ReactNode } from 'react'
import type { CoreClient } from '../api/client'
import type { CoreStatus } from '../api/shell'
import { useUpdatesStore } from './store'

/**
 * Tells the update store which core is running, for as long as it is mounted. Mounted once, above the
 * core gate. `core` is null while there is no running core. Checks themselves are the core's job,
 * announced by its events.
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

  useEffect(() => {
    attach(core, coreState)
  }, [attach, core, coreState])

  return children
}
