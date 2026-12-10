import { useEffect, useState, type ReactNode } from 'react'
import { CoreContext, type CoreClient } from './api/client'
import { createCoreClient, getCoreEndpoint } from './api/core'
import { getCoreStatus, onCoreStatus, quitApp, retryCore, type CoreStatus } from './api/shell'

const message = (e: unknown) => (e instanceof Error ? e.message : String(e))

function Unavailable({ reason }: { reason: string }) {
  return <p role="alert">Core unavailable: {reason}</p>
}

/** Asks where this run of the core is listening, then provides a client for it. */
function Connection({ children }: { children: ReactNode }) {
  const [client, setClient] = useState<CoreClient>()
  const [error, setError] = useState<string>()

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const created = createCoreClient(await getCoreEndpoint())
        if (!cancelled) setClient(created)
      } catch (e) {
        if (!cancelled) setError(message(e))
      }
    })()
    return () => {
      cancelled = true
    }
  }, [])

  if (error) return <Unavailable reason={error} />
  if (!client) return <p>Connecting to core…</p>
  return <CoreContext value={client}>{children}</CoreContext>
}

/**
 * Renders its children only while the core is ready, and otherwise says what it is doing.
 * Quit is below all of it: closing the window only hides it, and not every desktop has a tray.
 */
export default function CoreGate({ children }: { children: ReactNode }) {
  return (
    <>
      <CoreView>{children}</CoreView>
      <p>
        <button type="button" onClick={() => void quitApp()}>
          Quit
        </button>
      </p>
    </>
  )
}

function CoreView({ children }: { children: ReactNode }) {
  // `run` changes whenever the core is not ready, so the next ready core gets a new connection.
  const [core, setCore] = useState<{ status: CoreStatus; run: number }>({ status: { state: 'starting' }, run: 0 })
  const [error, setError] = useState<string>()

  useEffect(() => {
    let cancelled = false
    let heard = false
    const show = (status: CoreStatus) =>
      setCore(({ run }) => ({ status, run: status.state === 'ready' ? run : run + 1 }))
    const subscription = onCoreStatus((status) => {
      if (cancelled) return
      heard = true
      show(status)
    })
    ;(async () => {
      try {
        // Listening first, so no change can fall between the answer and the events.
        await subscription
        if (cancelled) return
        const status = await getCoreStatus()
        // An event that arrived meanwhile is newer than this answer.
        if (!cancelled && !heard) show(status)
      } catch (e) {
        if (!cancelled) setError(message(e))
      }
    })()
    return () => {
      cancelled = true
      subscription.then(
        (unlisten) => unlisten(),
        () => {},
      )
    }
  }, [])

  if (error) return <Unavailable reason={error} />
  const { status, run } = core
  switch (status.state) {
    case 'starting':
      return <p role="status">Starting Meet Scribe…</p>
    case 'restarting':
      return <p role="status">The core stopped. Restarting the core (attempt {status.attempt})…</p>
    case 'failed':
      return (
        <section role="alert">
          <h2>Meet Scribe's core has failed</h2>
          <p>{status.reason}</p>
          {status.logDir && (
            <p>
              Logs are in <code>{status.logDir}</code>
            </p>
          )}
          <button type="button" onClick={() => void retryCore()}>
            Try again
          </button>
        </section>
      )
    case 'ready':
      return <Connection key={run}>{children}</Connection>
  }
}
