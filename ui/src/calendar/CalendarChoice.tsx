import { Button, Fieldset, Text } from '@chakra-ui/react'
import { useEffect, useRef, useState } from 'react'
import { Checkbox } from '@/components/ui/checkbox'
import { Banner } from '../components/Banner'
import { useAccountCalendars, useWatchCalendars } from './queries'
import { boundedText, messageOf } from './text'

/** The calendars of one account to watch. Until a choice was saved, the primary calendar is ticked. */
export default function CalendarChoice({
  accountId,
  onDirtyChange,
}: {
  accountId: string
  /** Told whether the ticks differ from what is saved (false again when this goes away). */
  onDirtyChange?: (dirty: boolean) => void
}) {
  const calendars = useAccountCalendars(accountId)
  const watch = useWatchCalendars()
  const [draft, setDraft] = useState<string[] | null>(null)
  const [outcome, setOutcome] = useState<{ ok: true } | { ok: false; text: string } | null>(null)

  const all = calendars.data?.calendars ?? []
  // What the core says is watched, until changed here.
  const saved = all.filter((c) => c.watched).map((c) => c.id)
  const selected = draft ?? saved
  const changed = all.some((c) => selected.includes(c.id) !== saved.includes(c.id))

  const tell = useRef(onDirtyChange)
  useEffect(() => {
    tell.current = onDirtyChange
  })
  useEffect(() => tell.current?.(changed), [changed])
  useEffect(() => () => tell.current?.(false), [])

  if (calendars.error) {
    return (
      <Banner role="alert" status="error">
        {messageOf(calendars.error)}
      </Banner>
    )
  }
  if (!calendars.data) return <Text>Loading calendars…</Text>

  const toggle = (id: string, on: boolean) => {
    setOutcome(null)
    setDraft(on ? [...selected, id] : selected.filter((s) => s !== id))
  }
  const save = () => {
    setOutcome(null)
    // Kept in the order the vendor lists them.
    const watched = all.filter((c) => selected.includes(c.id)).map((c) => c.id)
    watch.mutateAsync({ accountId, watched }).then(
      () => setOutcome({ ok: true }),
      (error: unknown) => setOutcome({ ok: false, text: messageOf(error) }),
    )
  }

  return (
    <Fieldset.Root>
      <Fieldset.Legend>Calendars to watch</Fieldset.Legend>
      <Fieldset.Content>
        {all.length === 0 && <Text>This account has no calendars.</Text>}
        {all.map((calendar) => (
          <Checkbox
            key={calendar.id}
            checked={selected.includes(calendar.id)}
            onCheckedChange={(event) => toggle(calendar.id, event.checked === true)}
          >
            {boundedText(calendar.name)}
          </Checkbox>
        ))}
      </Fieldset.Content>
      <Button type="button" size="sm" alignSelf="flex-start" disabled={watch.isPending || !changed} onClick={save}>
        Save calendars
      </Button>
      {outcome?.ok === true && <Text role="status">Saved.</Text>}
      {outcome?.ok === false && (
        <Banner role="alert" status="error">
          {outcome.text}
        </Banner>
      )}
    </Fieldset.Root>
  )
}
