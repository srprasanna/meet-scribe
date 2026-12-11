import { Button, Text } from '@chakra-ui/react'
import { useEffect, useRef, useState } from 'react'
import { useCore } from '../api/client'
import type { components } from '../api/schema'

type OnboardingView = components['schemas']['OnboardingView']

/** Reads where setup stands and hands it to `onResume`, which shows the flow. */
export default function ResumeSetup({ label, onResume }: { label: string; onResume: (view: OnboardingView) => void }) {
  const core = useCore()
  const [failed, setFailed] = useState(false)
  const [busy, setBusy] = useState(false)
  const alive = useRef(true)
  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
    }
  }, [])

  const resume = async () => {
    setBusy(true)
    setFailed(false)
    const answer = await core.GET('/onboarding').catch(() => undefined)
    if (!alive.current) return
    setBusy(false)
    if (answer?.data) onResume(answer.data)
    else setFailed(true)
  }

  return (
    <>
      <Button disabled={busy} onClick={() => void resume()}>
        {label}
      </Button>
      {failed && <Text role="alert">Setup could not be opened. Try again.</Text>}
    </>
  )
}
