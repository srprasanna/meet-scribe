import { Card, Heading, Stack, Text } from '@chakra-ui/react'
import { useEffect, useRef, useState } from 'react'
import { Field } from '@/components/ui/field'
import { NativeSelectField, NativeSelectRoot } from '@/components/ui/native-select'
import { Banner } from '../components/Banner'
import type { components } from '../api/schema'
import AccountList from './AccountList'
import { useCancelSignIn, useReconnect, useSignInStatus, useStartSignIn, useVendors } from './queries'
import RegistrationForm from './RegistrationForm'
import SetupGuideButton from './SetupGuideButton'
import SignInDialog, { type Launch } from './SignInDialog'
import { useSignInStore } from './store'
import { messageOf } from './text'
import UnverifiedAppDialog from './UnverifiedAppDialog'

/**
 * The connected calendar accounts and a form to connect another, with the sign-in they start. Used by
 * Settings and by the setup step, each of which owns its own copy: the sign-in address lives here
 * while its dialog is open, and a sign-in this copy started is ended if it goes away first.
 * `choices` is whether each working account also offers its choice of calendars.
 */
export default function CalendarConnect({
  choices = true,
  headingAs = 'h5',
}: {
  choices?: boolean
  /** The level of the headings inside, one below the heading it sits under. */
  headingAs?: 'h4' | 'h5'
}) {
  const vendors = useVendors()
  const start = useStartSignIn()
  const reconnect = useReconnect()
  const cancel = useCancelSignIn()
  const sessionId = useSignInStore((s) => s.sessionId)
  const signInState = useSignInStatus(sessionId).data?.state
  const openSignIn = useSignInStore((s) => s.open)
  const closeSignIn = useSignInStore((s) => s.close)
  const [vendorId, setVendorId] = useState<string | null>(null)
  const [problem, setProblem] = useState<string | null>(null)
  // Whether "use my own app registration" is open for the chosen vendor.
  const [ownOpen, setOwnOpen] = useState(false)
  // Set when the own form is asked for from elsewhere, until it has taken the focus.
  const [focusOwn, setFocusOwn] = useState(false)
  // A built-in sign-in held until the unverified-app warning is answered.
  const [pending, setPending] = useState<{ proceed: () => void; cancel: () => void } | null>(null)
  // The sign-in address lives here while its dialog is open, and nowhere else.
  const [launch, setLaunch] = useState<Launch | null>(null)

  // The session this section started, to end it if the section goes away first.
  const mine = useRef<string | null>(null)
  const cancelMine = useRef<(id: string) => Promise<unknown>>(() => Promise.resolve())
  // Whether the session has already ended (nothing to cancel then).
  const ended = useRef(false)
  useEffect(() => {
    cancelMine.current = cancel.mutateAsync
    ended.current = signInState !== undefined && signInState !== 'waiting'
  })

  const began = (started: components['schemas']['SignInStarted'], vendorId: string, builtin: boolean) => {
    mine.current = started.id
    setLaunch({ url: started.url, opened: started.opened, vendorId, builtin })
    openSignIn(started.id)
  }
  const finished = () => {
    mine.current = null
    setLaunch(null)
    closeSignIn()
    // The results hold the sign-in address: do not keep them in the mutation cache.
    start.reset()
    reconnect.reset()
  }
  useEffect(
    () => () => {
      const id = mine.current
      if (id === null) return
      mine.current = null
      if (!ended.current) void cancelMine.current(id).catch(() => undefined)
      useSignInStore.getState().close()
    },
    [],
  )

  const list = vendors.data?.vendors ?? []
  const vendor = list.find((v) => v.id === vendorId) ?? list[0]

  // Chooses the vendor in the form, opens its own-registration part and takes the user there.
  const chooseOwnRegistration = (id: string) => {
    setProblem(null)
    setVendorId(id)
    setOwnOpen(true)
    setFocusOwn(true)
  }

  const reconnectAccount = (account: components['schemas']['AccountInfo']) => {
    const builtin = account.registration_source === 'builtin'
    const go = () =>
      reconnect.mutateAsync(account.id).then((started) => began(started, account.vendor_id, builtin))
    const warns =
      builtin &&
      list.some((v) => v.id === account.vendor_id && v.builtin_warns_unverified)
    if (!warns) return go()
    return new Promise<void>((resolve, reject) =>
      setPending({ proceed: () => void go().then(resolve, reject), cancel: resolve }),
    )
  }

  return (
    <Stack gap="4">
      <SetupGuideButton />
      <AccountList
        choices={choices}
        headingAs={headingAs}
        onReconnect={reconnectAccount}
        onUseOwn={chooseOwnRegistration}
        reconnecting={reconnect.isPending}
      />
      <Card.Root variant="outline">
        <Card.Body gap="3">
          <Heading as={headingAs} size="sm">
            Add an account
          </Heading>
          {vendors.error && (
            <Banner role="alert" status="error">
              {messageOf(vendors.error)}
            </Banner>
          )}
          {!vendors.data && !vendors.error && <Text>Loading calendar services…</Text>}
          {vendor && (
            <>
              <Field label="Calendar service">
                <NativeSelectRoot>
                  <NativeSelectField
                    value={vendor.id}
                    items={list.map((v) => ({ value: v.id, label: v.name }))}
                    onChange={(event) => {
                      setProblem(null)
                      setOwnOpen(false)
                      setVendorId(event.target.value)
                    }}
                  />
                </NativeSelectRoot>
              </Field>
              <RegistrationForm
                key={vendor.id}
                vendor={vendor}
                busy={start.isPending}
                error={problem}
                ownOpen={ownOpen}
                onOwnOpenChange={(open) => {
                  if (!open) setProblem(null)
                  setOwnOpen(open)
                }}
                focusOwn={focusOwn}
                onOwnFocused={() => setFocusOwn(false)}
                onSubmit={({ useOwn, values }) => {
                  setProblem(null)
                  const go = () =>
                    void start
                      .mutateAsync({ vendor_id: vendor.id, values, use_own_registration: useOwn })
                      .then(
                        (started) => began(started, vendor.id, !useOwn),
                        (error: unknown) => setProblem(messageOf(error)),
                      )
                  if (!useOwn && vendor.builtin_warns_unverified) setPending({ proceed: go, cancel: () => {} })
                  else go()
                }}
              />
            </>
          )}
          {!vendor && vendors.data && <Text>No calendar services are available.</Text>}
        </Card.Body>
      </Card.Root>
      <SignInDialog
        launch={launch}
        onClose={finished}
        onUseOwn={
          launch
            ? () => {
                finished()
                chooseOwnRegistration(launch.vendorId)
              }
            : undefined
        }
      />
      {pending && (
        <UnverifiedAppDialog
          onCancel={() => {
            setPending(null)
            pending.cancel()
          }}
          onContinue={() => {
            setPending(null)
            pending.proceed()
          }}
        />
      )}
    </Stack>
  )
}
