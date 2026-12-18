import { Heading, Stack, Text } from '@chakra-ui/react'
import CalendarConnect from './CalendarConnect'

/** Calendar accounts in Settings: the connected ones, and a form to connect another. */
export default function AccountSettings() {
  return (
    <Stack gap="4">
      <Heading as="h4" size="md">
        Calendar accounts
      </Heading>
      <Text>
        Meet Scribe reads your calendar (read-only) to show your meetings and remind you before they start. Each
        account uses your own app registration.
      </Text>
      <CalendarConnect />
    </Stack>
  )
}
