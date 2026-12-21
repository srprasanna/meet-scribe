import { Button, Heading, HStack, Input, Stack, Text } from '@chakra-ui/react'
import { useEffect, useState, type FormEvent } from 'react'
import { Field } from '@/components/ui/field'
import { Banner } from '../components/Banner'
import { LEAD_MESSAGE, leadTimeSchema } from './leadTime'
import { useReminderSettings, useSaveReminderSettings } from './queries'
import { messageOf } from './text'

/** How long before a meeting its reminder is shown. Anything but 0 to 60 whole minutes starts no request. */
export default function ReminderSettings({ onDirtyChange }: { onDirtyChange?: (dirty: boolean) => void } = {}) {
  const settings = useReminderSettings()
  const save = useSaveReminderSettings()
  // `null` shows what the core has saved; typing starts a draft.
  const [draft, setDraft] = useState<string | null>(null)
  const [problem, setProblem] = useState<string | null>(null)
  const [failure, setFailure] = useState<string | null>(null)

  // Whether a typed time is not saved yet (for a caller that must not go on until it is).
  const dirty = draft !== null
  useEffect(() => onDirtyChange?.(dirty), [dirty, onDirtyChange])
  useEffect(() => () => onDirtyChange?.(false), [onDirtyChange])

  if (!settings.data) {
    return settings.error ? (
      <Banner role="alert" status="error">
        {messageOf(settings.error)}
      </Banner>
    ) : (
      <Text>Loading the reminder settings…</Text>
    )
  }

  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (save.isPending) return
    const result = leadTimeSchema.safeParse(draft ?? String(settings.data.lead_minutes))
    if (!result.success) {
      setProblem(LEAD_MESSAGE)
      return
    }
    setProblem(null)
    setFailure(null)
    save.mutateAsync({ lead_minutes: result.data }).then(
      () => setDraft(null),
      (error: unknown) => setFailure(messageOf(error)),
    )
  }

  return (
    <Stack asChild gap="3" alignItems="flex-start">
      <form noValidate aria-label="Reminder settings" onSubmit={submit}>
        <Heading as="h4" size="md">
          Reminder time
        </Heading>
        <Field
          label="Remind me this many minutes before a meeting (0 to 60)"
          invalid={problem !== null}
          errorText={problem}
          maxW="sm"
        >
          <Input
            inputMode="numeric"
            autoComplete="off"
            disabled={save.isPending}
            value={draft ?? String(settings.data.lead_minutes)}
            onChange={(event) => setDraft(event.target.value)}
          />
        </Field>
        {failure && (
          <Banner role="alert" status="error">
            {failure}
          </Banner>
        )}
        <HStack>
          <Button type="submit" colorPalette="blue" disabled={save.isPending}>
            Save
          </Button>
        </HStack>
      </form>
    </Stack>
  )
}
