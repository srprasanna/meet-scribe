import { useEffect, useState } from 'react'
import { CoreContext, type CoreClient } from './api/client'
import { createCoreClient, getCoreEndpoint } from './api/core'
import DataPage from './pages/DataPage'

type Status =
  | { kind: 'connecting' }
  | { kind: 'ok'; client: CoreClient; version: string; dataUsable: boolean }
  | { kind: 'error'; message: string }

export default function App() {
  const [status, setStatus] = useState<Status>({ kind: 'connecting' })

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const client = createCoreClient(await getCoreEndpoint())
        // Asked first: nothing else may be offered while the data cannot be used.
        const data = await client.GET('/data')
        if (!data.data) throw new Error('data check failed')
        const health = await client.GET('/health')
        if (!health.data) throw new Error('health check failed')
        if (cancelled) return
        setStatus({ kind: 'ok', client, version: health.data.version, dataUsable: data.data.state === 'ok' })
      } catch (e) {
        if (!cancelled) setStatus({ kind: 'error', message: e instanceof Error ? e.message : String(e) })
      }
    })()
    return () => {
      cancelled = true
    }
  }, [])

  return (
    <main>
      <h1>Meet Scribe</h1>
      {status.kind === 'connecting' && <p>Connecting to core…</p>}
      {status.kind === 'ok' && (
        <CoreContext value={status.client}>
          {status.dataUsable && <p>Core {status.version} connected</p>}
          <DataPage />
        </CoreContext>
      )}
      {status.kind === 'error' && <p role="alert">Core unavailable: {status.message}</p>}
    </main>
  )
}
