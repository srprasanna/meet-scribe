import { Stack, Text } from '@chakra-ui/react'
import { useEffect, useRef, useState } from 'react'
import type { CoreClient } from '../api/client'
import { Checkbox } from '../components/ui/checkbox'
import { useCheckboxSync } from '../components/useCheckboxSync'

/** Whether Meet Scribe looks for updates by itself. What is shown is only what the core said or saved. */
export default function AutoCheck({ core }: { core: CoreClient }) {
  const [autoCheck, setAutoCheck] = useState<boolean>()
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string>()
  const alive = useRef(true)
  const input = useCheckboxSync()

  useEffect(() => {
    alive.current = true
    void Promise.resolve()
      .then(() => core.GET('/updates/settings'))
      .catch(() => undefined)
      .then((answer) => {
        if (!alive.current) return
        if (answer?.data) setAutoCheck(answer.data.auto_check)
        else setError('Could not read this setting.')
      })
    return () => {
      alive.current = false
    }
  }, [core])

  const change = async (wanted: boolean) => {
    setSaving(true)
    setError(undefined)
    const answer = await Promise.resolve()
      .then(() => core.PUT('/updates/settings', { body: { auto_check: wanted } }))
      .catch(() => undefined)
    if (!alive.current) return
    const ok = answer?.response.ok === true
    if (ok) setAutoCheck(wanted)
    else {
      setError('Could not save this choice.')
      // Put the checkbox back to what is saved.
      input.sync(autoCheck ?? false)
    }
    setSaving(false)
  }

  return (
    <Stack gap="2">
      {autoCheck !== undefined && (
        <Checkbox
          ref={input.ref}
          checked={autoCheck}
          disabled={saving}
          onCheckedChange={(e) => void change(e.checked === true)}
        >
          Check for updates automatically
        </Checkbox>
      )}
      {error && <Text role="alert">{error}</Text>}
    </Stack>
  )
}
