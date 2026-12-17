import { Stack, Text } from '@chakra-ui/react'
import { useState } from 'react'
import { Checkbox } from '@/components/ui/checkbox'
import { useCheckboxSync } from '../components/useCheckboxSync'
import { useSaveUpdateSettings, useUpdateSettings } from './queries'

/** Whether Meet Scribe looks for updates by itself. What is shown is only what the core said or saved. */
export default function AutoCheck() {
  const settings = useUpdateSettings()
  const save = useSaveUpdateSettings()
  const [saveFailed, setSaveFailed] = useState(false)
  const input = useCheckboxSync()
  const autoCheck = settings.data?.auto_check

  const change = async (wanted: boolean) => {
    setSaveFailed(false)
    try {
      await save.mutateAsync(wanted)
    } catch {
      setSaveFailed(true)
      // Put the checkbox back to what is saved.
      input.sync(autoCheck ?? false)
    }
  }

  return (
    <Stack gap="2">
      {autoCheck !== undefined && (
        <Checkbox
          ref={input.ref}
          checked={autoCheck}
          disabled={save.isPending}
          onCheckedChange={(e) => void change(e.checked === true)}
        >
          Check for updates automatically
        </Checkbox>
      )}
      {settings.isError && <Text role="alert">Could not read this setting.</Text>}
      {saveFailed && <Text role="alert">Could not save this choice.</Text>}
    </Stack>
  )
}
