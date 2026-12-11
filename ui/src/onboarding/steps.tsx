import { useCallback, useEffect, useRef, useState, type JSX } from 'react'
import { useCore } from '../api/client'
import StartAtLogin from '../StartAtLogin'

/**
 * What each setup step shows, by the step's id in `scribe.core.onboarding`. A later change adds a
 * step in both places: its `OnboardingStep` there, and its name and component here. A step with no
 * component here is passed over, so the core can be ahead of the UI.
 *
 * A component calls `done` once the user has made their choice, which records the step as done. The
 * `skip` records it as skipped, for a step that was passed without its choice being made. The flow
 * itself offers Skip and Leave setup, so no step may leave the user without a way on.
 */
export type StepProps = { done: () => void; skip: () => void }

export const STEP_NAMES: Record<string, string> = {
  'credential-store': 'Credential store',
  'start-at-login': 'Start at login',
  'update-checks': 'Update checks',
}

type Store = { usable: boolean; problem: string | null } | 'failed' | undefined

function CredentialStoreStep({ done, skip }: StepProps) {
  const core = useCore()
  const [store, setStore] = useState<Store>()
  // Only the answer to the newest question is shown.
  const newest = useRef(0)

  const check = useCallback(() => {
    const asked = ++newest.current
    setStore(undefined)
    void core
      .GET('/credential-store')
      .catch(() => undefined)
      .then((answer) => {
        if (asked === newest.current) setStore(answer?.data ?? 'failed')
      })
  }, [core])
  useEffect(check, [check])

  return (
    <section aria-label="Credential store">
      <h3>Credential store</h3>
      <p>Meet Scribe keeps your keys for transcription and summaries only in your computer’s credential store.</p>
      {store === undefined && <p role="status">Checking…</p>}
      {store === 'failed' && <p role="alert">Could not check the credential store.</p>}
      {store && store !== 'failed' && (store.usable ? <p>Keys can be stored safely.</p> : <p role="alert">{store.problem}</p>)}
      {store !== undefined && (store === 'failed' || !store.usable) && (
        <p>
          <button type="button" onClick={check}>
            Check again
          </button>
          {' '}You can continue without it, but you will not be able to save keys until it works.
        </p>
      )}
      {/* Done only for a store that was checked and is usable; otherwise the step is not complete. */}
      <button type="button" onClick={store && store !== 'failed' && store.usable ? done : skip}>
        Continue
      </button>
    </section>
  )
}

function StartAtLoginStep({ done }: StepProps) {
  // Not done while a change is being made, or after one the OS did not accept.
  const [state, setState] = useState<'idle' | 'changing' | 'failed'>('idle')
  return (
    <section aria-label="Start at login">
      <h3>Start at login</h3>
      <p>Meet Scribe can start, hidden in the tray, when you sign in. It does not unless you choose it.</p>
      <StartAtLogin onStart={() => setState('changing')} onResult={(ok) => setState(ok ? 'idle' : 'failed')} />
      {state === 'failed' && <p>That was not changed, so this step is not complete. Try again, or skip it.</p>}
      <button type="button" disabled={state !== 'idle'} onClick={done}>
        Continue
      </button>
    </section>
  )
}

function UpdateChecksStep({ done }: StepProps) {
  const core = useCore()
  const [autoCheck, setAutoCheck] = useState<boolean>()
  const [state, setState] = useState<'loading' | 'idle' | 'saving' | 'failed'>('loading')
  const alive = useRef(true)

  useEffect(() => {
    alive.current = true
    void core
      .GET('/updates/settings')
      .catch(() => undefined)
      .then((answer) => {
        if (!alive.current) return
        setAutoCheck(answer?.data?.auto_check)
        setState(answer?.data ? 'idle' : 'failed')
      })
    return () => {
      alive.current = false
    }
  }, [core])

  const change = async (wanted: boolean) => {
    setState('saving')
    const answer = await core.PUT('/updates/settings', { body: { auto_check: wanted } }).catch(() => undefined)
    if (!alive.current) return
    // What is shown is what was saved.
    if (answer?.response.ok) setAutoCheck(wanted)
    setState(answer?.response.ok ? 'idle' : 'failed')
  }

  return (
    <section aria-label="Update checks">
      <h3>Update checks</h3>
      <p>Meet Scribe can look for new versions by itself. It asks before installing anything.</p>
      {autoCheck !== undefined && (
        <p>
          <label>
            <input
              type="checkbox"
              checked={autoCheck}
              disabled={state === 'saving'}
              onChange={(event) => void change(event.target.checked)}
            />{' '}
            Check for updates automatically
          </label>
        </p>
      )}
      {state === 'failed' && (
        <p role="alert">
          {autoCheck === undefined ? 'Could not read this setting.' : 'Could not save this choice.'} This step is not complete.
          Try again, or skip it.
        </p>
      )}
      <button type="button" disabled={state !== 'idle'} onClick={done}>
        Continue
      </button>
    </section>
  )
}

export const STEP_COMPONENTS: Record<string, (props: StepProps) => JSX.Element> = {
  'credential-store': CredentialStoreStep,
  'start-at-login': StartAtLoginStep,
  'update-checks': UpdateChecksStep,
}
