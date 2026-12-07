import { useEffect, useState } from 'react'
import { createCoreClient, getCoreEndpoint } from './api/core'

type Status = { kind: 'connecting' } | { kind: 'ok'; version: string } | { kind: 'error'; message: string }

export default function App() {
  const [status, setStatus] = useState<Status>({ kind: 'connecting' })

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const client = createCoreClient(await getCoreEndpoint())
        const { data, error } = await client.GET('/health')
        if (cancelled) return
        if (error || !data) throw new Error('health check failed')
        setStatus({ kind: 'ok', version: data.version })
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
      {status.kind === 'ok' && <p>Core {status.version} connected</p>}
      {status.kind === 'error' && <p role="alert">Core unavailable: {status.message}</p>}
    </main>
  )
}
