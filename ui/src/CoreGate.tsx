import { useEffect, useState, type ReactNode } from 'react'
import { CoreContext, type CoreClient } from './api/client'
import { createCoreClient, getCoreEndpoint } from './api/core'
import { CoreQueryProvider } from './api/CoreQueryProvider'
import { getCoreStatus, onCoreStatus, quitApp, retryCore, type CoreStatus } from './api/shell'
import UpdatePanel from './updates/UpdatePanel'
import { useUpdatesStore } from './updates/store'
import { UpdatesRunner } from './updates/UpdatesRunner'

const message = (e: unknown) => (e instanceof Error ? e.message : String(e))

function Unavailable({ reason }: { reason: string }) {
  return <p role="alert">Core unavailable: {reason}</p>
}

type Connection = { run: number; client?: CoreClient; error?: string }

/** The shell's status for the core, and while it is ready a client for this run of it. */
function useCoreState() {
  // `run` changes whenever the core is not ready, so the next ready core gets a new connection.
  const [core, setCore] = useState<{ status: CoreStatus; run: number }>({ status: { state: 'starting' }, run: 0 })
  const [error, setError] = useState<string>()
  const [connection, setConnection] = useState<Connection>()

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

  const { status, run } = core
  const ready = status.state === 'ready'
  useEffect(() => {
    if (!ready) return
    let cancelled = false
    ;(async () => {
      try {
        const client = createCoreClient(await getCoreEndpoint())
        if (!cancelled) setConnection({ run, client })
      } catch (e) {
        if (!cancelled) setConnection({ run, error: message(e) })
      }
    })()
    return () => {
      cancelled = true
    }
  }, [ready, run])

  // An answer for an earlier run is no answer for this one.
  const own = ready && connection?.run === run ? connection : undefined
  return { status, run, error, client: own?.client ?? null, connectionError: own?.error }
}

/**
 * Renders its children only while the core is ready, and otherwise says what it is doing.
 * Quit is below all of it: closing the window only hides it, and not every desktop has a tray.
 * The update checks live here, above what the status hides, so they go on while the core restarts.
 */
export default function CoreGate({ children }: { children: ReactNode }) {
  const state = useCoreState()
  return (
    <UpdatesRunner core={state.client} coreState={state.status.state}>
      <Window {...state}>{children}</Window>
    </UpdatesRunner>
  )
}

/**
 * While an update installs the core is stopped, which shows as starting: that must not hide what
 * is going on, so the installing view stands outside the gate.
 */
function Window({ children, ...state }: ReturnType<typeof useCoreState> & { children: ReactNode }) {
  const install = useUpdatesStore((s) => s.install)
  const update = useUpdatesStore((s) => s.update)
  return (
    <>
      {install.phase === 'installing' ? (
        <p role="status">
          Installing Meet Scribe{update ? ` ${update.version}` : ''}. It restarts by itself when this is done.
        </p>
      ) : (
        <CoreView {...state}>{children}</CoreView>
      )}
      <p>
        <button type="button" onClick={() => void quitApp()}>
          Quit
        </button>
      </p>
    </>
  )
}

function CoreView({
  status,
  run,
  error,
  client,
  connectionError,
  children,
}: ReturnType<typeof useCoreState> & { children: ReactNode }) {
  if (error) return <Unavailable reason={error} />
  switch (status.state) {
    case 'starting':
      return <p role="status">Starting Meet Scribe…</p>
    case 'restarting':
      return <p role="status">The core stopped. Restarting the core (attempt {status.attempt})…</p>
    case 'failed':
      return (
        <>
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
          {/* An update may be what repairs it. */}
          <UpdatePanel />
        </>
      )
    case 'ready':
      if (connectionError) return <Unavailable reason={connectionError} />
      if (!client) return <p>Connecting to core…</p>
      return (
        <CoreContext key={run} value={client}>
          <CoreQueryProvider>{children}</CoreQueryProvider>
        </CoreContext>
      )
  }
}
