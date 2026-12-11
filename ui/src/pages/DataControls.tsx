import { useId, useState, type ReactNode } from 'react'
import { useCore } from '../api/client'
import { pickOpen, pickSave } from '../api/shell'
import { useDataActions } from '../data-actions'

type Question = { kind: 'restore'; source: string } | { kind: 'delete' }

function backupName() {
  const now = new Date()
  const two = (n: number) => String(n).padStart(2, '0')
  return `meet-scribe-backup-${now.getFullYear()}-${two(now.getMonth() + 1)}-${two(now.getDate())}.zip`
}

type ConfirmationProps = {
  title: string
  action: string
  disabled: boolean
  onConfirm: () => void
  onCancel: () => void
  children: ReactNode
}

function Confirmation({ title, action, disabled, onConfirm, onCancel, children }: ConfirmationProps) {
  const id = useId()
  return (
    <div
      role="alertdialog"
      aria-labelledby={`${id}title`}
      aria-describedby={`${id}text`}
      onKeyDown={(event) => event.key === 'Escape' && onCancel()}
    >
      <p id={`${id}title`}>
        <strong>{title}</strong>
      </p>
      <div id={`${id}text`}>{children}</div>
      <p>
        {/* Focused, so that a key pressed by habit changes nothing. */}
        <button type="button" autoFocus onClick={onCancel}>
          Cancel
        </button>{' '}
        <button type="button" disabled={disabled} onClick={onConfirm}>
          {action}
        </button>
      </p>
    </div>
  )
}

/** Backup, restore and delete. `canBackUp` is false while the data cannot be used. */
export default function DataControls({ canBackUp }: { canBackUp: boolean }) {
  const core = useCore()
  const { busy, backUp, restore, deleteAll, report } = useDataActions()
  const [question, setQuestion] = useState<Question>()
  const [choosing, setChoosing] = useState(false)
  const unavailable = busy || choosing || question !== undefined

  const choose = async (pick: () => Promise<string | null>) => {
    setChoosing(true)
    try {
      return await pick()
    } catch {
      report('Could not open the file chooser.')
      return null
    } finally {
      setChoosing(false)
    }
  }
  const chooseDestination = async () => {
    const destination = await choose(() => pickSave(backupName()))
    if (destination) backUp(core, destination)
  }
  const chooseSource = async () => {
    const source = await choose(pickOpen)
    if (source) setQuestion({ kind: 'restore', source })
  }
  const cancel = () => setQuestion(undefined)

  return (
    <>
      <p>
        {canBackUp && (
          <>
            <button type="button" disabled={unavailable} onClick={() => void chooseDestination()}>
              Back up…
            </button>{' '}
          </>
        )}
        <button type="button" disabled={unavailable} onClick={() => void chooseSource()}>
          Restore a backup…
        </button>{' '}
        <button type="button" disabled={unavailable} onClick={() => setQuestion({ kind: 'delete' })}>
          Delete all data…
        </button>
      </p>
      {question?.kind === 'restore' && (
        <Confirmation
          title="Restore this backup?"
          action="Replace my data"
          disabled={busy}
          onCancel={cancel}
          onConfirm={() => {
            cancel()
            restore(core, question.source)
          }}
        >
          <p>
            Restoring replaces your current data (the database, recordings and other files) with what is in{' '}
            <code>{question.source}</code>. The two are not merged, so anything added since that backup was made is lost.
            Stored credentials are left as they are.
          </p>
        </Confirmation>
      )}
      {question?.kind === 'delete' && (
        <Confirmation
          title="Delete all data?"
          action="Delete everything"
          disabled={busy}
          onCancel={cancel}
          onConfirm={() => {
            cancel()
            deleteAll(core)
          }}
        >
          <p>
            This deletes your database, recordings and other files, logs and stored credentials, and turns off start at
            login. This cannot be undone. Backups you saved outside the data folder are not touched.
          </p>
        </Confirmation>
      )}
    </>
  )
}
