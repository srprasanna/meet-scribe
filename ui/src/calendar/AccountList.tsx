import { Badge, Button, Card, Heading, HStack, Stack, Text } from '@chakra-ui/react'
import { useState } from 'react'
import { CoreApiError } from '../api/query-client'
import type { components } from '../api/schema'
import { Banner } from '../components/Banner'
import Confirmation from '../Confirmation'
import CalendarChoice from './CalendarChoice'
import { useAccounts, useRemoveAccount, useVendors } from './queries'
import SetupGuideButton from './SetupGuideButton'
import StateAlert from './StateAlert'
import { boundedText, messageOf } from './text'

type Account = components['schemas']['AccountInfo']

const lastSync = (iso: string | null) => {
  if (iso === null) return 'Not synced yet'
  const when = new Date(iso)
  return Number.isNaN(when.getTime()) ? 'Not synced yet' : `Last synced: ${when.toLocaleString()}`
}

/**
 * The connected accounts with their state, address and last sync, each with Reconnect and Remove
 * (which asks first) and, once working, the choice of calendars to watch. An account on a built-in
 * registration this build does not have is also offered the user's own.
 */
export default function AccountList({
  onReconnect,
  onUseOwn,
  reconnecting,
  choices = true,
  headingAs = 'h5',
}: {
  /** Starts a sign-in for the account (and shows it), or nothing if the user declines; rejects with the core's error. */
  onReconnect: (account: Account) => Promise<unknown>
  reconnecting: boolean
  /** Opens the form for the user's own app registration with this vendor. */
  onUseOwn: (vendorId: string) => void
  /** Whether a working account also offers its choice of calendars (the setup has a step of its own). */
  choices?: boolean
  headingAs?: 'h4' | 'h5'
}) {
  const accounts = useAccounts()
  const vendors = useVendors()
  const remove = useRemoveAccount()
  const [removing, setRemoving] = useState<Account | null>(null)
  const [problem, setProblem] = useState<{ text: string; useOwn?: string } | null>(null)

  if (accounts.error) {
    return (
      <Banner role="alert" status="error">
        {messageOf(accounts.error)}
      </Banner>
    )
  }
  const withoutBuiltin = new Set(
    (vendors.data?.vendors ?? []).filter((v) => !v.builtin_registration).map((v) => v.id),
  )
  const vendorNames = new Map((vendors.data?.vendors ?? []).map((v) => [v.id, boundedText(v.name, 60)]))
  if (!accounts.data) return <Text>Loading accounts…</Text>
  if (accounts.data.accounts.length === 0) return <Text>No calendar accounts are connected yet.</Text>

  const reconnectAccount = (account: Account) => {
    setProblem(null)
    onReconnect(account).catch((error: unknown) => {
      // The stored registration cannot be used: the user's way out is their own form.
      const unusable =
        error instanceof CoreApiError &&
        (error.code === 'builtin_registration_unavailable' || error.code === 'missing_registration')
      setProblem({ text: messageOf(error), useOwn: unusable ? account.vendor_id : undefined })
    })
  }
  const chooseOwn = (vendorId: string) => {
    setProblem(null)
    onUseOwn(vendorId)
  }
  const removeAccount = (account: Account) => {
    setProblem(null)
    setRemoving(null)
    remove.mutateAsync(account.id).catch((error: unknown) => setProblem({ text: messageOf(error) }))
  }

  return (
    <Stack gap="3">
      {problem && (
        <Stack gap="2" alignItems="flex-start">
          <Banner role="alert" status="error">
            {problem.text}
          </Banner>
          {problem.useOwn !== undefined && (
            <Button type="button" size="sm" variant="outline" onClick={() => chooseOwn(problem.useOwn!)}>
              Use my own app registration
            </Button>
          )}
        </Stack>
      )}
      <Stack as="ul" gap="3" listStyleType="none" m="0" p="0">
        {accounts.data.accounts.map((account) => (
          <Card.Root as="li" key={account.id} variant="outline">
            <Card.Body gap="3">
              <HStack justifyContent="space-between" alignItems="flex-start" flexWrap="wrap">
                <Stack gap="0">
                  <Heading as={headingAs} size="sm">
                    {boundedText(account.display_name)}
                  </Heading>
                  <Text color="fg.muted">{boundedText(account.address)}</Text>
                </Stack>
                <Badge>{vendorNames.get(account.vendor_id) ?? account.vendor_id}</Badge>
              </HStack>
              <StateAlert
                state={account.state}
                role={account.state === 'working' ? 'status' : 'alert'}
                action={
                  account.state === 'adminApprovalNeeded' || account.state === 'needsReconnect' ? (
                    <SetupGuideButton />
                  ) : undefined
                }
              >
                {account.state_text}
              </StateAlert>
              <Text fontSize="sm" color="fg.muted">
                {lastSync(account.last_sync_at)}
              </Text>
              <Stack gap="0" fontSize="sm" color="fg.muted">
                {account.registration_source === 'builtin' ? (
                  <Text>Registration: Meet Scribe's built-in</Text>
                ) : (
                  <>
                    <Text>Registration: your own</Text>
                    <Text>Client ID: {boundedText(account.registration.client_id)}</Text>
                    {account.registration.authority && (
                      <Text>Authority: {boundedText(account.registration.authority)}</Text>
                    )}
                    {account.registration.client_secret && (
                      <Text>Client secret: {boundedText(account.registration.client_secret, 40)}</Text>
                    )}
                  </>
                )}
              </Stack>
              {account.calendars_unreachable && <Text>Some calendars could not be reached.</Text>}
              {account.missing_calendars.length > 0 && (
                <Text>
                  {account.missing_calendars.length === 1
                    ? '1 chosen calendar is no longer there.'
                    : `${account.missing_calendars.length} chosen calendars are no longer there.`}
                </Text>
              )}
              {choices && account.state === 'working' && !account.removing && <CalendarChoice accountId={account.id} />}
            </Card.Body>
            <Card.Footer>
              {account.removing ? (
                <Text>Removing…</Text>
              ) : (
                <HStack gap="2" flexWrap="wrap">
                  <Button
                    type="button"
                    size="sm"
                    aria-label={`Reconnect ${account.address}`}
                    // Without the vendors it is not known whether a built-in sign-in must warn first.
                    disabled={reconnecting || (account.registration_source === 'builtin' && !vendors.data)}
                    onClick={() => reconnectAccount(account)}
                  >
                    Reconnect
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    colorPalette="red"
                    variant="outline"
                    aria-label={`Remove ${account.address}`}
                    onClick={() => setRemoving(account)}
                  >
                    Remove
                  </Button>
                  {account.registration_source === 'builtin' && withoutBuiltin.has(account.vendor_id) && (
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      aria-label={`Use my own app registration for ${account.address}`}
                      onClick={() => chooseOwn(account.vendor_id)}
                    >
                      Use my own app registration
                    </Button>
                  )}
                </HStack>
              )}
            </Card.Footer>
          </Card.Root>
        ))}
      </Stack>
      {removing && (
        <Confirmation
          title="Remove this account?"
          action="Remove account"
          disabled={remove.isPending}
          onCancel={() => setRemoving(null)}
          onConfirm={() => removeAccount(removing)}
        >
          {`${boundedText(removing.address)} and its meetings are removed from Meet Scribe, and its saved sign-in is deleted. Nothing changes in the calendar itself.`}
        </Confirmation>
      )}
    </Stack>
  )
}
