import InstallControls from './InstallControls'
import { useUpdatesStore } from './store'
import { useAvailable } from './useAvailable'

/** What the user is told about a newer version. The notes are untrusted, so they are text, never markup. */
export function UpdateNotes({ version, notes }: { version: string; notes: string | null }) {
  return (
    <section aria-label="Update available">
      <p>Version {version} is available.</p>
      {notes ? <pre style={{ whiteSpace: 'pre-wrap' }}>{notes}</pre> : <p>No release notes were provided.</p>}
    </section>
  )
}

/** Checking, what came of it, and any newer version. Needs no running core. */
export default function UpdatePanel() {
  const status = useUpdatesStore((s) => s.status)
  const view = useUpdatesStore((s) => s.view)
  const checkNow = useUpdatesStore((s) => s.checkNow)
  const available = useAvailable()
  const last = view?.last_success ? new Date(view.last_success).toLocaleString() : undefined
  return (
    <section aria-label="Updates">
      <p>
        <button type="button" disabled={status === 'checking'} onClick={() => void checkNow()}>
          Check for updates
        </button>
      </p>
      {status === 'checking' && <p role="status">Checking for updates…</p>}
      {status === 'upToDate' && !available && <p role="status">Meet Scribe is up to date.</p>}
      {status === 'failed' && <p role="alert">The update check failed. Meet Scribe may not be up to date.</p>}
      {available && <UpdateNotes {...available} />}
      {available && <InstallControls />}
      <p>{last ? `Last successful check: ${last}` : 'No check has succeeded yet.'}</p>
    </section>
  )
}
