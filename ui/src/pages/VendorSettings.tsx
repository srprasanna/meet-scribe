import { useEffect, useId, useState, type FormEvent } from 'react'
import { useCore } from '../api/client'
import type { components } from '../api/schema'
import Confirmation from '../Confirmation'
import { operationOn, remove, save, testConnection, type Outcome, type Running } from '../provider-operations'

type Vendor = components['schemas']['VendorInfo']
type Field = components['schemas']['FieldInfo']

const underway = { save: 'Saving…', remove: 'Removing…', test: 'Testing the connection…' }
const finished = { save: 'Saved.', remove: 'Removed.', test: '' }

/** One vendor's credentials. What is typed lasts no longer than the page. */
export default function VendorSettings({ vendor, onChanged }: { vendor: Vendor; onChanged: () => void }) {
  const core = useCore()
  const heading = useId()
  // Only the fields that have been typed in; the others show what is saved.
  const [draft, setDraft] = useState<Record<string, string>>({})
  const [running, setRunning] = useState<Running | undefined>(() => operationOn(core, vendor.id))
  const [outcome, setOutcome] = useState<Outcome>()
  const [asking, setAsking] = useState(false)

  useEffect(() => {
    if (!running) return
    let gone = false
    void running.done.then((done) => {
      if (gone) return
      setRunning(undefined)
      setOutcome(done)
      if (done.operation === 'test') return
      if (!done.error) setDraft({})
      onChanged()
    })
    return () => {
      gone = true
    }
  }, [running, onChanged])

  const begin = (started: Running) => {
    setOutcome(undefined)
    setRunning(started)
  }
  const value = (field: Field) => draft[field.id] ?? (field.secret ? '' : (vendor.values[field.id] ?? ''))
  const submit = (event: FormEvent) => {
    event.preventDefault()
    begin(save(core, vendor.id, Object.fromEntries(vendor.fields.map((field) => [field.id, value(field)]))))
  }

  const busy = running !== undefined
  const stored = vendor.configured || Object.keys(vendor.values).length > 0 || Object.keys(vendor.masked).length > 0
  const result = busy ? undefined : outcome ? outcome.result : vendor.test
  const missing = vendor.fields.filter((field) => outcome?.missing?.includes(field.id)).map((field) => field.label)

  return (
    <section aria-labelledby={heading}>
      <h5 id={heading}>{vendor.name}</h5>
      {vendor.capabilities.length > 0 && <p>Capabilities: {vendor.capabilities.join(', ')}</p>}
      <p>{vendor.configured ? 'Configured' : 'Not configured'}</p>
      {vendor.configured && vendor.fields.some((field) => field.secret) && (
        <p>To replace the credentials, enter the secrets again. An optional secret left empty is removed.</p>
      )}
      {/* The core says which values are missing, so the browser does not check first. */}
      <form noValidate onSubmit={submit}>
        {vendor.fields.map((field) => (
          <p key={field.id}>
            <label>
              {field.label}
              {!field.required && ' (optional)'}{' '}
              <input
                type={field.secret ? 'password' : 'text'}
                autoComplete="off"
                spellCheck={false}
                required={field.required}
                disabled={busy}
                value={value(field)}
                onChange={(event) => setDraft({ ...draft, [field.id]: event.target.value })}
              />
            </label>
            {field.id in vendor.masked &&
              (vendor.masked[field.id] ? (
                <span>
                  {' '}
                  Saved: <code>{vendor.masked[field.id]}</code>
                </span>
              ) : (
                <span>
                  {' '}
                  A secret is saved but could not be read. Unlock your credential store and try again. If it still cannot
                  be read, remove these credentials and add them again.
                </span>
              ))}
          </p>
        ))}
        <p>
          <button type="submit" disabled={busy}>
            Save
          </button>{' '}
          {vendor.configured && (
            <button type="button" disabled={busy} onClick={() => begin(testConnection(core, vendor.id))}>
              Test connection
            </button>
          )}{' '}
          {stored && (
            <button type="button" disabled={busy || asking} onClick={() => setAsking(true)}>
              Remove…
            </button>
          )}
        </p>
      </form>
      {asking && (
        <Confirmation
          title={`Remove the credentials for ${vendor.name}?`}
          action="Remove credentials"
          disabled={busy}
          onCancel={() => setAsking(false)}
          onConfirm={() => {
            setAsking(false)
            begin(remove(core, vendor.id))
          }}
        >
          <p>Its secrets are deleted from your credential store, with the other values saved for it.</p>
        </Confirmation>
      )}
      {running && <p role="status">{underway[running.operation]}</p>}
      {outcome?.error && (
        <p role="alert">
          {outcome.error}
          {missing.length > 0 && ` Fill in: ${missing.join(', ')}.`}
        </p>
      )}
      {outcome && !outcome.error && finished[outcome.operation] && <p role="status">{finished[outcome.operation]}</p>}
      {result && (
        <p role={result.status === 'ok' ? 'status' : 'alert'}>
          {result.message}
          {result.status === 'unreadable' && ' If this continues, remove them and add them again.'}
        </p>
      )}
    </section>
  )
}
