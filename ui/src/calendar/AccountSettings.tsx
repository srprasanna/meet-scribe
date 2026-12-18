import { Card, Heading, Stack, Text } from '@chakra-ui/react'
import { useState } from 'react'
import { Field } from '@/components/ui/field'
import { NativeSelectField, NativeSelectRoot } from '@/components/ui/native-select'
import { Banner } from '../components/Banner'
import AccountList, { type SignInStarted } from './AccountList'
import { useStartSignIn, useVendors } from './queries'
import RegistrationForm from './RegistrationForm'
import SetupGuideButton from './SetupGuideButton'
import SignInDialog, { type Launch } from './SignInDialog'
import { useSignInStore } from './store'
import { messageOf } from './text'

/** Calendar accounts in Settings: the connected ones, and a form to connect another. */
export default function AccountSettings() {
  const vendors = useVendors()
  const start = useStartSignIn()
  const openSignIn = useSignInStore((s) => s.open)
  const closeSignIn = useSignInStore((s) => s.close)
  const [vendorId, setVendorId] = useState<string | null>(null)
  const [problem, setProblem] = useState<string | null>(null)
  // The sign-in address lives here while its dialog is open, and nowhere else.
  const [launch, setLaunch] = useState<Launch | null>(null)

  const began = (started: SignInStarted) => {
    setLaunch({ url: started.url, opened: started.opened })
    openSignIn(started.id)
  }
  const finished = () => {
    setLaunch(null)
    closeSignIn()
  }

  const list = vendors.data?.vendors ?? []
  const vendor = list.find((v) => v.id === vendorId) ?? list[0]

  return (
    <Stack gap="4">
      <Heading as="h4" size="md">
        Calendar accounts
      </Heading>
      <Text>
        Meet Scribe reads your calendar (read-only) to show your meetings and remind you before they start. Each
        account uses your own app registration.
      </Text>
      <SetupGuideButton />
      <AccountList onSignIn={began} />
      <Card.Root variant="outline">
        <Card.Body gap="3">
          <Heading as="h5" size="sm">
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
                onSubmit={(values) => {
                  setProblem(null)
                  start
                    .mutateAsync({ vendor_id: vendor.id, values })
                    .then(began, (error: unknown) => setProblem(messageOf(error)))
                }}
              />
            </>
          )}
          {!vendor && vendors.data && <Text>No calendar services are available.</Text>}
        </Card.Body>
      </Card.Root>
      <SignInDialog launch={launch} onClose={finished} />
    </Stack>
  )
}
