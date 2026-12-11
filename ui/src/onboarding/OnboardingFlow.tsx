import { useEffect, useRef, useState } from 'react'
import { useCore } from '../api/client'
import type { components } from '../api/schema'
import { STEP_COMPONENTS, STEP_NAMES } from './steps'

type OnboardingView = components['schemas']['OnboardingView']
type StepView = components['schemas']['StepView']

const outcomes: Record<StepView['status'], string> = {
  done: 'Done',
  skipped: 'Not done (skipped)',
  pending: 'Not done',
}

/**
 * Setup, one step at a time. It starts where the core says (`view.current`) and moves on by
 * itself, so that a step the user skipped is not offered again in the same visit.
 *
 * Leave setup is always there and never waits for the core: a request that fails must not keep the
 * user from the app. `onView` takes each answer the core gives; `onClose` ends the flow.
 */
export default function OnboardingFlow({
  view,
  onView,
  onClose,
}: {
  view: OnboardingView
  onView: (view: OnboardingView) => void
  onClose: () => void
}) {
  const core = useCore()
  // Fixed for the visit. While setup is open, steps are offered until none is pending; once left or
  // completed, until none is done.
  const [first] = useState(view.open)
  const offered = (steps: StepView[], from: number) =>
    steps.slice(from).find((s) => STEP_COMPONENTS[s.id] && (first ? s.status === 'pending' : s.status !== 'done'))?.id
  const [at, setAt] = useState(() =>
    view.current === null ? undefined : offered(view.steps, view.steps.findIndex((s) => s.id === view.current)),
  )
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)
  const recording = useRef(false)
  const alive = useRef(true)
  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
    }
  }, [])

  const leave = (last: OnboardingView) => {
    onView({ ...last, open: false, new_steps: [] })
    onClose()
    // Not waited for: if it fails, setup is offered again at the next start.
    void core.POST('/onboarding/leave').catch(() => {})
  }

  const record = async (status: 'done' | 'skipped') => {
    if (at === undefined || recording.current) return
    recording.current = true
    setBusy(true)
    setFailed(false)
    const answer = await core
      .POST('/onboarding/steps/{step_id}', { params: { path: { step_id: at } }, body: { status } })
      .catch(() => undefined)
    recording.current = false
    if (!alive.current) return
    setBusy(false)
    const next = answer?.data
    if (!next) {
      setFailed(true)
      return
    }
    const following = offered(next.steps, next.steps.findIndex((s) => s.id === at) + 1)
    if (following === undefined) {
      leave(next)
      return
    }
    onView(next)
    setAt(following)
  }

  const Step = at === undefined ? undefined : STEP_COMPONENTS[at]
  return (
    <section aria-label="Setup">
      <h2>Set up Meet Scribe</h2>
      <ol aria-label="Setup steps">
        {view.steps
          .filter((s) => STEP_COMPONENTS[s.id])
          .map((s) => (
            <li key={s.id} aria-current={s.id === at ? 'step' : undefined}>
              {STEP_NAMES[s.id] ?? s.id}: {outcomes[s.status]}
            </li>
          ))}
      </ol>
      {Step ? <Step key={at} done={() => void record('done')} skip={() => void record('skipped')} /> : <p>There is nothing left to set up.</p>}
      {failed && <p role="alert">That could not be saved. Try again, skip this step or leave setup.</p>}
      <p>
        {Step && (
          <>
            <button type="button" disabled={busy} onClick={() => void record('skipped')}>
              Skip
            </button>{' '}
          </>
        )}
        <button type="button" onClick={() => leave(view)}>
          Leave setup
        </button>
      </p>
    </section>
  )
}
