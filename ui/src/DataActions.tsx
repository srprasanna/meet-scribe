/**
 * Backing up, restoring and deleting the user's data. Held above the pages and the core gate: each
 * can take minutes, and neither a change of page nor a core restart may lose what came of it. No
 * request is given up on, because the core carries on with it.
 */
import { useRef, useState, type ReactNode } from 'react'
import type { CoreClient } from './api/client'
import { autostart, reloadApp } from './api/shell'
import { DataActionsContext, type DataActions } from './data-actions'

type Outcome = { failed: boolean; message: string; items?: string[]; notes?: string[] }

const done = (message: string): Outcome => ({ failed: false, message })
const failed = (message: string): Outcome => ({ failed: true, message })

/** The core's own words, from an error that is in its form. */
function coreError(error: unknown): { code: string; detail: string } | undefined {
  if (typeof error !== 'object' || !error || !('code' in error) || !('detail' in error)) return undefined
  const { code, detail } = error
  return typeof code === 'string' && typeof detail === 'string' ? { code, detail } : undefined
}

const unanswered = (unknown: string) => `There was no answer from the core, so it is not known ${unknown}.`

/** The errors with which the core says that it did not start to delete. */
const nothingDeleted = ['delete-refused', 'services-unavailable']

async function backUpTo(core: CoreClient, destination: string): Promise<Outcome> {
  const result = await core.POST('/data/backup', { body: { destination } }).catch(() => undefined)
  const data = result?.data
  if (!data) return failed(coreError(result?.error)?.detail ?? unanswered('whether the backup was saved'))
  if (data.ok) return done('Your backup was saved.')
  return { failed: true, message: data.error ?? 'The backup was not made.', items: data.missing }
}

async function restoreFrom(core: CoreClient, source: string): Promise<Outcome> {
  const result = await core.POST('/data/restore', { body: { source } }).catch(() => undefined)
  const data = result?.data
  if (!data) return failed(coreError(result?.error)?.detail ?? unanswered('whether the backup was restored'))
  return data.ok ? done('Your backup was restored.') : failed(data.error ?? 'The backup was not restored.')
}

async function turnOffStartAtLogin(): Promise<boolean> {
  // Removing an entry that is not there can fail too, so what counts is what the OS then says.
  const accepted = await autostart.disable().then(
    () => true,
    () => false,
  )
  const enabled = await autostart.isEnabled().catch(() => undefined)
  return enabled === false || (enabled === undefined && accepted)
}

async function deleteEverything(core: CoreClient): Promise<Outcome> {
  const result = await core.POST('/data/delete', { body: { confirm: true } }).catch(() => undefined)
  const error = coreError(result?.error)
  if (error && nothingDeleted.includes(error.code)) return failed(error.detail)

  // Also after a deletion that was not complete, or may not have been.
  const loginOff = await turnOffStartAtLogin()
  const notes = loginOff
    ? []
    : ['Start at login could not be turned off. Turn it off in Settings, or in your computer’s startup settings.']
  const data = result?.data
  if (!data) return { failed: true, message: unanswered('what was deleted'), notes }
  if (data.ok) {
    if (!loginOff) return { failed: true, message: 'Your data was deleted.', notes }
    reloadApp()
    return done('Your data was deleted.')
  }
  // "." stands for the data folder itself.
  if (data.remaining.includes('.')) notes.unshift('The data folder could not be searched, so more may remain in it.')
  if (data.credentials_remain) {
    notes.unshift(`Stored credentials remain in your computer’s credential store. ${data.credentials_problem ?? ''}`)
  }
  return {
    failed: true,
    message: 'Not everything was deleted.',
    items: data.remaining.filter((name) => name !== '.'),
    notes,
  }
}

function Result({ outcome, onDismiss }: { outcome: Outcome; onDismiss: () => void }) {
  return (
    <section role={outcome.failed ? 'alert' : 'status'}>
      <p>{outcome.message}</p>
      {!!outcome.items?.length && (
        <ul>
          {outcome.items.map((item) => (
            <li key={item}>
              <code>{item}</code>
            </li>
          ))}
        </ul>
      )}
      {outcome.notes?.map((note) => (
        <p key={note}>{note}</p>
      ))}
      <button type="button" onClick={onDismiss}>
        Dismiss
      </button>
    </section>
  )
}

/** Shows the progress and result of what is asked for through `useDataActions`, above its children. */
export function DataActionsProvider({ children }: { children: ReactNode }) {
  const [progress, setProgress] = useState<string>()
  const [outcome, setOutcome] = useState<Outcome>()
  const [version, setVersion] = useState(0)
  const running = useRef(false)

  const run = async (doing: string, work: () => Promise<Outcome>, changesData: boolean) => {
    if (running.current) return
    running.current = true
    setProgress(doing)
    setOutcome(undefined)
    const result = await work()
    running.current = false
    setProgress(undefined)
    setOutcome(result)
    if (changesData) setVersion((n) => n + 1)
  }

  const actions: DataActions = {
    busy: progress !== undefined,
    version,
    backUp: (core, destination) => void run('Saving a backup…', () => backUpTo(core, destination), false),
    restore: (core, source) => void run('Restoring your backup…', () => restoreFrom(core, source), true),
    deleteAll: (core) => void run('Deleting your data…', () => deleteEverything(core), true),
    report: (message) => setOutcome(failed(message)),
  }

  return (
    <DataActionsContext value={actions}>
      {progress && (
        <p role="status">
          {progress} This can take several minutes. <progress aria-label={progress} />
        </p>
      )}
      {outcome && <Result outcome={outcome} onDismiss={() => setOutcome(undefined)} />}
      {children}
    </DataActionsContext>
  )
}
