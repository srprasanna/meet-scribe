import { useEffect, useState } from 'react'
import CoreGate from './CoreGate'
import { useCore, watchDataUnavailable } from './api/client'
import type { components } from './api/schema'
import { onNavigate } from './api/shell'
import { DataActionsProvider } from './DataActions'
import { useDataActions } from './data-actions'
import DataPage from './pages/DataPage'
import SettingsPage from './pages/SettingsPage'

type DataState = components['schemas']['DataState']

type Check = { kind: 'checking' } | { kind: 'ok'; version: string } | { kind: 'error'; message: string }

/** Everything that needs a running core. Mounted again for each core, so it checks again. */
function Pages({ page, onPage }: { page: string; onPage: (page: string) => void }) {
  const core = useCore()
  const [check, setCheck] = useState<Check>({ kind: 'checking' })
  const [dataState, setDataState] = useState<DataState>()

  useEffect(() => {
    let cancelled = false
    const readData = async () => {
      const { data } = await core.GET('/data')
      if (!data) throw new Error('data check failed')
      if (!cancelled) setDataState(data.state)
    }
    // Should the re-read fail, the request that met the problem still reports it.
    const unwatch = watchDataUnavailable(core, () => void readData().catch(() => {}))
    ;(async () => {
      try {
        // Asked first: nothing else may be offered while the data cannot be used.
        await readData()
        const health = await core.GET('/health')
        if (!health.data) throw new Error('health check failed')
        if (!cancelled) setCheck({ kind: 'ok', version: health.data.version })
      } catch (e) {
        if (!cancelled) setCheck({ kind: 'error', message: e instanceof Error ? e.message : String(e) })
      }
    })()
    return () => {
      cancelled = true
      unwatch()
    }
  }, [core])

  if (check.kind === 'checking') return <p>Connecting to core…</p>
  if (check.kind === 'error') return <p role="alert">Core unavailable: {check.message}</p>
  if (dataState !== 'ok') return <DataPage key="alert" />
  const inSettings = page.startsWith('/settings')
  return (
    <>
      <nav aria-label="Main">
        <button type="button" aria-current={inSettings ? undefined : 'page'} onClick={() => onPage('/')}>
          Home
        </button>
        <button type="button" aria-current={inSettings ? 'page' : undefined} onClick={() => onPage('/settings')}>
          Settings
        </button>
      </nav>
      {inSettings ? (
        <SettingsPage page={page} onNavigate={onPage} />
      ) : (
        <>
          <p>Core {check.version} connected</p>
          <DataPage />
        </>
      )}
    </>
  )
}

/** Mounted again when the data may have changed, so that everything reads it again. */
function CurrentPages(props: Parameters<typeof Pages>[0]) {
  const { version } = useDataActions()
  return <Pages key={version} {...props} />
}

export default function App() {
  // Held above the core gate, so a page asked for while the core is not ready is not lost.
  const [page, setPage] = useState('/')

  useEffect(() => {
    const subscription = onNavigate(setPage)
    return () => {
      // A failure to listen means there is no shell, which CoreGate reports.
      subscription.then(
        (unlisten) => unlisten(),
        () => {},
      )
    }
  }, [])

  return (
    <main>
      <h1>Meet Scribe</h1>
      <DataActionsProvider>
        <CoreGate>
          <CurrentPages page={page} onPage={setPage} />
        </CoreGate>
      </DataActionsProvider>
    </main>
  )
}
