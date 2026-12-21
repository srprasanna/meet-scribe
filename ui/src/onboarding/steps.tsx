import { Button, Heading, Stack, Text } from '@chakra-ui/react'
import { useCallback, useEffect, useRef, useState, type JSX } from 'react'
import { useCore } from '../api/client'
import { Checkbox } from '@/components/ui/checkbox'
import { useCheckboxSync } from '../components/useCheckboxSync'
import StartAtLogin from '../StartAtLogin'
import { CalendarAccountsStep, CalendarChooseStep, ReminderLeadTimeStep } from './CalendarSteps'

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
  'calendar-accounts': 'Calendar accounts',
  'calendar-choose': 'Calendars to watch',
  'reminder-lead-time': 'Reminder time',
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
    <Stack as="section" gap="3" aria-label="Credential store">
      <Heading as="h3" size="md">Credential store</Heading>
      <Text>Meet Scribe keeps your keys for transcription and summaries only in your computer’s credential store.</Text>
      {store === undefined && <Text role="status">Checking…</Text>}
      {store === 'failed' && <Text role="alert">Could not check the credential store.</Text>}
      {store && store !== 'failed' && (store.usable ? <Text>Keys can be stored safely.</Text> : <Text role="alert">{store.problem}</Text>)}
      {store !== undefined && (store === 'failed' || !store.usable) && (
        <Text>
          <Button onClick={check}>
            Check again
          </Button>
          {' '}You can continue without it, but you will not be able to save keys until it works.
        </Text>
      )}
      {/* Done only for a store that was checked and is usable; otherwise the step is not complete. */}
      <Button onClick={store && store !== 'failed' && store.usable ? done : skip}>
        Continue
      </Button>
    </Stack>
  )
}

function StartAtLoginStep({ done }: StepProps) {
  // Not done while a change is being made, or after one the OS did not accept.
  const [state, setState] = useState<'idle' | 'changing' | 'failed'>('idle')
  return (
    <Stack as="section" gap="3" aria-label="Start at login">
      <Heading as="h3" size="md">Start at login</Heading>
      <Text>Meet Scribe can start, hidden in the tray, when you sign in. It does not unless you choose it.</Text>
      <StartAtLogin onStart={() => setState('changing')} onResult={(ok) => setState(ok ? 'idle' : 'failed')} />
      {state === 'failed' && <Text>That was not changed, so this step is not complete. Try again, or skip it.</Text>}
      <Button disabled={state !== 'idle'} onClick={done}>
        Continue
      </Button>
    </Stack>
  )
}

function UpdateChecksStep({ done }: StepProps) {
  const core = useCore()
  const [autoCheck, setAutoCheck] = useState<boolean>()
  const [state, setState] = useState<'loading' | 'idle' | 'saving' | 'failed'>('loading')
  const alive = useRef(true)
  const input = useCheckboxSync()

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
    // Put the checkbox back to what is saved.
    else input.sync(autoCheck ?? false)
    setState(answer?.response.ok ? 'idle' : 'failed')
  }

  return (
    <Stack as="section" gap="3" aria-label="Update checks">
      <Heading as="h3" size="md">Update checks</Heading>
      <Text>Meet Scribe can look for new versions by itself. It asks before installing anything.</Text>
      {autoCheck !== undefined && (
        <Checkbox
          ref={input.ref}
          checked={autoCheck}
          disabled={state === 'saving'}
          onCheckedChange={(e) => void change(e.checked === true)}
        >
          Check for updates automatically
        </Checkbox>
      )}
      {state === 'failed' && (
        <Text role="alert">
          {autoCheck === undefined ? 'Could not read this setting.' : 'Could not save this choice.'} This step is not complete.
          Try again, or skip it.
        </Text>
      )}
      <Button disabled={state !== 'idle'} onClick={done}>
        Continue
      </Button>
    </Stack>
  )
}

export const STEP_COMPONENTS: Record<string, (props: StepProps) => JSX.Element> = {
  'credential-store': CredentialStoreStep,
  'start-at-login': StartAtLoginStep,
  'update-checks': UpdateChecksStep,
  'calendar-accounts': CalendarAccountsStep,
  'calendar-choose': CalendarChooseStep,
  'reminder-lead-time': ReminderLeadTimeStep,
}
