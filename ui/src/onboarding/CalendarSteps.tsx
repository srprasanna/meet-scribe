import { Button, Heading, Stack, Text } from '@chakra-ui/react'
import { useState } from 'react'
import { Banner } from '../components/Banner'
import CalendarChoice from '../calendar/CalendarChoice'
import CalendarConnect from '../calendar/CalendarConnect'
import { useAccounts, useReminderSettings } from '../calendar/queries'
import ReminderSettings from '../calendar/ReminderSettings'
import { boundedText, messageOf } from '../calendar/text'
import type { StepProps } from './steps'

/**
 * The calendar setup steps. Each reuses what Settings uses, and each is complete only when the
 * user chooses Continue: nothing here is decided from the accounts or calendars that are found.
 * The flow's own Skip leaves a step not complete.
 */

/** Connect accounts. Continue is offered once one is connected; a failed sign-in leaves the step open. */
export function CalendarAccountsStep({ done }: StepProps) {
  const accounts = useAccounts()
  const connected = (accounts.data?.accounts ?? []).some((account) => account.state === 'working' && !account.removing)
  return (
    <Stack as="section" gap="3" aria-label="Calendar accounts">
      <Heading as="h3" size="md">
        Calendar accounts
      </Heading>
      <Text>
        Meet Scribe can read your calendar (read-only) to show your meetings and remind you before they start. It
        does not record anything. Each account signs in with Meet Scribe's registration, or with your own if you
        choose. You can skip this and do it later in Settings.
      </Text>
      <CalendarConnect choices={false} headingAs="h4" />
      {!connected && <Text>Connect an account to continue, or skip this step.</Text>}
      <Button type="button" alignSelf="flex-start" disabled={!connected} onClick={done}>
        Continue
      </Button>
    </Stack>
  )
}

/** Choose the calendars to watch. Without a working account there is nothing to choose: not applicable. */
export function CalendarChooseStep({ done }: StepProps) {
  const accounts = useAccounts()
  const working = (accounts.data?.accounts ?? []).filter((account) => account.state === 'working' && !account.removing)
  // Accounts whose ticks are not saved yet.
  const [unsaved, setUnsaved] = useState<Record<string, boolean>>({})
  const track = (id: string) => (dirty: boolean) =>
    setUnsaved((prev) => (prev[id] === dirty ? prev : { ...prev, [id]: dirty }))
  const dirty = Object.values(unsaved).some(Boolean)
  return (
    <Stack as="section" gap="3" aria-label="Calendars to watch">
      <Heading as="h3" size="md">
        Calendars to watch
      </Heading>
      {accounts.error && (
        <Banner role="alert" status="error">
          {messageOf(accounts.error)}
        </Banner>
      )}
      {!accounts.data && !accounts.error && <Text>Loading accounts…</Text>}
      {accounts.data && working.length === 0 && (
        <Text>
          Not applicable: no calendar account is connected and working, so there are no calendars to choose. Connect
          one first, here or in Settings. This step is not complete.
        </Text>
      )}
      {working.map((account) => (
        <Stack as="section" key={account.id} gap="2" aria-label={boundedText(account.address)}>
          <Heading as="h4" size="sm">
            {boundedText(account.address)}
          </Heading>
          <CalendarChoice accountId={account.id} onDirtyChange={track(account.id)} />
        </Stack>
      ))}
      {working.length > 0 && (
        <>
          {dirty && <Text role="status">Save the calendars first, or your choice is lost.</Text>}
          <Button type="button" alignSelf="flex-start" disabled={dirty} onClick={done}>
            Continue
          </Button>
        </>
      )}
    </Stack>
  )
}

/** The reminder lead time, with the limits of Settings. Continue waits for a typed time to be saved. */
export function ReminderLeadTimeStep({ done }: StepProps) {
  const settings = useReminderSettings()
  const [unsaved, setUnsaved] = useState(false)
  return (
    <Stack as="section" gap="3" aria-label="Reminder time">
      <Heading as="h3" size="md">
        Meeting reminders
      </Heading>
      <Text>Meet Scribe reminds you before a meeting starts. Choose how long before.</Text>
      <ReminderSettings onDirtyChange={setUnsaved} />
      <Button type="button" alignSelf="flex-start" disabled={unsaved || !settings.data} onClick={done}>
        Continue
      </Button>
    </Stack>
  )
}
